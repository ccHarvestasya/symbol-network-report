"""Normalize NodeWatch observations without treating them as chain evidence."""

import math
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from symbol_network_report.models import MAINNET, TESTNET, NodeRecord, NodeSnapshot


class NodeWatchNormalizationError(ValueError):
    """Invalid observation envelope."""


def _key(value: object) -> bytes | None:
    if type(value) is str and re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return bytes.fromhex(value)
    return None


def _text(value: object) -> str | None:
    if type(value) is str and value.strip() and len(value) <= 2048:
        if not any(ord(char) < 32 or ord(char) == 127 for char in value):
            return value
    return None


def _endpoint(value: object) -> str | None:
    endpoint = _text(value)
    if endpoint is None or any(char.isspace() for char in endpoint):
        return None
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or (port is not None and port == 0)
        ):
            return None
    except ValueError:
        return None
    return endpoint


def _positive(value: object) -> int | None:
    if type(value) is int and 1 <= value < 1 << 63:
        return value
    return None


def _roles(value: object) -> int | None:
    if type(value) is int and 0 <= value < 1 << 32:
        return value
    return None


def _boolean(value: object) -> bool | None:
    return value if type(value) is bool else None


def _balance_valid(value: object) -> bool:
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def _row(value: object) -> NodeRecord:
    if type(value) is not dict:
        return NodeRecord(
            None, None, None, None, None, None, None, None, None, None, ("row:invalid",)
        )
    issues: list[str] = []

    def read(name: str, parser, *, optional: bool = False):
        if name not in value:
            issues.append(f"{name}:missing")
            return None
        raw = value[name]
        if raw is None:
            issues.append(f"{name}:null" if optional else f"{name}:invalid")
            return None
        result = parser(raw)
        if result is None:
            reason = "missing" if name == "endpoint" and raw == "" else "invalid"
            issues.append(f"{name}:{reason}")
        return result

    main = read("mainPublicKey", _key)
    node = read("nodePublicKey", _key, optional=True)
    endpoint = read("endpoint", _endpoint)
    version = read("version", _text)
    roles = read("roles", _roles, optional=True)
    height = read("height", _positive)
    finalized = read("finalizedHeight", _positive)
    rest = read("restVersion", _text, optional=True)
    ssl = read("isSslEnabled", _boolean, optional=True)
    healthy = read("isHealthy", _boolean, optional=True)
    if height is not None and finalized is not None and finalized > height:
        issues.append("finalizedHeight:above_height")
        finalized = None
    if roles is not None and roles & ~7:
        issues.append("roles:unknown_bits")
    if "name" not in value:
        issues.append("name:missing")
    elif type(value["name"]) is not str:
        issues.append("name:invalid")
    if "balance" not in value:
        issues.append("balance:missing")
    elif not _balance_valid(value["balance"]):
        issues.append("balance:invalid")
    return NodeRecord(
        main, node, endpoint, version, roles, height, finalized, rest, ssl, healthy, tuple(issues)
    )


def normalize_node_snapshot(
    raw: object, *, expected_network: int, scope: str, retrieved_at: datetime
) -> NodeSnapshot:
    if type(expected_network) is not int or expected_network not in (MAINNET, TESTNET):
        raise NodeWatchNormalizationError("unsupported network")
    if scope not in ("api", "peer"):
        raise NodeWatchNormalizationError("unsupported observation scope")
    if not isinstance(retrieved_at, datetime) or retrieved_at.utcoffset() is None:
        raise NodeWatchNormalizationError("retrieval timestamp must be timezone-aware")
    if type(raw) is not list:
        raise NodeWatchNormalizationError("expected NodeWatch array")
    rows = tuple(_row(item) for item in raw)
    reasons = [
        "source_observation_time_unknown",
        "coverage_unverified",
        "chain_identity_unverified",
    ]
    if not rows:
        reasons.append("empty_observed_list")
    if any(row.issues for row in rows):
        reasons.append("row_field_issues")
    return NodeSnapshot(
        expected_network, scope, retrieved_at.astimezone(UTC), rows, "partial", tuple(reasons)
    )
