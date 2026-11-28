"""Operator-run, read-only pre-check for the P1-06 live trial (decision D1).

Runs only fixed `docker inspect/port/stats/exec` reads and GET /node/health and /chain/info.
MongoDB is never queried. Prints classifications and numbers; never container names, addresses,
environment values, hashes, or raw command output. Image digests go only to a private file that
the administrator names, because the evidence file needs them.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
ROLES = ("client", "broker", "db", "rest")
DIGEST = re.compile(r"@(sha256:[0-9a-f]{64})$")
TAG = re.compile(r":([0-9A-Za-z][0-9A-Za-z._-]{0,63})$")
VERSION = re.compile(r"^db version v([0-9]{1,3}(?:\.[0-9]{1,3}){2})$")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
# Counts only; arguments and variables themselves never leave the container.
AUTH = (
    "n=0; a=0; c=0; e=0; for p in /proc/[0-9]*; do "
    '[ "$(cat $p/comm 2>/dev/null)" = mongod ] || continue; n=$((n+1)); '
    "a=$((a+$(tr '\\0' '\\n' <$p/cmdline | grep -cE '^--(auth|keyFile|clusterAuthMode)'))); "
    "c=$((c+$(tr '\\0' '\\n' <$p/cmdline | grep -cE '^(--config|-f)'))); "
    "e=$((e+$(tr '\\0' '\\n' <$p/environ | grep -c '^MONGO_INITDB_ROOT_USERNAME='))); "
    "done; echo $n $a $c $e"
)
MAX_BYTES = 65536


class CheckError(RuntimeError):
    """Fixed reason; no command output."""


def docker(*arguments: str) -> str:
    try:
        done = subprocess.run(
            [*DOCKER, *arguments], capture_output=True, text=True, timeout=30, check=True
        )
    except OSError, ValueError, subprocess.SubprocessError:
        raise CheckError("docker read failed") from None
    return done.stdout


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object) -> None:
        return None


def get(port: int, path: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=15) as response:
            body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError
        document = json.loads(body)
    except Exception:
        raise CheckError("REST read failed") from None
    if type(document) is not dict:
        raise CheckError("REST read failed")
    return document


def publication(text: str, private_port: str) -> str:
    """Classify published addresses without keeping them."""
    hosts = [
        line.split("->", 1)[1].strip().rsplit(":", 1)[0]
        for line in text.splitlines()
        if line.startswith(private_port + "/tcp") and "->" in line
    ]
    if not hosts:
        return "not_published"
    if all(host in ("127.0.0.1", "[::1]") for host in hosts):
        return "loopback_only"
    return "NOT_LOOPBACK"


def image(name: str) -> tuple[dict, list[str]]:
    text = docker(
        "inspect",
        "--format",
        "{{.State.Status}}\t{{.RestartCount}}\t{{.State.OOMKilled}}\t{{.Config.Image}}\t{{.Image}}",
        name,
    )
    try:
        status, restarts, oom, reference, image_id = text.strip("\n").split("\t")
    except ValueError:
        raise CheckError("unexpected container state") from None
    digests = json.loads(
        docker("image", "inspect", "--format", "{{json .RepoDigests}}", image_id) or "null"
    )
    found = sorted({m[1] for item in digests or [] if (m := DIGEST.search(str(item)))})
    tag = TAG.search(reference)
    row = {
        "status": status if status in ("running", "restarting", "exited", "paused") else "other",
        "restarts": int(restarts),
        "oom_killed": oom == "true",
        "tag": tag[1] if tag else "unknown",
        "digest_count": len(found),
    }
    return row, found


def percent(text: str) -> float:
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]+)?%", text):
        raise CheckError("unexpected resource value")
    return float(text[:-1])


def containers(names: dict[str, str]) -> tuple[dict, dict[str, list[str]]]:
    rows, digests = {}, {}
    for role, name in names.items():
        rows[role], digests[role] = image(name)
        text = docker("stats", "--no-stream", "--format", "{{.CPUPerc}} {{.MemPerc}}", name)
        cpu, memory = text.split()
        rows[role] |= {"cpu_percent": percent(cpu), "memory_percent": percent(memory)}
    return rows, digests


def database(name: str) -> dict:
    version = VERSION.match((docker("exec", name, "mongod", "--version").splitlines() or [""])[0])
    counts = [int(line) for line in docker("exec", name, "sh", "-c", AUTH).split()]
    if len(counts) != 4 or counts[0] != 1:
        raise CheckError("unexpected authentication check")
    disk = docker("exec", name, "df", "-P", "/data/db").splitlines()[-1].split()
    return {
        "mongod_version": version[1] if version else "unknown",
        "published": publication(docker("port", name), "27017"),
        "auth_arguments": counts[1],
        "config_file_arguments": counts[2],
        "root_user_variables": counts[3],
        "data_used_percent": percent(disk[4]),
    }


def heights(port: int) -> dict:
    status = get(port, "/node/health").get("status")
    info = get(port, "/chain/info")
    try:
        final = info["latestFinalizedBlock"]
        return {
            "api_up": status["apiNode"] == "up",
            "db_up": status["db"] == "up",
            "height": int(info["height"]),
            "finalized": int(final["height"]),
        }
    except KeyError, TypeError, ValueError:
        raise CheckError("unexpected REST response") from None


def host() -> dict:
    memory = Path("/proc/meminfo").read_text(encoding="ascii")
    available = int(re.search(r"^MemAvailable:\s+(\d+)", memory, re.M)[1])

    def ticks() -> tuple[int, int]:
        line = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0]
        fields = [int(value) for value in line.split()[1:9]]
        return sum(fields), fields[4]

    waits = []
    for _ in range(3):
        before = ticks()
        time.sleep(1)
        after = ticks()
        waits.append(round(100 * (after[1] - before[1]) / max(after[0] - before[0], 1), 1))
    usage = os.statvfs("/")
    return {
        "available_gib": round(available / 1024**2, 1),
        "root_free_percent": round(100 * usage.f_bavail / usage.f_blocks, 1),
        "io_wait_percent": waits,
    }


def problems(report: dict) -> list[str]:
    """Provisional start conditions from section 4 of the preparation record."""
    found = []
    machine = report["host"]
    if machine["available_gib"] < 4:
        found.append("memory_available")
    if machine["root_free_percent"] < 10:
        found.append("disk_free")
    if min(machine["io_wait_percent"]) >= 10:
        found.append("io_wait")
    for role, row in report["containers"].items():
        if row["status"] != "running" or row["oom_killed"]:
            found.append(f"{role}_state")
        if row["digest_count"] != 1:
            found.append(f"{role}_digest")
    if report["containers"]["db"]["memory_percent"] >= 85:
        found.append("db_memory")
    if report["client_broker_same_digest"] is not True:
        found.append("client_broker_digest")
    data = report["database"]
    if data["mongod_version"] == "unknown":
        found.append("mongod_version")
    if data["published"] != "loopback_only" or report["rest_published"] != "loopback_only":
        found.append("publication")
    if data["data_used_percent"] > 90:
        found.append("data_disk")
    first, last = report["chain"]
    if not all(row[key] for row in (first, last) for key in ("api_up", "db_up")):
        found.append("node_health")
    if last["height"] <= first["height"]:
        found.append("height_not_advancing")
    if last["finalized"] < first["finalized"]:
        found.append("finalized_regressed")
    return found


def save_digests(path: Path, digests: dict[str, list[str]]) -> None:
    """New private file only; nothing existing is replaced."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(path, flags, 0o600), "w", encoding="ascii") as stream:
            json.dump(digests, stream, indent=2)
    except OSError:
        raise CheckError("cannot create digest file") from None


