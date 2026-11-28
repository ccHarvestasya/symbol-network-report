"""Offline CLI smoke tests."""

import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest

from sim_chain import SimChain
from symbol_network_report.cli import main
from symbol_network_report.profiles import list_profiles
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
    enabled = {row["source"]: row["runtime_enabled"] for row in rows}
    assert enabled == {"mongodb": True, "symbol-rest": True, "nodewatch": False}
    code, rows = run(capsys, "metrics", "validate")
    assert (code, rows[0]["valid"]) == (0, True)
    code, rows = run(capsys, "metrics", "list")
    assert len(rows[0]["metrics"]) == 47


@pytest.fixture
def live(tmp_path: Path) -> SimpleNamespace:
    """Valid operator files for a simulated chain."""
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


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.fixture
def unopened(live: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Any connection, host probe, or data root fails the test."""

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("no connection, probe, or data root may be opened")

    for name in ("open_rest", "open_mongo", "host_probes", "check_start", "DataRoot"):
        monkeypatch.setattr(f"symbol_network_report.cli.{name}", fail)
    return live


@pytest.mark.parametrize("source", ["mongodb", "symbol-rest"])
@pytest.mark.parametrize("command", COMMANDS)
def test_withdrawn_profile_blocks_every_live_command(
    command: tuple,
    source: str,
    unopened: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profiles = tuple(
        replace(item, runtime_enabled=item.runtime_enabled and item.source != source)
        for item in list_profiles()
    )
    monkeypatch.setattr("symbol_network_report.profiles.list_profiles", lambda: profiles)
    code, rows = run(capsys, *command, *unopened.args)
    assert (code, rows[0]["code"]) == (4, "profile_not_approved")
    assert not unopened.root.exists()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('catapult_version = "1.0.3.11"', 'catapult_version = "1.0.3.12"'),
        ('mongodb_version = "7.0.45"', 'mongodb_version = "7.0.46"'),
        ('rest_version = "2.5.2"', 'rest_version = "2.5.3"'),
    ],
)
@pytest.mark.parametrize("command", COMMANDS)
def test_unknown_version_blocks_every_live_command(
    command: tuple,
    old: str,
    new: str,
    unopened: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    edit(unopened.proof, old, new)
    code, rows = run(capsys, *command, *unopened.args)
    assert (code, rows[0]["code"]) == (4, "profile_not_approved")


@pytest.mark.parametrize("command", COMMANDS)
def test_testnet_files_never_open_mainnet(
    command: tuple, unopened: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["mainnet" if item == "testnet" else item for item in unopened.args]
    code, rows = run(capsys, *command, *args)
    assert (code, rows[0]["code"]) == (4, "network_disabled")
    edit(unopened.config, "networks.testnet", "networks.mainnet")
    code, rows = run(capsys, *command, *args)
    assert (code, rows[0]["code"]) == (4, "operator_evidence_missing")


def test_observed_version_mismatch_stops_inspect(
    simulated: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    simulated.chain.mongo_version = "7.0.46"
    code, rows = run(capsys, "chain", "inspect", *simulated.args)
    assert (code, rows[0]["code"]) == (4, "source_version_mismatch")


def test_inspect_prints_only_fixed_fields_and_writes_nothing(
    simulated: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    code, rows = run(capsys, "chain", "inspect", *simulated.args)
    assert (code, rows) == (
        0,
        [
            {
                "independent_seed_matched": True,
                "versions": ["catapult:1.0.3.11", "mongodb:7.0.45", "rest:2.5.2"],
            }
        ],
    )
    assert not simulated.root.exists()


def test_inspect_rejects_another_seed(
    simulated: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    edit(simulated.proof, simulated.chain.seed.hex(), "0" * 64)
    code, rows = run(capsys, "chain", "inspect", *simulated.args)
    assert (code, rows[0]["code"]) == (4, "independent_seed_mismatch")
    assert not simulated.root.exists()


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda live: edit(live.proof, "testnet", "mainnet"), "operator_evidence_missing"),
        (lambda live: edit(live.proof, 'seed_reference = "seed"', ""), "invalid_operator_evidence"),
        (lambda live: edit(live.proof, "sha256:", "sha512:"), "invalid_operator_evidence"),
        (
            lambda live: edit(live.proof, '"same_host"', '"remote"'),
            "evidence_deployment_mismatch",
        ),
        (
            lambda live: edit(live.proof, 'mongo_auth = "none"', 'mongo_auth = "read_only"'),
            "evidence_auth_mismatch",
        ),
        (
            lambda live: (
                edit(live.proof, "approved_at", "x_at"),
                edit(live.proof, "expires_at", "approved_at"),
                edit(live.proof, "x_at", "expires_at"),
            ),
            "invalid_approval_window",
        ),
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
    command: tuple,
    change,
    code: str,
    unopened: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    change(unopened)
    status, rows = run(capsys, *command, *unopened.args)
    assert (status, rows[0]["code"]) == (4, code)
    assert not unopened.root.exists()


def test_expired_evidence_blocks(
    unopened: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    later = datetime.now(UTC) + timedelta(days=1, seconds=1)
    monkeypatch.setattr("symbol_network_report.cli._now", lambda: later)
    code, rows = run(capsys, "chain", "inspect", *unopened.args)
    assert (code, rows[0]["code"]) == (4, "approval_not_valid_now")


def test_examples_never_open_a_connection(
    unopened: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    examples = Path(__file__).parents[1] / "examples"
    args = [examples / "config.toml" if i == unopened.config else i for i in unopened.args]
    code, rows = run(capsys, "chain", "inspect", *args)
    assert (code, rows[0]["code"]) == (4, "network_disabled")
    proof = unopened.proof
    proof.write_text((examples / "operator-evidence.toml").read_text(encoding="utf-8"))
    code, rows = run(capsys, "chain", "inspect", *unopened.args)
    assert (code, rows[0]["code"]) == (4, "operator_confirmation_missing")


@pytest.fixture
def simulated(live: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace only the host probes and transports; profiles and evidence are checked."""
    chain = live.chain
    target = "symbol_network_report.cli."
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
