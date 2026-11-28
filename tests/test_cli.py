"""Offline CLI smoke tests."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest

from sim_chain import SimChain
from symbol_network_report.cli import main
from symbol_network_report.storage import DataRoot


def test_no_arguments_print_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: symbol-network-report" in capsys.readouterr().out


def test_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "--version" in capsys.readouterr().out


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    expected = f"symbol-network-report {version('symbol-network-report')}"
    assert capsys.readouterr().out.strip() == expected


def test_unknown_command_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["nonexistent"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def run(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, list[dict]]:
    code = main([str(item) for item in argv])
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    return code, [json.loads(line) for line in captured.out.splitlines()]


def test_offline_lists(capsys: pytest.CaptureFixture[str]) -> None:
    code, rows = run(capsys, "profiles", "list")
    assert (code, len(rows)) == (0, 3)
    assert not any(row["runtime_enabled"] for row in rows)
    code, rows = run(capsys, "metrics", "validate")
    assert (code, rows[0]["valid"]) == (0, True)
    code, rows = run(capsys, "metrics", "list")
    assert len(rows[0]["metrics"]) == 47


@pytest.fixture
def live(tmp_path: Path) -> SimpleNamespace:
    """Valid operator files for a simulated chain; profiles remain candidates."""
    chain = SimChain()
    config = tmp_path / "config.toml"
    config.write_text(
        "config_version = 1\n[networks.testnet]\nenabled = true\n"
        '[networks.testnet.mongo]\nhost = "127.0.0.1"\nport = 1\nauth = "none"\ntls = false\n'
        '[networks.testnet.rest]\nhost = "127.0.0.1"\nport = 1\ntls = false\n',
        encoding="utf-8",
    )
    now = datetime.now(UTC)
    values = {
        "independent_seed": chain.seed.hex(),
        "seed_reference": "seed",
        "epoch_adjustment_seconds": chain.epoch,
        "catapult_version": "1.0.3.11",
        "mongodb_version": "7.0.45",
        "rest_version": "2.5.2",
        "catapult_image_digest": "sha256:" + "1" * 64,
        "mongodb_image_digest": "sha256:" + "2" * 64,
        "rest_image_digest": "sha256:" + "3" * 64,
        "mongo_auth": "none",
        "deployment": "same_host",
        "sync_monitoring_confirmed": True,
        "resource_baseline_confirmed": True,
        "read_approved": True,
        "approval_reference": "ticket",
        "max_heights_per_run": 20,
    }
    lines = [f"{key} = {json.dumps(value)}" for key, value in values.items()]
    lines.append(f"approved_at = {(now - timedelta(days=1)).isoformat()}")
    lines.append(f"expires_at = {(now + timedelta(days=1)).isoformat()}")
    proof = tmp_path / "evidence.toml"
    proof.write_text(
        "evidence_version = 1\n[networks.testnet]\n" + "\n".join(lines), encoding="utf-8"
    )
    proof.chmod(0o600)
    root = tmp_path / "data"
    options = ["--config", config, "--evidence", proof, "--network", "testnet"]
    return SimpleNamespace(
        chain=chain, config=config, proof=proof, root=root, args=[*options, "--data-root", root]
    )


COMMANDS = (
    ("collect", "run"),
    ("collect", "init", "--start-height", "2", "--reference", "ticket"),
    ("chain", "inspect"),
    ("chain", "register", "--chain-id", "ab" * 32, "--reference", "ticket"),
)


@pytest.mark.parametrize("command", COMMANDS)
def test_candidate_profiles_block_every_live_command(
    command: tuple,
    live: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("no connection, probe, or data root may be opened")

    for name in ("open_rest", "open_mongo", "check_start", "DataRoot"):
        monkeypatch.setattr(f"symbol_network_report.cli.{name}", fail)
    code, rows = run(capsys, *command, *live.args)
    assert (code, rows[0]["code"]) == (4, "profile_not_approved")
    assert not live.root.exists()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda live: live.proof.chmod(0o644), "unsafe_evidence_file"),
        (lambda live: live.proof.unlink(), "cannot_read_evidence"),
        (lambda live: live.config.unlink(), "invalid_configuration"),
        (
            lambda live: live.config.write_text(
                live.config.read_text().replace("enabled = true", "enabled = false")
            ),
            "network_disabled",
        ),
        (
            lambda live: live.proof.write_text(
                live.proof.read_text().replace("read_approved = true", "read_approved = false")
            ),
            "operator_confirmation_missing",
        ),
    ],
)
def test_offline_conditions_precede_everything(
    change, code: str, live: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    change(live)
    status, rows = run(capsys, "collect", "run", *live.args)
    assert (status, rows[0]["code"]) == (4, code)
    assert not live.root.exists()


@pytest.fixture
def simulated(live: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace only the profile approval, host probes, and transports."""
    chain = live.chain
    target = "symbol_network_report.cli."
    monkeypatch.setattr(target + "require_runtime_profile", lambda *_args: None)
    monkeypatch.setattr(target + "check_start", lambda _probes: None)
    monkeypatch.setattr(target + "check_capacity", lambda _probes: None)
    monkeypatch.setattr(target + "open_rest", lambda *_a, **_k: nullcontext(chain.rest()))
    monkeypatch.setattr(target + "open_mongo", lambda *_a, **_k: nullcontext(chain.mongo()))
    return live