def collect(names: dict[str, str], port: int, interval: int) -> tuple[dict, dict[str, list[str]]]:
    rows, digests = containers(names)
    chain = [heights(port)]
    report = {
        "host": host(),
        "containers": rows,
        "client_broker_same_digest": bool(digests["client"])
        and digests["client"] == digests["broker"],
        "database": database(names["db"]),
        "rest_published": publication(docker("port", names["rest"]), "3000"),
        "chain": chain,
    }
    time.sleep(interval)
    chain.append(heights(port))
    report["problems"] = problems(report)
    return report, digests


def _name(value: str) -> str:
    if not NAME.fullmatch(value):
        raise argparse.ArgumentTypeError("invalid container name")
    return value


def _seconds(value: str) -> int:
    if not value.isdecimal() or not 60 <= int(value) <= 600:
        raise argparse.ArgumentTypeError("expected 60 to 600")
    return int(value)


def _port(value: str) -> int:
    if not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("invalid port")
    return int(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for role in ROLES:
        parser.add_argument(f"--{role}", type=_name, required=True, help="container name")
    parser.add_argument("--rest-port", type=_port, required=True, help="loopback REST port")
    parser.add_argument("--interval", type=_seconds, default=180)
    parser.add_argument("--digest-file", type=Path, help="new private file outside Git")
    args = parser.parse_args(argv)
    try:
        report, digests = collect(
            {role: getattr(args, role) for role in ROLES}, args.rest_port, args.interval
        )
        if args.digest_file is not None:
            save_digests(args.digest_file, digests)
    except CheckError as error:
        print(f"ERROR {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("ERROR interrupted", file=sys.stderr)
        return 6
    except Exception as error:
        # Only the class name: messages may contain raw command output.
        print(f"ERROR {type(error).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 3 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
