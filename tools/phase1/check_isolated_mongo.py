"""Explicit integration test against a disposable local Docker MongoDB only.

Never accepts a MongoDB URI, host, port, container name, or production credentials.
Requires an already-present official mongo:7.0.45 image and local Docker access.
"""

import json
import secrets
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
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
HASH = b"h" * 32
KEY = b"k" * 32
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


def failure_label(exc, client):
    """Exception class names and numeric codes only, never messages or addresses."""
    label = type(exc).__name__
    if isinstance(exc, OperationFailure) and type(exc.code) is int:
        return f"{label} code={exc.code}"
    # Server selection wraps the actual connection error; name its classes too.
    for server in client.topology_description.server_descriptions().values():
        error = server.error
        while error is not None:
            label += f"/{type(error).__name__}"
            if isinstance(error, OSError) and type(error.errno) is int:
                label += f" errno={error.errno}"
            error = error.__cause__
    return label


def container_state(container_id):
    state = json.loads(docker("inspect", container_id))[0]["State"]
    return {
        "Status": state["Status"] if state["Status"] in KNOWN_STATUSES else "other",
        "ExitCode": int(state["ExitCode"]),
        "OOMKilled": bool(state["OOMKilled"]),
    }


def diagnose(failures, state, elapsed):
    print(f"isolated MongoDB: DIAG elapsed={elapsed:.0f}s", flush=True)
    for label, count in failures.most_common():
        print(f"isolated MongoDB: DIAG ping {label} x{count}", flush=True)
    print(
        "isolated MongoDB: DIAG container "
        + " ".join(f"{key}={value}" for key, value in state.items()),
        flush=True,
    )


@contextmanager
def isolated_server():
    token = secrets.token_hex(16)
    name = f"snr-isolated-{token}"
    password = secrets.token_hex(32)
    container_id = None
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
            "--memory=1g",
            "--cpus=1",
            "--tmpfs",
            "/data/db:rw,size=256m",
            "--tmpfs",
            "/data/configdb:rw,size=64m",
            "--env",
            "MONGO_INITDB_ROOT_USERNAME=snr_fixture_admin",
            "--env",
            f"MONGO_INITDB_ROOT_PASSWORD={password}",
            IMAGE,
            "--wiredTigerCacheSizeGB",
            "0.25",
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
            failures = Counter()
            while True:
                try:
                    admin.admin.command("ping")
                    break
                except PyMongoError as exc:
                    failures[failure_label(exc, admin)] += 1
                    state = container_state(container_id)
                    if state["Status"] != "running" or time.monotonic() >= deadline:
                        diagnose(failures, state, time.monotonic() - started)
                        raise FixtureCheckError("isolated server readiness failed") from None
                    time.sleep(1)
            step("server version")
            require(admin.server_info()["version"] == "7.0.45", "fixture version mismatch")
            # The random root credential exists only in this newly created container.
            yield admin, port
    except Exception as exc:
        report_failure(exc)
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


def seed(admin):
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
    step("seed collection-scoped role and user")
    db.create_collection("isolation_canary")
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
    password = secrets.token_hex(32)
    db.command(
        "createUser",
        "snr_fixture_user",
        pwd=password,
        roles=[{"role": "snr_fixture_reader", "db": "admin"}],
    )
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


def verify(admin, port):
    password = seed(admin)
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
        with isolated_server() as (admin, port):
            verify(admin, port)
    except Exception as exc:
        # The first failure is reported before cleanup; also identify cleanup errors.
        report_failure(exc)
        print("isolated MongoDB: FAIL (see STEP and ERROR above)")
        return 1
    print("isolated MongoDB: PASS (fixed reads, projection, authorization, plan rejection)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
