"""The trial runner drives the real CLI on a simulated chain, and stops at any surprise."""

import importlib.util
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from symbol_network_report.storage import DataRoot
from test_cli import edit, live  # noqa: F401

PATH = Path(__file__).parents[1] / "tools" / "phase1" / "run_live_trial.py"
PREFIX = "exec -- uv run --locked --no-sync symbol-network-report"

# Stands in for mise: the expected prefix, then the real CLI with simulated transports.
CHILD = """
    import os, sys, time
    from contextlib import nullcontext
    from pathlib import Path
    sys.path.insert(0, {tests!r})
    import symbol_network_report.cli as cli
    from sim_chain import SimChain

    assert " ".join(sys.argv[1:8]) == {prefix!r}
    argv = sys.argv[8:]
    name = " ".join(argv[:2])
    with open({calls!r}, "a") as stream:
        print(name, file=stream)
    if name in os.environ.get("T_FAKE", "").split(","):
        print(os.environ["T_OUT"])
        raise SystemExit(int(os.environ["T_CODE"]))
    chain = SimChain()
    if os.environ.get("T_FINAL"):
        chain.finalize(int(os.environ["T_FINAL"]))

    def wait(read):
        if read == "transactions" and os.environ.get("T_WAIT"):
            Path(os.environ["T_WAIT"]).touch()
            time.sleep(60)

    chain.before_find = wait
    cli.check_start = cli.check_capacity = lambda _p: None
    cli.open_rest = lambda *_a, **_k: nullcontext(chain.rest())
    cli.open_mongo = lambda *_a, **_k: nullcontext(chain.mongo())
    raise SystemExit(cli.main(argv))
"""


@pytest.fixture
def trial(tmp_path: Path, live: SimpleNamespace) -> SimpleNamespace:  # noqa: F811
    home = tmp_path / "home"
    base = home / "snr-live-p106"
    for name in ("config", "evidence", "data", "records"):
        (base / name).mkdir(parents=True, mode=0o700)
    base.joinpath("config", "testnet.toml").write_bytes(live.config.read_bytes())
    proof = base / "evidence" / "testnet.toml"
    proof.write_bytes(live.proof.read_bytes())
    proof.chmod(0o600)
    tools = tmp_path / "bin"
    tools.mkdir()
    calls = tmp_path / "calls"
    body = textwrap.dedent(CHILD).format(
        tests=str(Path(__file__).parent), prefix=PREFIX, calls=str(calls)
    )
    stub(tools / "mise", body)
    stub(tools / "git", "import os, sys\nif 'status' in sys.argv: print(os.getenv('T_DIRTY', ''))")
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(home)}
    return SimpleNamespace(
        base=base, root=base / "data" / "trial", proof=proof, calls=calls, env=env, live=live
    )


