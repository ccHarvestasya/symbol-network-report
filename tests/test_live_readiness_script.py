"""The operator-run pre-check: fixed reads only, and no raw values in its output."""

import importlib.util
import json
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess
from types import ModuleType

import pytest

PATH = Path(__file__).parents[1] / "tools" / "phase1" / "check_live_readiness.py"
SECRET = "planted-secret"
DIGEST = "sha256:" + "a" * 64
ARGS = ["--client", "c-name", "--broker", "b-name", "--db", "d-name", "--rest", "r-name"]


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_live_readiness", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.calls = []
    module.override = {}

    def fake(command: list[str], **_kwargs: object) -> CompletedProcess:
        assert command[:3] == list(module.DOCKER)
        arguments = command[3:]
        module.calls.append(arguments)
        kind = arguments[0] if arguments[0] != "exec" else arguments[2]
        default = {
            "inspect": f"running\t0\tfalse\tregistry.{SECRET}/catapult:gcc-1.0.3.11\tsha256:id\n",
            "image": json.dumps([f"registry.{SECRET}/catapult@{DIGEST}"]),
            "stats": "0.70% 65.50%\n",
            "port": "27017/tcp -> 127.0.0.1:27999\n3000/tcp -> 127.0.0.1:3999\n",
            "mongod": f"db version v7.0.45\nBuild Info: {SECRET}\n",
            "sh": "1 0 0 0\n",
            "df": f"Filesystem 1K Used Avail Use% Mounted\n/{SECRET} 1 1 1 52% /data/db\n",
        }
        value = module.override.get(kind, default[kind])
        if value is None:
            raise CalledProcessError(1, command, SECRET, SECRET)
        return CompletedProcess(command, 0, value, "")

    heights = iter([100, 106])

    def get(_port: int, path: str) -> dict:
        module.calls.append(["GET", path])
        if path == "/node/health":
            return {"status": {"apiNode": "up", "db": "up"}, "extra": SECRET}
        height = next(heights)
        final = {"height": str(height - 20), "hash": SECRET}
        return {"height": str(height), "latestFinalizedBlock": final}

    host = {"available_gib": 10.0, "root_free_percent": 48.0, "io_wait_percent": [0.0] * 3}
    module.real_run = module.subprocess.run
    monkeypatch.setattr(module.subprocess, "run", fake)
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)
    monkeypatch.setattr(module, "get", get)
    monkeypatch.setattr(module, "host", lambda: host)
    return module


def execute(script: ModuleType, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, str]:
    code = script.main([*ARGS, "--rest-port", "3999", *extra])
    captured = capsys.readouterr()
    text = captured.out + captured.err
    for value in (SECRET, DIGEST, "127.0.0.1", "3999", "c-name", "d-name", "Traceback"):
        assert value not in text
    return code, text


def test_clean_report_and_fixed_reads(
    script: ModuleType, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    target = tmp_path / "digests.json"
    code, text = execute(script, capsys, "--digest-file", str(target))
    report = json.loads(text)
    assert (code, report["problems"]) == (0, [])
    assert report["database"]["published"] == "loopback_only"
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(target.read_text())["client"] == [DIGEST]
    allowed = {"inspect", "image", "stats", "port", "exec", "GET"}
    assert {call[0] for call in script.calls} <= allowed
    for call in script.calls:
        if call[0] in ("inspect", "image"):
            assert "--format" in call
        if call[0] == "exec":
            assert call[1] == "d-name"
            assert call[2] in ("mongod", "sh", "df")
            assert "mongosh" not in call
        if call[0] == "GET":
            assert call[1] in ("/node/health", "/chain/info")


@pytest.mark.parametrize(
    ("kind", "value", "problem"),
    [
        ("port", "27017/tcp -> 0.0.0.0:27999\n3000/tcp -> 127.0.0.1:3999\n", "publication"),
        ("port", "27017/tcp -> 127.0.0.1:1\n27017/tcp -> [::]:1\n", "publication"),
        ("image", "null", "db_digest"),
        ("stats", "0.1% 85.00%\n", "db_memory"),
        ("inspect", "restarting\t3\tfalse\tx:y\tid\n", "client_state"),
        ("df", "h\n/x 1 1 1 95% /data/db\n", "data_disk"),
    ],
)
def test_problems(
    kind: str,
    value: str,
    problem: str,
    script: ModuleType,
    capsys: pytest.CaptureFixture[str],
) -> None:
    script.override[kind] = value
    code, text = execute(script, capsys)
    assert code == 3
    assert problem in json.loads(text)["problems"]


@pytest.mark.parametrize("kind", ["inspect", "image", "stats", "port", "mongod", "sh", "df"])
@pytest.mark.parametrize("value", [None, SECRET, ""])
def test_failures_are_sanitized(
    kind: str, value: str | None, script: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    script.override[kind] = value
    code, _text = execute(script, capsys)
    assert code in (1, 3)


def test_existing_digest_file_is_kept(
    script: ModuleType, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    target = tmp_path / "digests.json"
    target.write_text("keep")
    assert execute(script, capsys, "--digest-file", str(target))[0] == 1
    assert target.read_text() == "keep"


def test_authentication_probe_counts_only(script: ModuleType, tmp_path: Path) -> None:
    """Runs against a fake tree; the host's real processes must never be read by tests."""
    processes = {
        "1": ("sh", ["sh"], []),
        "7": ("mongod", ["mongod", "--auth", "--config", SECRET], ["X=" + SECRET]),
        "8": ("cat", ["cat", "--auth"], ["MONGO_INITDB_ROOT_USERNAME=" + SECRET]),
    }
    for pid, (comm, arguments, variables) in processes.items():
        folder = tmp_path / pid
        folder.mkdir()
        (folder / "comm").write_text(comm + "\n")
        (folder / "cmdline").write_text("\0".join(arguments) + "\0")
        (folder / "environ").write_text("\0".join(variables) + "\0")
    assert script.AUTH.count("/proc") == 1
    text = script.AUTH.replace("/proc", str(tmp_path))
    done = script.real_run(["sh", "-c", text], capture_output=True, text=True, timeout=30)
    assert (done.stdout, done.stderr) == ("1 1 1 0\n", "")


def test_interrupt(
    script: ModuleType, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def halt(_seconds: float) -> None:
        raise KeyboardInterrupt(SECRET)

    monkeypatch.setattr(script.time, "sleep", halt)
    assert execute(script, capsys)[0] == 6
