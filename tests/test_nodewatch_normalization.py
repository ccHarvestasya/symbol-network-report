"""Offline NodeWatch quality tests."""

from datetime import UTC, datetime

import pytest

from symbol_network_report.models import TESTNET
from symbol_network_report.nodewatch_normalization import (
    NodeWatchNormalizationError,
    normalize_node_snapshot,
)

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def row() -> dict:
    return {
        "mainPublicKey": "ab" * 32,
        "nodePublicKey": "cd" * 32,
        "endpoint": "https://example.invalid:3001",
        "version": "1.0.3.11",
        "roles": 7,
        "height": 100,
        "finalizedHeight": 90,
        "restVersion": "2.5.2",
        "isSslEnabled": True,
        "isHealthy": False,
        "name": "fixture",
        "balance": 0,
    }


def snapshot(raw: object):
    return normalize_node_snapshot(raw, expected_network=TESTNET, scope="peer", retrieved_at=NOW)


def test_unknown_freshness_never_complete() -> None:
    result = snapshot([row()])
    assert result.quality == "partial"
    assert "source_observation_time_unknown" in result.reasons
    assert result.rows[0].healthy is False
    assert result.rows[0].issues == ()


def test_empty_list_not_complete_or_zero_network() -> None:
    result = snapshot([])
    assert result.rows == ()
    assert "empty_observed_list" in result.reasons
    assert result.quality == "partial"


def test_invalid_height_isolated_from_roles_and_version() -> None:
    raw = row()
    raw.update(height=100, finalizedHeight=101, roles=15, endpoint="", nodePublicKey=None)
    record = snapshot([raw]).rows[0]
    assert record.finalized_height is None
    assert record.height == 100
    assert record.roles == 15
    assert record.version == "1.0.3.11"
    assert "roles:unknown_bits" in record.issues
    assert "endpoint:missing" in record.issues
    assert "nodePublicKey:null" in record.issues
    assert "finalizedHeight:above_height" in record.issues


def test_shared_keys_not_merged() -> None:
    first, second = row(), row()
    second["endpoint"] = "https://other.invalid:3001"
    result = snapshot([first, second, first])
    assert len(result.rows) == 3
    assert result.rows[0].main_public_key == result.rows[1].main_public_key


def test_malformed_row_preserved() -> None:
    result = snapshot([None, row()])
    assert len(result.rows) == 2
    assert result.rows[0].issues == ("row:invalid",)
    assert result.rows[1].roles == 7


def test_invalid_envelope_and_naive_timestamp() -> None:
    with pytest.raises(NodeWatchNormalizationError):
        snapshot({})
    with pytest.raises(NodeWatchNormalizationError):
        normalize_node_snapshot(
            [], expected_network=TESTNET, scope="peer", retrieved_at=datetime(2026, 11, 28)
        )


def test_endpoint_with_credentials_not_retained() -> None:
    raw = row()
    raw["endpoint"] = "https://user:secret@example.invalid"
    record = snapshot([raw]).rows[0]
    assert record.endpoint is None
    assert "secret" not in repr(record)
