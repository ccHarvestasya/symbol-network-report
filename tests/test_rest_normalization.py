"""Offline REST contract tests."""

import pytest

from symbol_network_report.models import TESTNET, NodeHealth
from symbol_network_report.rest_normalization import (
    RestNormalizationError,
    catapult_version,
    normalize_block_identity,
    normalize_chain_info,
    normalize_fee_multipliers,
    normalize_health,
    normalize_network_properties,
    normalize_node_info,
    normalize_server_version,
)

HASH = "ab" * 32


def chain() -> dict:
    return {
        "height": "20",
        "latestFinalizedBlock": {
            "height": "19",
            "finalizationEpoch": 2,
            "finalizationPoint": 0,
            "hash": HASH,
        },
    }


def properties() -> dict:
    return {
        "network": {
            "identifier": "testnet",
            "generationHashSeed": HASH,
            "epochAdjustment": "1667250467s",
        },
        "chain": {
            "blockGenerationTargetTime": "30s",
            "blockTimeSmoothingFactor": "3000",
            "maxDifficultyBlocks": "60",
            "maxTransactionsPerBlock": "6'000",
            "currencyMosaicId": "0x72C0'212E'67A0'8BCE",
            "importanceGrouping": "180",
            "votingSetGrouping": "720",
            "minHarvesterBalance": "10'000'000'000",
            "minVoterBalance": "3'000'000'000'000",
            "defaultDynamicFeeMultiplier": "100",
        },
        "forkHeights": {
            "totalVotingBalanceCalculationFix": "0",
            "treasuryReissuance": "0",
            "strictAggregateTransactionHash": "0",
            "uniqueAggregateTransactionHash": "2'742'000",
            "strictVrfPublicKeyCheck": "3'888'648",
            "vrfGammaSubgroupCheck": "3'904'683",
            "skipSecretLockUniquenessChecks": "",
            "skipSecretLockExpirations": "3'197'860, 3'197'866",
            "forceSecretLockExpirations": "",
        },
    }


def test_chain_info() -> None:
    result = normalize_chain_info(chain())
    assert result.height == 20
    assert result.finalized.height == 19
    assert result.finalized.block_hash == bytes.fromhex(HASH)


@pytest.mark.parametrize("value", [True, -1, "21", "1.5", str(1 << 63)])
def test_invalid_finalized_height(value: object) -> None:
    raw = chain()
    raw["latestFinalizedBlock"]["height"] = value
    with pytest.raises(RestNormalizationError):
        normalize_chain_info(raw)


def test_node_and_block_identity() -> None:
    raw = {"networkIdentifier": TESTNET, "version": 16777995, "networkGenerationHashSeed": HASH}
    assert normalize_node_info(raw, expected_network=TESTNET).version == 16777995
    with pytest.raises(RestNormalizationError):
        normalize_node_info(raw, expected_network=104)
    block = {"block": {"height": "1", "network": TESTNET}, "meta": {"hash": HASH}}
    assert normalize_block_identity(block, expected_network=TESTNET, expected_height=1).height == 1
    with pytest.raises(RestNormalizationError):
        normalize_block_identity(block, expected_network=TESTNET, expected_height=2)


def test_network_properties() -> None:
    result = normalize_network_properties(properties(), expected_network=TESTNET)
    assert result.max_transactions_per_block == 6000
    assert result.currency_mosaic_id == 0x72C0212E67A08BCE
    assert result.min_harvester_balance == 10_000_000_000
    forks = dict(result.fork_heights)
    assert forks["treasuryReissuance"] == 0
    assert forks["skipSecretLockUniquenessChecks"] == ()
    assert forks["skipSecretLockExpirations"] == (3197860, 3197866)
    assert dict(result.raw_fields)["chain.maxTransactionsPerBlock"] == "6'000"


@pytest.mark.parametrize("value", ["6'00", "6,000", "", "secret-value", 6000])
def test_invalid_property(value: object) -> None:
    raw = properties()
    raw["chain"]["maxTransactionsPerBlock"] = value
    with pytest.raises(RestNormalizationError) as exc:
        normalize_network_properties(raw, expected_network=TESTNET)
    assert "secret-value" not in str(exc.value)


def test_fee_minimum_and_lowest_differ() -> None:
    result = normalize_fee_multipliers(
        {
            "averageFeeMultiplier": 99,
            "medianFeeMultiplier": 100,
            "highestFeeMultiplier": 103,
            "lowestFeeMultiplier": 0,
            "minFeeMultiplier": 100,
        }
    )
    assert result.lowest == 0
    assert result.minimum == 100


def test_server_version_and_health() -> None:
    assert normalize_server_version({"serverInfo": {"restVersion": "2.5.2"}}) == "2.5.2"
    for bad in ({}, {"serverInfo": {"restVersion": 2}}, {"serverInfo": {"restVersion": "2.5.2-x"}}):
        with pytest.raises(RestNormalizationError):
            normalize_server_version(bad)
    assert normalize_health({"status": {"apiNode": "up", "db": "down"}}) == NodeHealth(True, False)
    for bad in ({}, {"status": {"apiNode": "up"}}, {"status": {"apiNode": True, "db": "up"}}):
        with pytest.raises(RestNormalizationError):
            normalize_health(bad)


def test_catapult_version_encoding() -> None:
    assert catapult_version(16_777_995) == "1.0.3.11"
    for bad in (True, -1, 1 << 32, "1.0.3.11"):
        with pytest.raises(RestNormalizationError):
            catapult_version(bad)
