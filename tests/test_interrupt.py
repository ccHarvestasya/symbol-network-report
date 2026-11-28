"""Ctrl-C: fixed exit code, accurate counts, safe resume, and no values in any error output."""

import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from sim_chain import SimChain
from symbol_network_report.cli import main
from symbol_network_report.mongo_reads import open_mongo
from symbol_network_report.storage import DataRoot, StatisticsStore
from test_cli import live, run, simulated  # noqa: F401

SECRET = "planted-secret-value"


def secrets(live_case: SimpleNamespace) -> tuple[str, ...]:
    chain: SimChain = live_case.chain
    hashes = (block["meta"]["hash"].hex() for block in chain.blocks[:3])
    return (SECRET, chain.seed.hex(), *hashes, "127.0.0.1", str(live_case.config), "sha256:")


def stopped(
    capsys: pytest.CaptureFixture[str], live_case: SimpleNamespace, *argv: object
) -> tuple[int, dict]:
    code = main([str(item) for item in (*argv, *live_case.args)])
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "Traceback" not in text
    for value in secrets(live_case):
        assert value not in text and value.upper() not in text
    return code, json.loads(captured.out.splitlines()[-1])


@pytest.fixture
def ready(
    simulated: SimpleNamespace,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> SimpleNamespace:
    """A registered, activated, and initialized generation in a simulated chain."""
    case, root = simulated, ["--data-root", simulated.root]
    chain_id = run(capsys, "chain", "inspect", "--show-chain-id", *case.args)[1][0]["chain_id"]
    approval = ["--chain-id", chain_id, "--reference", "ticket"]
    assert run(capsys, "chain", "register", *approval, *case.args)[0] == 0
    assert run(capsys, "chain", "activate", *approval, *root)[0] == 0
    start = ["collect", "init", "--start-height", "2", "--reference", "ticket"]
    assert run(capsys, *start, *case.args)[0] == 0
    return case


def interrupt_after(chain: SimChain, name: str, count: int) -> None:
    calls = []

    def hook(called: str) -> None:
        calls.append(called)
        if calls.count(name) == count:
            chain.before_find = lambda _name: None
            # The message and the context both stand for source values.
            try:
                raise ValueError(SECRET)
            except ValueError:
                raise KeyboardInterrupt(SECRET)  # noqa: B904

    chain.before_find = hook


def last_job(case: SimpleNamespace) -> dict:
    with DataRoot(case.root) as root:
        return root.jobs().rows()[-1]


@pytest.mark.parametrize(("count", "commits", "blocks"), [(1, 0, 0), (2, 1, 5), (4, 3, 15)])
def test_collect_reports_committed_counts_and_resumes(
    count: int,
    commits: int,
    blocks: int,
    ready: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = ("collect", "run", "--chunk-heights", "5", "--max-heights", "20")
    interrupt_after(ready.chain, "transactions", count)
    code, row = stopped(capsys, ready, *command)
    assert (code, row["state"], row["code"]) == (6, "interrupted", "interrupted")
    assert (row["commits"], row["blocks"]) == (commits, blocks)
    assert (last_job(ready)["state"], last_job(ready)["blocks"]) == ("interrupted", blocks)
    total = blocks
    for _ in range(3):
        code, row = stopped(capsys, ready, *command)
        assert code == 0
        total += row["blocks"]
    # Heights 2 to the finalized one, exactly once: nothing is repeated or skipped.
    assert (total, row["caught_up"]) == (ready.chain.final_height - 1, True)


def test_interrupt_inside_a_commit_rolls_back(
    ready: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = DataRoot.statistics
    fail = True

    def fault(_stage: str) -> None:
        if fail:
            raise KeyboardInterrupt(SECRET)

    def statistics(self: DataRoot, generation: object) -> StatisticsStore:
        return original(self, generation, fault=fault)

    monkeypatch.setattr(DataRoot, "statistics", statistics)
    code, row = stopped(capsys, ready, "collect", "run")
    assert (code, row["code"], row["blocks"]) == (6, "interrupted", 0)
    fail = False
    assert stopped(capsys, ready, "collect", "run")[1]["blocks"] == 20


def test_second_interrupt_while_recording(
    ready: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def again(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt(SECRET)

    interrupt_after(ready.chain, "transactions", 1)
    with monkeypatch.context() as patch:
        patch.setattr("symbol_network_report.storage.JobStore.finish", again)
        code, row = stopped(capsys, ready, "collect", "run")
    assert (code, row["code"]) == (6, "interrupted")
    assert stopped(capsys, ready, "collect", "run")[0] == 0
    with DataRoot(ready.root) as root:
        assert [job["state"] for job in root.jobs().rows()][-2:] == ["interrupted", "completed"]


@pytest.mark.parametrize(
    "command",
    [
        ("chain", "inspect"),
        ("chain", "register", "--chain-id", "ab" * 32, "--reference", "ticket"),
        ("collect", "init", "--start-height", "2", "--reference", "ticket"),
    ],
)
def test_other_live_commands(
    command: tuple,
    simulated: SimpleNamespace,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    interrupt_after(simulated.chain, "blocks", 1)
    if command[0] == "collect":
        # No generation yet: interrupt the registry read instead of a source read.
        with pytest.MonkeyPatch.context() as patch:

            def halt(_self: object) -> None:
                raise KeyboardInterrupt(SECRET)

            patch.setattr("symbol_network_report.storage.RegistryStore.load", halt)
            code, row = stopped(capsys, simulated, *command)
    else:
        code, row = stopped(capsys, simulated, *command)
    assert (code, row["code"]) == (6, "interrupted")


def test_interrupt_while_closing_the_connection(
    ready: SimpleNamespace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def closing(*_args: object, **_kwargs: object):
        try:
            yield ready.chain.mongo()
        finally:
            raise KeyboardInterrupt(SECRET)

    monkeypatch.setattr("symbol_network_report.cli.open_mongo", closing)
    code, row = stopped(capsys, ready, "chain", "inspect")
    assert (code, row["code"]) == (6, "interrupted")


@pytest.mark.parametrize("error", [ZeroDivisionError, OSError, MemoryError, UnicodeError])
def test_unexpected_errors_show_only_the_class(
    error: type[Exception], ready: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_name: str) -> None:
        raise error(SECRET) from ValueError(SECRET)

    ready.chain.before_find = fail
    assert stopped(capsys, ready, "chain", "inspect")[0] == 5


def test_background_errors_show_only_the_class(
    ready: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    class Finalizer:
        def __del__(self) -> None:
            raise RuntimeError(SECRET)

    def fail() -> None:
        raise LookupError(SECRET)

    def hook(_name: str) -> None:
        ready.chain.before_find = lambda _name: None
        worker = threading.Thread(target=fail, name=SECRET)
        worker.start()
        worker.join()
        Finalizer()

    before = threading.excepthook, sys.unraisablehook
    ready.chain.before_find = hook
    code = main([str(item) for item in ("chain", "inspect", *ready.args)])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err.splitlines() == [
        "internal error: LookupError",
        "internal error: RuntimeError",
    ]
    assert (threading.excepthook, sys.unraisablehook) == before


def test_driver_failure_hides_credentials(
    simulated: SimpleNamespace,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real driver fails against a closed loopback port with credentials configured."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    text = simulated.config.read_text().replace(
        'port = 1\nauth = "none"\ntls = false',
        f'port = {port}\nauth = "read_only"\ntls = false\nusername_env = "SNR_T_USER"\n'
        'password_env = "SNR_T_PASS"\nauth_database = "admin"',
    )
    simulated.config.write_text(text)
    proof = simulated.proof.read_text().replace('mongo_auth = "none"', 'mongo_auth = "read_only"')
    simulated.proof.write_text(proof)
    monkeypatch.setenv("SNR_T_USER", SECRET + "-user")
    monkeypatch.setenv("SNR_T_PASS", SECRET + "-pass")
    monkeypatch.setattr("symbol_network_report.mongo_reads.require_runtime_profile", lambda *_: 0)
    monkeypatch.setattr("symbol_network_report.cli.open_mongo", open_mongo)
    rest = simulated.chain.rest()
    monkeypatch.setattr("symbol_network_report.cli.open_rest", lambda *_a, **_k: nullcontext(rest))
    code, row = stopped(capsys, simulated, "chain", "inspect", "--budget-seconds", "1")
    assert (code, row["state"]) == (3, "deferred")
    assert str(port) not in json.dumps(row)


CHILD = """
    import sys, time
    from contextlib import nullcontext
    from pathlib import Path
    import symbol_network_report.cli as cli
    from sim_chain import SimChain

    chain = SimChain()

    def block(name):
        if name == "transactions":
            Path(sys.argv[1]).touch()
            time.sleep(60)

    chain.before_find = block
    cli.require_runtime_profile = lambda *_a: None
    cli.check_start = cli.check_capacity = lambda _p: None
    cli.open_rest = lambda *_a, **_k: nullcontext(chain.rest())
    cli.open_mongo = lambda *_a, **_k: nullcontext(chain.mongo())
    raise SystemExit(cli.main(sys.argv[2:]))
"""


def test_real_signal_in_a_separate_process(ready: SimpleNamespace, tmp_path: Path) -> None:
    marker = tmp_path / "reading"
    process = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(CHILD), str(marker), "collect", "run"]
        + [str(item) for item in ready.args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parent), "SNR_T_PASS": SECRET},
    )
    try:
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline and process.poll() is None:
            time.sleep(0.02)
        assert marker.exists()
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=30)
    finally:
        process.kill()
        process.wait()
    assert (process.returncode, err) == (6, "")
    assert json.loads(out) == {
        "state": "interrupted",
        "code": "interrupted",
        "commits": 0,
        "blocks": 0,
        "caught_up": False,
    }
    for value in secrets(ready):
        assert value not in out
    assert last_job(ready)["state"] == "interrupted"
