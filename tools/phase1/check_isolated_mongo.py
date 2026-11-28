"""Explicit integration test against a disposable local Docker MongoDB only.

Never accepts a MongoDB URI, host, port, container name, or production credentials.
Requires an already-present official mongo:7.0.45 image and local Docker access.
"""

import json
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from bson import Int64, ObjectId
from pymongo import MongoClient
from pymongo.errors import OperationFailure, PyMongoError

from symbol_network_report.models import NORMAL_BLOCK, TESTNET
from symbol_network_report.mongo_reads import MongoReadError, _MongoReader

# The synthetic chain and run harness are shared with the ordinary tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

VERTICAL = "snr_vertical"
IMAGE = "mongo:7.0.45"
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
# WiredTiger allocates 100 MiB journal files for real: up to five can coexist (old files from
# the initialization mongod, the current one, and preallocation). A 256 MiB data tmpfs ended
# the initialization mongod with ENOSPC. Data pages count toward the unchanged memory limit.
MEMORY_MIB = 1024
DATA_TMPFS_MIB = 640
CACHE_MIB = 256
HASH = b"h" * 32
KEY = b"k" * 32
KNOWN_SEVERITIES = ("F", "E", "W", "I", "D1", "D2", "D3", "D4", "D5")
KNOWN_PROCESSES = {"mongod", "mongosh", "node", "docker-entrypoi", "bash", "gosu"}
KNOWN_CGROUP = {
    "usage_usec",
    "nr_periods",
    "nr_throttled",
    "throttled_usec",
    "max",
    "oom",
    "oom_kill",
    "anon",
    "file",
    "shmem",
    "memory.current",
    "memory.peak",
    "memory.max",
}
KNOWN_EVENTS = {
    4615611: "mongod-starting",
    22297: "filesystem-warning",
    22315: "storage-opening",
    4795906: "storage-opened",
    23015: "listening-on",
    23016: "waiting-for-connections",
    22943: "connection-accepted",
    22944: "connection-ended",
    20249: "authentication-failed",
    5286306: "authentication-succeeded",
    20320: "create-collection",
    23377: "signal-received",
    4784900: "shutdown-stepdown",
    20565: "shutdown-complete",
    23138: "shutting-down",
}
ENTRYPOINT_PHRASES = {
    "about to fork child process": "forking-init-mongod",
    "forked process": "init-mongod-forked",
    "child process started successfully": "init-mongod-started",
    "child process failed": "init-mongod-failed",
    "MongoDB init process complete": "init-complete",
    "killing process": "init-mongod-stopping",
    "Illegal instruction": "illegal-instruction",
    "Permission denied": "permission-denied",
    "No space left": "no-space",
    "MongoServerError": "mongosh-server-error",
    "MongoNetworkError": "mongosh-network-error",
}
STORAGE_PHRASES = {
    "No space left": "log-no-space",
    "Too many open files": "log-too-many-files",
    "Cannot allocate memory": "log-no-memory",
    "Input/output error": "log-io-error",
    "Permission denied": "log-permission-denied",
}
KNOWN_STATUSES = {"created", "running", "paused", "restarting", "removing", "exited", "dead"}


class FixtureCheckError(RuntimeError):
    """Only fixed, source-code-defined assertion messages."""


def require(condition, message):
    if not condition:
        raise FixtureCheckError(message)


def step(label):
    print(f"isolated MongoDB: STEP {label}", flush=True)


def report_failure(exc):
    # Do not print arbitrary exception messages, command arguments, or logs.
    detail = type(exc).__name__
    if isinstance(exc, FixtureCheckError):
        detail += f": {exc}"
    elif isinstance(exc, OperationFailure) and type(exc.code) is int:
        detail += f": code={exc.code}"
    elif isinstance(exc, subprocess.CalledProcessError):
        detail += f": exit={exc.returncode}"
    print(f"isolated MongoDB: ERROR {detail}", flush=True)


