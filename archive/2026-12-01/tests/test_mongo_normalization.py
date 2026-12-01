"""Synthetic BSON fixtures, no node connection."""

import pytest
from bson import Binary, Int64, ObjectId

from symbol_network_report.models import IMPORTANCE_BLOCK, NORMAL_BLOCK, TESTNET
from symbol_network_report.mongo_normalization import (
    NormalizationError,
    normalize_block,
    normalize_finalization,
    normalize_transactions,
)

HASH = b"h" * 32
KEY = b"k" * 32


def block() -> dict:
    return {
        "block": {
            "height": Int64(2),
            "timestamp": Int64(30_000),
            "difficulty": Int64(100),
            "previousBlockHash": b"p" * 32,
            "network": TESTNET,
            "type": NORMAL_BLOCK,
            "version": 1,
            "signerPublicKey": KEY,
            "beneficiaryAddress": b"a" * 24,
            "feeMultiplier": 0,
            "size": 376,
        },
        "meta": {
            "hash": HASH,
            "transactionsCount": 0,
            "totalTransactionsCount": 0,
            "totalFee": Int64(0),
        },
    }


def test_block_zero_and_unsigned_boundaries() -> None:
    raw = block()
    raw["block"]["difficulty"] = Int64(-1)
    raw["block"]["feeMultiplier"] = -1
    raw["meta"]["totalFee"] = Int64(-(1 << 63))
    row = normalize_block(raw, expected_network=TESTNET)
    assert row.difficulty == (1 << 64) - 1
    assert row.fee_multiplier == (1 << 32) - 1
    assert row.total_fee == 1 << 63
    assert row.transaction_count == 0
    assert row.importance is None


@pytest.mark.parametrize("height", [2, True, Int64(-1), Int64(0)])
def test_invalid_height(height: object) -> None:
    raw = block()
    raw["block"]["height"] = height
    with pytest.raises(NormalizationError):
        normalize_block(raw, expected_network=TESTNET)


@pytest.mark.parametrize("value", [b"x", Binary(HASH, subtype=4), "secret-value"])
def test_invalid_binary(value: object) -> None:
    raw = block()
    raw["meta"]["hash"] = value
    with pytest.raises(NormalizationError) as exc:
        normalize_block(raw, expected_network=TESTNET)
    assert "secret-value" not in str(exc.value)


def test_network_and_importance_structure() -> None:
    raw = block()
    with pytest.raises(NormalizationError):
        normalize_block(raw, expected_network=104)
    raw["block"]["type"] = IMPORTANCE_BLOCK
    with pytest.raises(NormalizationError):
        normalize_block(raw, expected_network=TESTNET)
    raw["block"].update(
        harvestingEligibleAccountsCount=Int64(3),
        votingEligibleAccountsCount=1,
        totalVotingBalance=Int64(10),
        previousImportanceBlockHash=HASH,
    )
    result = normalize_block(raw, expected_network=TESTNET)
    assert result.importance is not None
    assert result.importance.total_voting_balance == 10
    raw["block"]["type"] = NORMAL_BLOCK
    with pytest.raises(NormalizationError):
        normalize_block(raw, expected_network=TESTNET)


def transactions() -> tuple[dict, dict]:
    oid = ObjectId()
    parent = {
        "_id": oid,
        "meta": {"height": Int64(2), "index": 0, "hash": HASH},
        "transaction": {
            "type": 0x4141,
            "version": 2,
            "network": TESTNET,
            "signerPublicKey": KEY,
            "size": 480,
            "maxFee": Int64(-1),
            "cosignatures": [{"signerPublicKey": KEY}],
        },
    }
    child = {
        "_id": ObjectId(),
        "meta": {"height": Int64(2), "index": 0, "aggregateId": oid, "aggregateHash": HASH},
        "transaction": {
            "type": 0x4154,
            "version": 1,
            "network": TESTNET,
            "signerPublicKey": KEY,
        },
    }
    return parent, child


def test_parent_child_order_independent() -> None:
    parent, child = transactions()
    top, embedded = normalize_transactions([child, parent], expected_network=TESTNET)
    assert top[0].max_fee == (1 << 64) - 1
    assert top[0].cosigners == (KEY,)
    assert embedded[0].aggregate_hash == top[0].transaction_hash
    assert not hasattr(embedded[0], "max_fee")


def test_orphan_duplicate_and_mismatched_hash_rejected() -> None:
    parent, child = transactions()
    for rows in ([child], [parent, parent]):
        with pytest.raises(NormalizationError):
            normalize_transactions(rows, expected_network=TESTNET)
    child["meta"]["aggregateHash"] = b"x" * 32
    with pytest.raises(NormalizationError):
        normalize_transactions([parent, child], expected_network=TESTNET)


def test_embedded_top_level_fields_rejected() -> None:
    parent, child = transactions()
    child["transaction"]["maxFee"] = Int64(0)
    with pytest.raises(NormalizationError):
        normalize_transactions([parent, child], expected_network=TESTNET)


def test_finalization_unsigned_round() -> None:
    record = normalize_finalization(
        {
            "block": {
                "height": Int64(2),
                "finalizationEpoch": -1,
                "finalizationPoint": 0,
                "hash": HASH,
            }
        }
    )
    assert record.epoch == (1 << 32) - 1
    assert record.point == 0