def test_administrative_sequence(
    simulated: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    live, root = simulated, ["--data-root", simulated.root]
    assert run(capsys, "collect", "run", *live.args)[1][0]["code"] == "no_active_generation"
    code, rows = run(capsys, "chain", "inspect", *live.args)
    assert (code, set(rows[0])) == (0, {"independent_seed_matched", "versions"})
    chain_id = run(capsys, "chain", "inspect", "--show-chain-id", *live.args)[1][0]["chain_id"]
    wrong = run(
        capsys, "chain", "register", "--chain-id", "ab" * 32, "--reference", "t", *live.args
    )
    assert (wrong[0], wrong[1][0]["code"]) == (4, "approval_chain_mismatch")
    approval = ["--chain-id", chain_id, "--reference", "ticket"]
    assert run(capsys, "chain", "register", *approval, *live.args)[0] == 0
    assert run(capsys, "collect", "run", *live.args)[1][0]["code"] == "no_active_generation"
    assert run(capsys, "chain", "activate", *approval, *root)[0] == 0
    assert run(capsys, "collect", "run", *live.args)[0] == 5
    start = ["collect", "init", "--start-height", "2", "--reference", "ticket"]
    assert run(capsys, *start, *live.args)[0] == 0
    code, rows = run(capsys, "collect", "run", *live.args)
    assert (code, rows[0]["blocks"], rows[0]["caught_up"]) == (0, 20, False)
    for _ in range(2):
        code, rows = run(capsys, "collect", "run", *live.args)
    assert (code, rows[0]["blocks"], rows[0]["caught_up"]) == (0, 9, True)
    listed = run(capsys, "chain", "list", *root)[1]
    assert listed[0]["active"] is True
    assert "chain_id" not in listed[0]
    assert run(capsys, "chain", "list", "--show-chain-id", *root)[1][0]["chain_id"] == chain_id


def test_output_contains_no_chain_values(
    simulated: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    live, chain = simulated, simulated.chain
    chain.mongo_version = "7.0.46"
    code = main([str(item) for item in ("chain", "inspect", *live.args)])
    captured = capsys.readouterr()
    assert code == 4
    text = captured.out + captured.err
    for secret in (chain.seed.hex(), chain.blocks[0]["meta"]["hash"].hex(), "127.0.0.1"):
        assert secret not in text

    def fail(_name: str) -> None:
        raise ZeroDivisionError("secret-value")

    chain.mongo_version, chain.before_find = "7.0.45", fail
    assert main([str(item) for item in ("chain", "inspect", *live.args)]) == 5
    captured = capsys.readouterr()
    assert "secret-value" not in captured.out + captured.err


def test_job_commands(live: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    with DataRoot(live.root) as root:
        root.jobs().start("a", 152, now=datetime.now(UTC))
        root.jobs().finish("a", "blocked", "seed_mismatch", now=datetime.now(UTC))
    options = ["--data-root", live.root]
    assert run(capsys, "jobs", "list", *options)[1][0]["code"] == "seed_mismatch"
    unblock = ["jobs", "unblock", "--job-id", "a", "--reference", "ticket", *options]
    assert run(capsys, *unblock)[0] == 0
    assert run(capsys, *unblock)[1][0]["code"] == "job_not_found"
    with DataRoot(live.root):
        assert run(capsys, "jobs", "list", *options)[0] == 3


@pytest.mark.parametrize("value", ["0", "86401", "x"])
def test_invalid_budget(value: str, live: SimpleNamespace) -> None:
    with pytest.raises(SystemExit) as exc:
        main([str(i) for i in ("collect", "run", "--budget-seconds", value, *live.args)])
    assert exc.value.code == 2


def test_invalid_chain_id_argument(live: SimpleNamespace) -> None:
    with pytest.raises(SystemExit):
        main(["chain", "activate", "--chain-id", "zz", "--reference", "t", "--data-root", "unused"])