def stub(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(0o700)


def command(*argv: str) -> list[str]:
    return [sys.executable, "-I", str(PATH), *argv]


def run(trial: SimpleNamespace, *argv: str, **env: str) -> tuple[int, str]:
    done = subprocess.run(
        command(*argv), env={**trial.env, **env}, capture_output=True, text=True, timeout=60
    )
    assert "Traceback" not in done.stderr
    private(trial, done.stdout + done.stderr)
    return done.returncode, done.stdout


def private(trial: SimpleNamespace, text: str) -> None:
    records = list((trial.base / "records").iterdir())
    assert all(item.stat().st_mode & 0o077 == 0 for item in records)
    text += "".join(item.read_text() for item in records)
    values = [trial.live.chain.seed.hex(), "127.0.0.1", "sha256:"]
    if trial.root.exists():
        folder = trial.root / "chains" / "testnet"
        values += [item.name for item in folder.iterdir()] if folder.exists() else []
    for value in values:
        assert value not in text


def called(trial: SimpleNamespace) -> list[str]:
    return trial.calls.read_text().splitlines() if trial.calls.exists() else []


SEQUENCE = ["chain inspect", "chain register", "chain activate", "collect init", "collect run"]


def test_first_and_second(trial: SimpleNamespace) -> None:
    code, out = run(trial, "first", "50")
    assert (code, called(trial)) == (0, SEQUENCE)
    assert '"blocks": 20' in out and "max_rss_kib=" in out and out.endswith("OK first\n")
    assert len(list((trial.root / "chains" / "testnet").iterdir())) == 1
    assert run(trial, "second", T_FINAL="65")[0] == 0
    with DataRoot(trial.root) as root:
        jobs = [row["blocks"] for row in root.jobs().rows() if row["blocks"]]
    assert jobs == [20, 15]
    assert called(trial) == [*SEQUENCE, "collect run"]
    assert run(trial, "second") == (1, "STOP second has already completed\n")
    assert run(trial, "first", "50") == (1, "STOP trial data already exists\n")
    assert called(trial) == [*SEQUENCE, "collect run"]


def test_second_without_new_heights(trial: SimpleNamespace) -> None:
    assert run(trial, "first", "50")[0] == 0
    code, out = run(trial, "second")
    assert code == 0 and '"blocks": 0' in out


@pytest.mark.parametrize("name", SEQUENCE)
def test_failure_stops_there(name: str, trial: SimpleNamespace) -> None:
    out = '{"state": "blocked", "code": "x", "chain_id": "127.0.0.1"}'
    code, text = run(trial, "first", "50", T_FAKE=name, T_CODE="4", T_OUT=out)
    assert code == 4 and "STOP" in text and "OK first" not in text
    assert called(trial) == SEQUENCE[: SEQUENCE.index(name) + 1]
    assert run(trial, "second") == (1, "STOP first has not completed\n")


@pytest.mark.parametrize(
    "out",
    [
        "",
        "not json",
        "[]",
        '{"independent_seed_matched": true}',
        '{"independent_seed_matched": true, "chain_id": "ab"}',
        '{"independent_seed_matched": true, "chain_id": 1}',
        '{"independent_seed_matched": 1, "chain_id": "' + "ab" * 32 + '"}',
    ],
)
def test_unexpected_inspect_never_registers(out: str, trial: SimpleNamespace) -> None:
    code, _ = run(trial, "first", "50", T_FAKE="chain inspect", T_CODE="0", T_OUT=out)
    assert (code, called(trial)) == (1, ["chain inspect"])
    assert not trial.root.exists()


def test_another_seed_never_registers(trial: SimpleNamespace) -> None:
    edit(trial.proof, trial.live.chain.seed.hex(), "0" * 64)
    code, out = run(trial, "first", "50")
    assert (code, called(trial)) == (4, ["chain inspect"])
    assert "independent_seed_mismatch" in out and not trial.root.exists()


@pytest.mark.parametrize("out", ['{"commits": 1, "blocks": 19}', '{"commits": 2, "blocks": 20}'])
def test_partial_first_collect_is_not_accepted(out: str, trial: SimpleNamespace) -> None:
    code, text = run(trial, "first", "50", T_FAKE="collect run", T_CODE="0", T_OUT=out)
    assert code == 1 and "OK first" not in text


@pytest.mark.parametrize("blocks", ["21", "-1", "true", "null"])
def test_unexpected_second_collect(blocks: str, trial: SimpleNamespace) -> None:
    assert run(trial, "first", "50")[0] == 0
    out = f'{{"blocks": {blocks}}}'
    code, _ = run(trial, "second", T_FAKE="collect run", T_CODE="0", T_OUT=out)
    assert code == 1


@pytest.mark.parametrize("argv", [(), ("first",), ("first", "20"), ("first", "x"), ("third",)])
def test_invalid_arguments(argv: tuple, trial: SimpleNamespace) -> None:
    assert (run(trial, *argv)[0], called(trial)) == (2, [])


def test_changed_working_tree(trial: SimpleNamespace) -> None:
    assert run(trial, "first", "50", T_DIRTY=" M x") == (1, "STOP working tree has changes\n")
    assert called(trial) == []


def test_interrupt_is_recorded_and_stops(trial: SimpleNamespace, tmp_path: Path) -> None:
    marker = tmp_path / "reading"
    process = subprocess.Popen(
        command("first", "50"),
        env={**trial.env, "T_WAIT": str(marker)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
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
    assert '"interrupted"' in out and "OK first" not in out
    private(trial, out)
    with DataRoot(trial.root) as root:
        assert root.jobs().rows()[-1]["state"] == "interrupted"


def test_time_limit_interrupts_the_whole_group() -> None:
    spec = importlib.util.spec_from_file_location("run_live_trial", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    body = "import time\ntry:\n  time.sleep(60)\nexcept KeyboardInterrupt:\n  print('{}')"
    wrapped = ["sh", "-c", 'trap : INT; "$@"', "sh", sys.executable, "-c", body]
    started = time.monotonic()
    assert module.execute(wrapped, limit=2) == (0, "{}\n", True)
    assert time.monotonic() - started < 30


def test_interrupted_step_never_continues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("run_live_trial", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "snr-live-p106" / "records").mkdir(parents=True)
    monkeypatch.setattr(module.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module, "git", lambda *_a: "")
    trial = module.Trial("first")
    monkeypatch.setattr(module, "execute", lambda _c: (0, "{}", True))
    with pytest.raises(module.Stop) as stop:
        trial.step("inspect", "chain", "inspect")
    os.close(trial.log)
    assert stop.value.code == 6
