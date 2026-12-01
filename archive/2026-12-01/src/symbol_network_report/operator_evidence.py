"""Operator-confirmed evidence, kept outside Git. Grants nothing beyond its stated scope."""

import os
import re
import stat
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from symbol_network_report.chain_identity import ChainCheckError, _utc
from symbol_network_report.chain_registry import approval_reference, epoch_seconds
from symbol_network_report.config import NetworkConfig, _host

MAX_EVIDENCE_BYTES = 64 * 1024
MAX_HEIGHTS_PER_RUN = 100_000
MAX_VALIDITY = timedelta(days=90)

_HEX32 = re.compile(r"[0-9a-fA-F]{64}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}")
_FIELDS = {
    "independent_seed",
    "seed_reference",
    "epoch_adjustment_seconds",
    "catapult_version",
    "mongodb_version",
    "rest_version",
    "catapult_image_digest",
    "mongodb_image_digest",
    "rest_image_digest",
    "mongo_auth",
    "deployment",
    "sync_monitoring_confirmed",
    "resource_baseline_confirmed",
    "read_approved",
    "approval_reference",
    "approved_at",
    "expires_at",
    "max_heights_per_run",
}


class EvidenceError(ChainCheckError):
    """Fixed reason code; no evidence values."""


@dataclass(frozen=True, slots=True, repr=False)
class OperatorEvidence:
    network: str
    independent_seed: bytes
    seed_reference: str
    epoch_adjustment_seconds: int
    catapult_version: str
    mongodb_version: str
    rest_version: str
    image_digests: tuple[str, str, str]
    mongo_auth: str
    deployment: str
    approval_reference: str
    approved_at: datetime
    expires_at: datetime
    max_heights_per_run: int

    @property
    def mongo_versions(self) -> tuple[str, ...]:
        return (f"catapult:{self.catapult_version}", f"mongodb:{self.mongodb_version}")

    @property
    def rest_versions(self) -> tuple[str, ...]:
        return (f"rest:{self.rest_version}",)


def _match(table: dict, key: str, pattern: re.Pattern[str]) -> str:
    value = table[key]
    if type(value) is not str or not pattern.fullmatch(value):
        raise EvidenceError("invalid_operator_evidence")
    return value


def _entry(network: str, table: object) -> OperatorEvidence:
    if type(table) is not dict or set(table) != _FIELDS:
        raise EvidenceError("invalid_operator_evidence")
    # Every confirmation must be explicit; absence or false never means "not needed".
    confirmations = ("sync_monitoring_confirmed", "resource_baseline_confirmed", "read_approved")
    if any(table[key] is not True for key in confirmations):
        raise EvidenceError("operator_confirmation_missing")
    heights = table["max_heights_per_run"]
    if type(heights) is not int or not 1 <= heights <= MAX_HEIGHTS_PER_RUN:
        raise EvidenceError("invalid_operator_evidence")
    if table["mongo_auth"] not in ("none", "read_only"):
        raise EvidenceError("invalid_operator_evidence")
    if table["deployment"] not in ("same_host", "remote"):
        raise EvidenceError("invalid_operator_evidence")
    approved, expires = _utc(table["approved_at"]), _utc(table["expires_at"])
    if not timedelta() < expires - approved <= MAX_VALIDITY:
        raise EvidenceError("invalid_approval_window")
    return OperatorEvidence(
        network=network,
        independent_seed=bytes.fromhex(_match(table, "independent_seed", _HEX32)),
        seed_reference=approval_reference(table["seed_reference"]),
        epoch_adjustment_seconds=epoch_seconds(table["epoch_adjustment_seconds"]),
        catapult_version=_match(table, "catapult_version", _VERSION),
        mongodb_version=_match(table, "mongodb_version", _VERSION),
        rest_version=_match(table, "rest_version", _VERSION),
        image_digests=tuple(
            _match(table, f"{name}_image_digest", _DIGEST)
            for name in ("catapult", "mongodb", "rest")
        ),
        mongo_auth=table["mongo_auth"],
        deployment=table["deployment"],
        approval_reference=approval_reference(table["approval_reference"]),
        approved_at=approved,
        expires_at=expires,
        max_heights_per_run=heights,
    )


def parse_evidence(data: object) -> dict[str, OperatorEvidence]:
    if type(data) is not dict or set(data) != {"evidence_version", "networks"}:
        raise EvidenceError("invalid_operator_evidence")
    networks = data["networks"]
    if type(data["evidence_version"]) is not int or data["evidence_version"] != 1:
        raise EvidenceError("invalid_operator_evidence")
    if type(networks) is not dict or not networks or set(networks) - {"mainnet", "testnet"}:
        raise EvidenceError("invalid_operator_evidence")
    return {name: _entry(name, table) for name, table in networks.items()}


def load_evidence(path: Path) -> dict[str, OperatorEvidence]:
    """Read one private regular file owned by the running user; symlinks are rejected."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise EvidenceError("unsafe_evidence_file")
            if info.st_mode & 0o077:
                raise EvidenceError("unsafe_evidence_file")
            raw = stream.read(MAX_EVIDENCE_BYTES + 1)
    except OSError:
        raise EvidenceError("cannot_read_evidence") from None
    if len(raw) > MAX_EVIDENCE_BYTES:
        raise EvidenceError("invalid_operator_evidence")
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except ValueError:
        raise EvidenceError("invalid_operator_evidence") from None
    return parse_evidence(data)


def check_evidence(
    evidence: OperatorEvidence | None, config: NetworkConfig, *, now: datetime
) -> OperatorEvidence:
    """Match evidence with the connection configuration before any connection is made."""
    if evidence is None:
        raise EvidenceError("operator_evidence_missing")
    if evidence.network != config.network:
        raise EvidenceError("evidence_network_mismatch")
    if not evidence.approved_at <= _utc(now) < evidence.expires_at:
        raise EvidenceError("approval_not_valid_now")
    if evidence.mongo_auth != config.mongo.auth:
        raise EvidenceError("evidence_auth_mismatch")
    same_host = _host(config.mongo.host)[1] and _host(config.rest.host)[1]
    if (evidence.deployment == "same_host") != same_host:
        raise EvidenceError("evidence_deployment_mismatch")
    return evidence