def docker(*args, timeout=20):
    return subprocess.run(
        [*DOCKER, *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    ).stdout.strip()


def failure_label(exc):
    """Exception class name and numeric code only, never messages or addresses."""
    if isinstance(exc, OperationFailure) and type(exc.code) is int:
        return f"{type(exc).__name__} code={exc.code}"
    return type(exc).__name__


def container_state(container_id):
    state = json.loads(docker("inspect", container_id))[0]["State"]
    return {
        "Status": state["Status"] if state["Status"] in KNOWN_STATUSES else "other",
        "ExitCode": int(state["ExitCode"]),
        "OOMKilled": bool(state["OOMKilled"]),
    }


def tcp_probe(host, port):
    """Distinguish what pymongo reports uniformly as AutoReconnect. Sends nothing."""
    try:
        with socket.create_connection((host, port), timeout=1) as sock:
            sock.settimeout(1)
            return "accepted-then-closed" if sock.recv(1) == b"" else "accepted-data"
    except ConnectionRefusedError:
        return "refused"
    except ConnectionResetError:
        return "reset"
    except TimeoutError as exc:
        # connect() and recv() share this class; only recv leaves an open peer.
        return "accepted-open" if exc.errno is None else f"timeout errno={exc.errno}"
    except OSError as exc:
        return f"error errno={exc.errno}"


def listeners(table):
    """Local-address classes listening on 27017, from /proc/net/tcp and tcp6."""
    found = set()
    for line in table.splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[1].endswith(":6989") and fields[3] == "0A":
            address = fields[1].partition(":")[0]
            if not address.strip("0"):
                found.add("any")
            elif address == "0100007F" or address == "0" * 24 + "01000000":
                found.add("loopback")
            else:
                found.add("other")
    return "+".join(sorted(found)) or "none"


def summarize_log(text):
    """Only fixed event names, numeric ids, severities, component codes, and timing."""
    counts, first, notes, starts, origin = Counter(), {}, Counter(), 0, None
    for line in text.splitlines():
        try:
            row = json.loads(line)
            event, severity, component = row["id"], row["s"], row["c"]
            when = datetime.fromisoformat(row["t"]["$date"])
        except ValueError, KeyError, TypeError:
            # Entrypoint and mongosh output: fixed phrases only, the rest is only counted.
            for phrase, name in ENTRYPOINT_PHRASES.items():
                if phrase in line:
                    notes[name] += 1
                    break
            else:
                notes["unclassified"] += 1
            continue
        if type(event) is not int or severity not in KNOWN_SEVERITIES:
            notes["unclassified"] += 1
            continue
        if type(component) is not str or not re.fullmatch(r"[A-Z0-9_-]{1,12}", component):
            component = "other"
        origin = origin or when
        starts += event == 4615611
        # The text is only matched against fixed phrases, never printed.
        for phrase, name in STORAGE_PHRASES.items():
            if severity in ("W", "E", "F") and phrase in line:
                notes[name] += 1
        error = row["attr"].get("error") if isinstance(row.get("attr"), dict) else None
        if type(error) is int and severity in ("W", "E", "F"):
            notes[f"error-number-{error}"] += 1
        if severity in "IWEF" and (event in KNOWN_EVENTS or severity != "I"):
            key = (starts, event, severity, component)
            counts[key] += 1
            first.setdefault(key, (when - origin).total_seconds())
    rows = [
        f"log phase={key[0]} id={key[1]} s={key[2]} c={key[3]} "
        f"event={KNOWN_EVENTS.get(key[1], '-')} x{count} at={first[key]:.1f}s"
        for key, count in list(counts.items())[:60]
    ]
    return rows + [f"log note={name} x{count}" for name, count in sorted(notes.items())]


def attempt(operation, *args):
    """Diagnostics never replace the original failure."""
    try:
        return operation(*args)
    except Exception as exc:
        return f"unavailable {type(exc).__name__}"


def inside(container_id, script):
    """Read-only probe inside the container this process created and verified."""
    return docker("exec", container_id, "bash", "-c", script)


def sample(container_id, port, address):
    comms = attempt(inside, container_id, "cat /proc/[0-9]*/comm 2>/dev/null || true")
    running = Counter(name for name in comms.split() if name in KNOWN_PROCESSES)
    tcp = attempt(
        inside,
        container_id,
        "if timeout 2 bash -c 'exec 3<>/dev/tcp/127.0.0.1/27017' 2>/dev/null; "
        "then echo open; else echo closed; fi",
    )
    table = attempt(inside, container_id, "cat /proc/net/tcp /proc/net/tcp6")
    return (
        f"inside-loopback={tcp} "
        f"listen={table if table.startswith('unavailable') else listeners(table)} "
        f"host-loopback={tcp_probe('127.0.0.1', port)} "
        f"bridge={tcp_probe(address, 27017) if address else 'no-address'} "
        f"processes={','.join(f'{k}x{v}' for k, v in sorted(running.items())) or '-'}"
    )


def cgroup(container_id):
    text = inside(
        container_id,
        "cd /sys/fs/cgroup && cat cpu.stat memory.events memory.stat; "
        "for f in memory.current memory.peak memory.max; "
        'do echo "$f $(cat $f 2>/dev/null)"; done',
    )
    pairs = (line.split() for line in text.splitlines())
    values = [
        f"{row[0]}={int(row[1])}"
        for row in pairs
        if len(row) == 2 and row[0] in KNOWN_CGROUP and row[1].isdigit()
    ]
    return " ".join(values)


def storage(container_id):
    """Numbers only: data directory space, and journal size versus allocated space."""
    text = inside(
        container_id,
        "df -k --output=size,used,avail /data/db | tail -1; "
        "stat -c '%s %b' /data/db/journal/* 2>/dev/null || true",
    )
    size, used, avail = (int(value) for value in text.splitlines()[0].split())
    files = [tuple(map(int, line.split())) for line in text.splitlines()[1:]]
    return (
        f"size={size}KiB used={used}KiB avail={avail}KiB journal-files={len(files)} "
        f"journal-bytes={sum(row[0] for row in files)} "
        f"journal-allocated={sum(row[1] for row in files) * 512}"
    )


def log_rows(container_id):
    # Only this generated container. The text never leaves this function unsummarized.
    result = subprocess.run(
        [*DOCKER, "logs", "--tail", "4000", container_id],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        check=True,
        timeout=20,
    )
    return summarize_log(result.stdout)


def resources(label, container_id):
    """Numbers at one named stage; never changes the outcome."""
    diag(f"stage {label}: storage {attempt(storage, container_id)}")
    diag(f"stage {label}: memory {attempt(cgroup, container_id)}")


def port_mapping(container_id, port):
    ports = json.loads(docker("inspect", container_id))[0]["NetworkSettings"]["Ports"]
    rows = ports.get("27017/tcp") or []
    same = [(row["HostIp"], row["HostPort"]) for row in rows] == [("127.0.0.1", str(port))]
    return "unchanged" if same else "changed-or-missing"


def pymongo_stages(port, password):
    """Connection plus hello without credentials, then with authentication."""
    options = {
        "host": "127.0.0.1",
        "port": port,
        "directConnection": True,
        "serverSelectionTimeoutMS": 2000,
        "connectTimeoutMS": 2000,
        "socketTimeoutMS": 5000,
    }
    login = {"username": "snr_fixture_admin", "password": password, "authSource": "admin"}
    for name, extra, command in (("hello", {}, "hello"), ("auth", login, "ping")):
        with MongoClient(**options, **extra) as client:
            try:
                client.admin.command(command)
                result = "ok"
            except PyMongoError as exc:
                result = failure_label(exc)
        yield f"pymongo {name}={result}"


def diag(text):
    print(f"isolated MongoDB: DIAG {text}", flush=True)


def diagnose(container_id, port, password, failures, samples, elapsed):
    diag(f"elapsed={elapsed:.0f}s")
    for label, count in failures.most_common():
        diag(f"ping {label} x{count}")
    for line in samples:
        diag(f"sample {line}")
    state = attempt(container_state, container_id)
    if isinstance(state, dict):
        state = " ".join(f"{key}={value}" for key, value in state.items())
    diag(f"container {state}")
    diag(f"port-mapping {attempt(port_mapping, container_id, port)}")
    diag(f"cgroup {attempt(cgroup, container_id)}")
    diag(f"storage {attempt(storage, container_id)}")
    for group in (
        attempt(lambda: list(pymongo_stages(port, password))),
        attempt(log_rows, container_id),
    ):
        for line in group if isinstance(group, list) else [group]:
            diag(line)


@contextmanager
def isolated_server():
    token = secrets.token_hex(16)
    name = f"snr-isolated-{token}"
    password = secrets.token_hex(32)
    container_id = port = None
    diagnosed = False
    try:
        # No image pulls, bind mounts, existing volumes, or host networking.
        step("image inspect")
        docker("image", "inspect", IMAGE)
        step("container run")
        container_id = docker(
            "run",
            # No --rm: a self-exited container must keep its exit code until the finally
            # block below removes it by generated ID and label.
            "--detach",
            "--pull=never",
            "--name",
            name,
            "--label",
            f"snr.isolated={token}",
            "--publish",
            "127.0.0.1::27017",
            f"--memory={MEMORY_MIB}m",
            "--cpus=1",
            "--tmpfs",
            f"/data/db:rw,size={DATA_TMPFS_MIB}m",
            "--tmpfs",
            "/data/configdb:rw,size=64m",
            "--env",
            "MONGO_INITDB_ROOT_USERNAME=snr_fixture_admin",
            "--env",
            f"MONGO_INITDB_ROOT_PASSWORD={password}",
            IMAGE,
            "--wiredTigerCacheSizeGB",
            str(CACHE_MIB / 1024),
            timeout=45,
        )
        step("container identity, mounts, port")
        record = json.loads(docker("inspect", container_id))[0]
        require(record["Id"] == container_id, "container identity mismatch")
        require(record["Config"]["Labels"].get("snr.isolated") == token, "label mismatch")
        require(record["HostConfig"]["NetworkMode"] != "host", "host networking forbidden")
        require(not record["HostConfig"].get("Binds"), "bind mounts forbidden")
        require(
            all(mount["Type"] == "tmpfs" for mount in record["Mounts"]),
            "persistent mounts forbidden",
        )
        ports = record["NetworkSettings"]["Ports"]["27017/tcp"]
        require(len(ports) == 1 and ports[0]["HostIp"] == "127.0.0.1", "unsafe binding")
        port = int(ports[0]["HostPort"])
        require(1024 <= port <= 65535, "invalid allocated port")
        # Used only to tell port forwarding apart from mongod itself; never printed.
        networks = record["NetworkSettings"].get("Networks") or {}
        address = next((row.get("IPAddress") for row in networks.values()), None)
        step("authenticated server readiness")
        with MongoClient(
            host="127.0.0.1",
            port=port,
            username="snr_fixture_admin",
            password=password,
            authSource="admin",
            directConnection=True,
            serverSelectionTimeoutMS=1000,
            connectTimeoutMS=1000,
            socketTimeoutMS=5000,
        ) as admin:
            started = time.monotonic()
            deadline = started + 90
            failures, samples, pending = Counter(), [], [3, 10, 20, 40, 60, 80]
            while True:
                try:
                    admin.admin.command("ping")
                    break
                except PyMongoError as exc:
                    failures[failure_label(exc)] += 1
                    elapsed = time.monotonic() - started
                    if pending and elapsed >= pending[0]:
                        pending.pop(0)
                        samples.append(f"at={elapsed:.0f}s {sample(container_id, port, address)}")
                    stopped = container_state(container_id)["Status"] != "running"
                    if stopped or time.monotonic() >= deadline:
                        diagnosed = True
                        diagnose(container_id, port, password, failures, samples, elapsed)
                        raise FixtureCheckError("isolated server readiness failed") from None
                    time.sleep(1)
            diag(f"ready after {time.monotonic() - started:.0f}s")
            resources("initialized", container_id)
            step("server version")
            require(admin.server_info()["version"] == "7.0.45", "fixture version mismatch")
            # The random root credential exists only in this newly created container.
            yield admin, port, container_id
    except Exception as exc:
        report_failure(exc)
        # A failure after readiness needs the same evidence, before cleanup removes it.
        if port and not diagnosed:
            attempt(diagnose, container_id, port, password, Counter(), [], 0)
        raise
    finally:
        # Never remove a container by a user-provided or reused name.
        if container_id:
            step("cleanup generated container")
            try:
                current = json.loads(docker("inspect", container_id))[0]
            except subprocess.CalledProcessError:
                current = None
            if current is not None:
                require(
                    current["Config"]["Labels"].get("snr.isolated") == token, "cleanup mismatch"
                )
                docker("rm", "-f", container_id)
            print("isolated MongoDB: cleanup complete or container absent", flush=True)


def block(height):
    return {
        "block": {
            "height": Int64(height),
            "timestamp": Int64(height * 30000),
            "difficulty": Int64(100),
            "previousBlockHash": b"p" * 32,
            "network": TESTNET,
            "type": NORMAL_BLOCK,
            "version": 1,
            "signerPublicKey": KEY,
            "beneficiaryAddress": b"a" * 24,
            "feeMultiplier": 100,
            "size": 376,
        },
        "meta": {
            "hash": height.to_bytes(32, "big"),
            "transactionsCount": 0,
            "totalTransactionsCount": 0,
            "totalFee": Int64(0),
        },
    }


def seed(admin, container_id):
    db = admin["catapult"]
    step("seed indexes")
    db.blocks.create_index([("block.height", -1)], unique=True)
    db.blocks.create_index([("block.timestamp", -1)], unique=True)
    db.transactions.create_index([("meta.height", -1)])
    db.finalizedBlocks.create_index(
        [("block.finalizationEpoch", -1), ("block.finalizationPoint", -1)], unique=True
    )
    step("seed blocks")
    blocks = [block(height) for height in range(2, 602)]
    blocks[0]["meta"].update(transactionsCount=1, totalTransactionsCount=2, totalFee=Int64(48000))
    blocks[0]["block"]["size"] = 856
    db.blocks.insert_many(blocks)
    parent_id = ObjectId()
    step("seed transactions")
    db.transactions.insert_many(
        [
            {
                "_id": parent_id,
                "meta": {"height": Int64(2), "index": 0, "hash": HASH},
                "transaction": {
                    "type": 0x4141,
                    "version": 2,
                    "network": TESTNET,
                    "signerPublicKey": KEY,
                    "size": 480,
                    "maxFee": Int64(48000),
                    "cosignatures": [{"signerPublicKey": KEY}],
                },
            },
            {
                "meta": {
                    "height": Int64(2),
                    "index": 0,
                    "aggregateId": parent_id,
                    "aggregateHash": HASH,
                },
                "transaction": {
                    "type": 0x4154,
                    "version": 1,
                    "network": TESTNET,
                    "signerPublicKey": KEY,
                },
            },
            *[
                {
                    "meta": {
                        "height": Int64(height),
                        "index": 0,
                        "hash": height.to_bytes(32, "big"),
                    },
                    "transaction": {
                        "type": 0x4154,
                        "version": 1,
                        "network": TESTNET,
                        "signerPublicKey": KEY,
                        "size": 160,
                        "maxFee": Int64(16000),
                    },
                }
                for height in range(10, 602)
            ],
        ]
    )
    step("seed finalization records")
    db.finalizedBlocks.insert_many(
        [
            {
                "block": {
                    "height": Int64(epoch + 1),
                    "finalizationEpoch": epoch,
                    "finalizationPoint": 1,
                    "hash": (epoch + 1).to_bytes(32, "big"),
                }
            }
            for epoch in range(1, 601)
        ]
    )
    resources("data inserted", container_id)
    step("create canary collection")
    db.create_collection("isolation_canary")
    resources("before createRole", container_id)
    step("createRole")
    # A collection-scoped role, not a database-wide read grant. The role lives in admin
    # because it spans the fixture database and the synthetic vertical database.
    admin["admin"].command(
        "createRole",
        "snr_fixture_reader",
        privileges=[
            {
                "resource": {"db": "catapult", "collection": name},
                "actions": ["find"],
            }
            for name in ("blocks", "transactions", "finalizedBlocks")
        ]
        + [
            {"resource": {"db": VERTICAL, "collection": name}, "actions": ["find"]}
            for name in ("blocks", "transactions", "finalizedBlocks")
        ],
        roles=[],
    )
    resources("after createRole", container_id)
    step("createUser")
    password = secrets.token_hex(32)
    db.command(
        "createUser",
        "snr_fixture_user",
        pwd=password,
        roles=[{"role": "snr_fixture_reader", "db": "admin"}],
    )
    resources("after createUser", container_id)
    return password


def seed_vertical(admin):
    from sim_chain import SimChain

    step("seed vertical synthetic chain")
    # More than one batch of blocks and transactions, so real cursors issue getMore.
    chain = SimChain(tip=1300, finalized=1250, step_ms=30_000)
    db = admin[VERTICAL]
    db.blocks.create_index([("block.height", -1)], unique=True)
    db.blocks.create_index([("block.timestamp", -1)], unique=True)
    db.transactions.create_index([("meta.height", -1)])
    db.finalizedBlocks.create_index(
        [("block.finalizationEpoch", -1), ("block.finalizationPoint", -1)], unique=True
    )
    for name, rows in (
        ("blocks", chain.blocks),
        ("transactions", chain.transactions),
        ("finalizedBlocks", chain.final_rounds),
    ):
        db[name].insert_many([dict(row) for row in rows])
    return chain


def verify_vertical(chain, database, temporary):
    """Acquire, verify, aggregate, and save with real cursors; REST stays simulated."""
    from test_collector import Bench
    from test_gate import evidence

    results = []
    for width in (2000, 137):
        step(f"vertical run with chunk width {width}")
        bench = Bench(Path(temporary) / str(width), chain)
        reader = _MongoReader(database, TESTNET, remaining=lambda: 120.0)
        require(bench.init().state == "completed", "vertical start")
        scope = replace(evidence(chain), max_heights_per_run=2000)
        result = bench.run(width=width, mongo=reader, evidence=scope)
        require(result.state == "completed" and result.caught_up, "vertical run")
        require(result.blocks == 1249, "vertical block count")
        results.append(bench.snapshot())
    require(results[0] == results[1], "vertical chunk independence")


def denied(operation):
    try:
        operation()
    except OperationFailure as exc:
        require(exc.code == 13, "expected authorization rejection")
    else:
        raise FixtureCheckError("unexpected permission grant")


def verify(admin, port, container_id):
    password = seed(admin, container_id)
    chain = seed_vertical(admin)
    step("reader connection")
    with MongoClient(
        host="127.0.0.1",
        port=port,
        username="snr_fixture_user",
        password=password,
        authSource="catapult",
        directConnection=True,
        retryReads=False,
        retryWrites=False,
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        socketTimeoutMS=30000,
    ) as client:
        db = client["catapult"]
        reader = _MongoReader(db, TESTNET)
        step("read server version")
        require(reader.server_version() == IMAGE.partition(":")[2], "server version")
        step("read block identity")
        require(reader.block_identity(2).block_hash == (2).to_bytes(32, "big"), "identity")
        step("read block range")
        require([row.height for row in reader.blocks(2, 4)] == [2, 3, 4], "block range")
        step("read transactions and projection")
        top, embedded = reader.transactions(2, 4)
        require(len(top) == len(embedded) == 1, "transaction count")
        require(top[0].cosigners == (KEY,), "cosigner projection")
        require(embedded[0].aggregate_hash == top[0].transaction_hash, "aggregate parent")
        step("read finalization round")
        require(reader.finalized_round(1, 1).height == 2, "finalization")
        step("read timestamp start boundary")
        require(reader.first_at_or_after(90000).height == 3, "start boundary")
        step("read timestamp end boundary")
        require(reader.last_before(90000).height == 2, "end boundary")
        step("read empty transaction range")
        require(reader.transactions(3, 4) == ((), ()), "empty transaction range")
        with tempfile.TemporaryDirectory() as temporary:
            verify_vertical(chain, client[VERTICAL], temporary)
        # Explicitly denied operations only in this disposable authenticated fixture.
        step("deny insert")
        denied(lambda: db.blocks.insert_one({"fixture_canary": True}))
        step("deny index creation")
        denied(lambda: db.blocks.create_index("fixture_canary"))
        step("deny unrelated collection read")
        denied(lambda: db.isolation_canary.find_one({}))
        step("deny unrestricted database listing")
        denied(lambda: client["admin"].command({"listDatabases": 1, "authorizedDatabases": False}))
        require(admin["catapult"].blocks.count_documents({"fixture_canary": True}) == 0, "write")
        # Remove an index only from the disposable fixture; read must fail closed.
        step("reject missing index")
        admin["catapult"].blocks.drop_index("block.height_-1")
        try:
            reader.block_identity(2)
        except MongoReadError:
            pass
        else:
            raise FixtureCheckError("unsafe plan accepted")
        # The hint itself must fail too, independently of the advisory plan check.
        step("reject hinted find without index")
        try:
            list(
                db.blocks.find(
                    {"block.height": Int64(2)}, {"_id": 0}, limit=2, hint="block.height_-1"
                )
            )
        except OperationFailure as exc:
            require(exc.code == 2, "expected invalid hint rejection")
        else:
            raise FixtureCheckError("missing hint index accepted")


def main():
    try:
        with isolated_server() as (admin, port, container_id):
            verify(admin, port, container_id)
    except Exception as exc:
        # The first failure is reported before cleanup; also identify cleanup errors.
        report_failure(exc)
        print("isolated MongoDB: FAIL (see STEP and ERROR above)")
        return 1
    print("isolated MongoDB: PASS (fixed reads, projection, authorization, plan rejection)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
