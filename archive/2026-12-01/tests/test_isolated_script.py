"""The operator-run isolation script stays importable; only its vertical part runs here."""

import importlib.util
import json
import socket
import struct
import threading
from collections import Counter
from pathlib import Path
from subprocess import CalledProcessError
from types import ModuleType

import pytest
from pymongo.errors import OperationFailure

from sim_chain import SimChain, _Database

PATH = Path(__file__).parents[1] / "tools" / "phase1" / "check_isolated_mongo.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_isolated_mongo", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_vertical_part_with_simulated_database(tmp_path: Path) -> None:
    """No Docker or MongoDB: the same function is used against the disposable server."""
    chain = SimChain(tip=1300, finalized=1250, step_ms=30_000)
    load().verify_vertical(chain, _Database(chain), tmp_path)


def test_log_summary_drops_text_and_unknown_events() -> None:
    """Only ids, severities, components, fixed names, and timing survive."""

    def row(second: int, event: int, severity: str = "I", component: str = "NETWORK") -> str:
        date = {"$date": f"2026-11-29T06:00:{second:02d}.000+09:00"}
        return json.dumps(
            {"t": date, "s": severity, "c": component, "id": event, "msg": "SECRET", "attr": "SEC"}
        )

    text = "\n".join(
        [
            "about to fork child process SECRET",
            row(0, 4615611, component="CONTROL"),
            row(1, 99),
            row(2, 23016),
            row(3, 77, "E", "SECRET lower"),
            "mongodb://SECRET",
            '{"t": "SECRET"}',
        ]
    )
    rows = load().summarize_log(text)
    assert rows == [
        "log phase=1 id=4615611 s=I c=CONTROL event=mongod-starting x1 at=0.0s",
        "log phase=1 id=23016 s=I c=NETWORK event=waiting-for-connections x1 at=2.0s",
        "log phase=1 id=77 s=E c=other event=- x1 at=3.0s",
        "log note=forking-init-mongod x1",
        "log note=unclassified x2",
    ]


def test_listener_classes() -> None:
    script = load()
    head = "  sl  local_address rem_address   st\n"
    for address, expected in (
        ("0100007F", "loopback"),
        ("00000000", "any"),
        ("0" * 32, "any"),
        ("0" * 24 + "01000000", "loopback"),
        ("020011AC", "other"),
    ):
        assert script.listeners(f"{head} 0: {address}:6989 00000000:0000 0A x") == expected
    # Established connections and other ports are not listeners.
    assert script.listeners(f"{head} 0: 00000000:6989 00000000:0000 01 x") == "none"
    assert script.listeners(f"{head} 0: 00000000:1F90 00000000:0000 0A x") == "none"


@pytest.mark.parametrize("mode", ["refused", "accepted-then-closed", "accepted-open", "reset"])
def test_tcp_probe_with_real_sockets(mode: str) -> None:
    """Unlike the pymongo label, these four states stay distinguishable."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        held = []

        def serve() -> None:
            conn, _ = server.accept()
            if mode == "accepted-open":
                held.append(conn)
                return
            if mode == "reset":
                linger = struct.pack("ii", 1, 0)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            conn.close()

        if mode != "refused":
            server.listen()
            threading.Thread(target=serve, daemon=True).start()
        assert load().tcp_probe("127.0.0.1", port) == mode
        for conn in held:
            conn.close()


def test_diagnosis_output_is_fixed_and_survives_failures(monkeypatch, capsys) -> None:
    script = load()

    def broken(*_args, **_kwargs):
        raise CalledProcessError(1, ["docker", "SECRET"], "SECRET", "SECRET")

    monkeypatch.setattr(script, "docker", broken)
    monkeypatch.setattr(script, "log_rows", broken)
    monkeypatch.setattr(script, "pymongo_stages", broken)
    script.diagnose("id", 1, "SECRET", Counter(["ServerSelectionTimeoutError"]), [], 3.4)
    out = capsys.readouterr().out
    assert "SECRET" not in out
    assert "DIAG container unavailable CalledProcessError" in out
    assert script.failure_label(OperationFailure("SECRET", 18)) == "OperationFailure code=18"


def test_storage_numbers_and_fixed_phrases(monkeypatch) -> None:
    script = load()
    listing = " 262144 250000 12144\n104857600 204800\n104857600 8"
    monkeypatch.setattr(script, "inside", lambda *_: listing)
    assert script.storage("id") == (
        "size=262144KiB used=250000KiB avail=12144KiB journal-files=2 "
        "journal-bytes=209715200 journal-allocated=104861696"
    )
    line = {
        "t": {"$date": "2026-11-29T06:00:00.000+09:00"},
        "s": "E",
        "c": "WT",
        "id": 22435,
        "attr": {"error": 28, "message": "SECRET: No space left on device"},
    }
    rows = script.summarize_log(json.dumps(line))
    assert rows[-2:] == ["log note=error-number-28 x1", "log note=log-no-space x1"]
    assert "SECRET" not in "".join(rows)


def test_memory_numbers_only(monkeypatch) -> None:
    script = load()
    text = "oom_kill 0\nshmem 4096\nunknown 9\nmemory.current 8192\nmemory.max max\nmemory.peak"
    monkeypatch.setattr(script, "inside", lambda *_: text)
    assert script.cgroup("id") == "oom_kill=0 shmem=4096 memory.current=8192"


def test_container_space_budget() -> None:
    """Five 100 MiB journal files plus data fit, and the memory limit covers a full tmpfs."""
    script = load()
    assert script.DATA_TMPFS_MIB >= 5 * 100 + 128
    assert script.DATA_TMPFS_MIB + script.CACHE_MIB + 128 <= script.MEMORY_MIB == 1024
