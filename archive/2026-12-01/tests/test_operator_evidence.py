"""Operator evidence is explicit, private, and bounded in time and scope."""

import os
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.config import MongoConfig, NetworkConfig, RestConfig
from symbol_network_report.operator_evidence import (
    EvidenceError,
    OperatorEvidence,
    check_evidence,
    load_evidence,
    parse_evidence,
)

NOW = datetime(2026, 11, 29, tzinfo=UTC)
CONFIG = NetworkConfig(
    "testnet",
    True,
    MongoConfig("127.0.0.1", 27017, "none", False),
    RestConfig("127.0.0.1", 3000, False),
)


def table(**changes: object) -> dict:
    return {
        "independent_seed": "ab" * 32,
        "seed_reference": "seed-source",
        "epoch_adjustment_seconds": 1_667_250_467,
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
        "approval_reference": "ticket-1",
        "approved_at": NOW - timedelta(days=1),
        "expires_at": NOW + timedelta(days=1),
        "max_heights_per_run": 100,
        **changes,
    }


def parse(**changes: object) -> OperatorEvidence:
    data = {"evidence_version": 1, "networks": {"testnet": table(**changes)}}
    return parse_evidence(data)["testnet"]


def test_valid_evidence() -> None:
    evidence = check_evidence(parse(), CONFIG, now=NOW)
    assert evidence.mongo_versions == ("catapult:1.0.3.11", "mongodb:7.0.45")
    assert evidence.rest_versions == ("rest:2.5.2",)
    assert "ab" * 32 not in repr(evidence)


@pytest.mark.parametrize(
    "name", ["sync_monitoring_confirmed", "resource_baseline_confirmed", "read_approved"]
)
@pytest.mark.parametrize("value", [False, 1, "true"])
def test_every_confirmation_is_required(name: str, value: object) -> None:
    with pytest.raises(EvidenceError, match="confirmation_missing"):
        parse(**{name: value})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("independent_seed", "ab" * 31),
        ("independent_seed", 1),
        ("catapult_version", "latest"),
        ("rest_image_digest", "sha256:short"),
        ("mongo_auth", "admin"),
        ("deployment", "unknown"),
        ("epoch_adjustment_seconds", True),
        ("approval_reference", "has space"),
        ("approved_at", "2026-11-28"),
        ("approved_at", datetime(2026, 11, 28)),
        ("expires_at", NOW + timedelta(days=365)),
        ("expires_at", NOW - timedelta(days=2)),
        ("max_heights_per_run", 0),
        ("max_heights_per_run", 100_001),
        ("unknown", 1),
    ],
)
def test_invalid_evidence(name: str, value: object) -> None:
    with pytest.raises(ChainCheckError):
        parse(**{name: value})


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"expires_at": NOW}, "not_valid_now"),
        ({"approved_at": NOW + timedelta(hours=1)}, "not_valid_now"),
        ({"mongo_auth": "read_only"}, "auth_mismatch"),
        ({"deployment": "remote"}, "deployment_mismatch"),
    ],
)
def test_evidence_must_match_configuration(changes: dict, code: str) -> None:
    with pytest.raises(EvidenceError, match=code):
        check_evidence(parse(**changes), CONFIG, now=NOW)


def test_missing_or_other_network() -> None:
    with pytest.raises(EvidenceError, match="missing"):
        check_evidence(None, CONFIG, now=NOW)
    other = parse_evidence({"evidence_version": 1, "networks": {"mainnet": table()}})["mainnet"]
    with pytest.raises(EvidenceError, match="network_mismatch"):
        check_evidence(other, CONFIG, now=NOW)


@pytest.mark.parametrize(
    "data",
    [
        {},
        [],
        {"evidence_version": 2, "networks": {"testnet": {}}},
        {"evidence_version": 1, "networks": {}},
        {"evidence_version": 1, "networks": {"devnet": {}}},
    ],
)
def test_invalid_root(data: object) -> None:
    with pytest.raises(EvidenceError):
        parse_evidence(data)


def test_example_never_authorizes() -> None:
    path = Path(__file__).parents[1] / "examples" / "operator-evidence.toml"
    with pytest.raises(EvidenceError, match="confirmation_missing"):
        parse_evidence(tomllib.loads(path.read_text(encoding="utf-8")))


def test_file_must_be_private_regular(tmp_path: Path) -> None:
    path = tmp_path / "evidence.toml"
    path.write_text("not toml secret-value", encoding="utf-8")
    path.chmod(0o640)
    with pytest.raises(EvidenceError, match="unsafe"):
        load_evidence(path)
    path.chmod(0o600)
    with pytest.raises(EvidenceError, match="invalid") as exc:
        load_evidence(path)
    assert "secret-value" not in str(exc.value)
    link = tmp_path / "link.toml"
    link.symlink_to(path)
    with pytest.raises(EvidenceError, match="cannot_read"):
        load_evidence(link)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(EvidenceError, match="unsafe"):
        load_evidence(fifo)
    path.write_bytes(b"#" * 70_000)
    with pytest.raises(EvidenceError, match="invalid"):
        load_evidence(path)
