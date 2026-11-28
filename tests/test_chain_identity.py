"""Pure synthetic checks for chain identity and pinned finalization evidence."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from symbol_network_report.chain_identity import (
    AnchorEvidence,
    ChainCheckError,
    ChainIdentity,
    FinalizationEvidence,
    FinalizedAnchor,
    IdentityEvidence,
    chain_id,
    fingerprint,
    observe_finalization,
    observe_identity,
    verify_previous_anchor,
    verify_registered_identity,
)
from symbol_network_report.models import (
    MAINNET,
    TESTNET,
    BlockIdentity,
    ChainInfo,
    FinalizationRecord,
    NetworkProperties,
    RestNodeIdentity,
)

SEED = b"s" * 32
NEMESIS = b"n" * 32
FINAL = b"f" * 32
NOW = datetime(2026, 11, 29, tzinfo=UTC)
IDENTITY = ChainIdentity(TESTNET, SEED, NEMESIS)


def identity_evidence() -> IdentityEvidence:
    props = NetworkProperties(
        network_identifier=TESTNET,
        generation_hash_seed=SEED,
        epoch_adjustment_seconds=1667250467,
        block_generation_target_seconds=30,
        block_time_smoothing_factor=3000,
        max_difficulty_blocks=60,
        max_transactions_per_block=6000,
        currency_mosaic_id=1,
        importance_grouping=180,
        voting_set_grouping=720,
        min_harvester_balance=1,
        min_voter_balance=1,
        default_dynamic_fee_multiplier=100,
        fork_heights=(),
        raw_fields=(),
    )
    nemesis = BlockIdentity(1, TESTNET, NEMESIS)
    return IdentityEvidence(RestNodeIdentity(TESTNET, SEED, 1), props, nemesis, nemesis)


def final_evidence() -> FinalizationEvidence:
    round_record = FinalizationRecord(42, 3, 2, FINAL)
    block = BlockIdentity(42, TESTNET, FINAL)
    return FinalizationEvidence(ChainInfo(50, round_record), block, block, round_record, NOW)


def test_fixed_encoding_vectors() -> None:
    actual = chain_id(TESTNET, SEED, NEMESIS)
    assert actual.hex() == "dc4f4e44a1bdba7d1a6495642785b3abeea91207eaa41598932e53cc5991c67f"
    assert fingerprint(actual, 42, FINAL).hex() == (
        "7f52f0139d728e883eabb94eee04f28ab7c7d86df5df3e9509e9c53e241bbce1"
    )
    assert chain_id(MAINNET, SEED, NEMESIS) != actual
    assert chain_id(TESTNET, SEED, FINAL) != actual


@pytest.mark.parametrize("network", [True, 0, 256, "testnet"])
def test_invalid_network(network: object) -> None:
    with pytest.raises(ChainCheckError, match="invalid_network"):
        chain_id(network, SEED, NEMESIS)


@pytest.mark.parametrize("seed", [b"", b"x" * 31, b"x" * 33, "ab" * 32, bytearray(SEED)])
def test_invalid_hash(seed: object) -> None:
    with pytest.raises(ChainCheckError, match="invalid_hash"):
        chain_id(TESTNET, seed, NEMESIS)


@pytest.mark.parametrize("height", [True, 0, -1, 1 << 63])
def test_anchor_height_boundary(height: object) -> None:
    with pytest.raises(ChainCheckError, match="invalid_height"):
        FinalizedAnchor(IDENTITY.chain_id, height, FINAL)


def test_identity_observation_independent_seed() -> None:
    evidence = identity_evidence()
    observed = observe_identity(TESTNET, evidence)
    assert observed.identity == IDENTITY
    assert not observed.independent_seed_matched
    independent = observe_identity(TESTNET, replace(evidence, independent_seed=SEED))
    assert independent.independent_seed_matched


def test_seed_mismatch() -> None:
    evidence = identity_evidence()
    bad = replace(evidence.properties, generation_hash_seed=FINAL)
    with pytest.raises(ChainCheckError, match="seed_mismatch"):
        observe_identity(TESTNET, replace(evidence, properties=bad))


def test_independent_seed_mismatch() -> None:
    with pytest.raises(ChainCheckError, match="independent_seed_mismatch"):
        observe_identity(TESTNET, replace(identity_evidence(), independent_seed=FINAL))


@pytest.mark.parametrize(
    ("row", "code"),
    [
        (None, "nemesis_evidence_missing"),
        (BlockIdentity(2, TESTNET, NEMESIS), "block_height_mismatch"),
        (BlockIdentity(1, MAINNET, NEMESIS), "network_mismatch"),
        (BlockIdentity(1, TESTNET, FINAL), "nemesis_hash_mismatch"),
    ],
)
def test_nemesis_mismatch(row: object, code: str) -> None:
    with pytest.raises(ChainCheckError, match=code) as exc:
        observe_identity(TESTNET, replace(identity_evidence(), mongo_nemesis=row))
    assert exc.value.disposition == "blocked"


def test_finalization_matches_all_sources() -> None:
    result = observe_finalization(IDENTITY, final_evidence())
    assert result.anchor == FinalizedAnchor(IDENTITY.chain_id, 42, FINAL)
    assert (result.tip_height, result.epoch, result.point) == (50, 3, 2)
    assert result.observed_at == NOW


@pytest.mark.parametrize("field", ["chain_info", "rest_block", "mongo_block", "mongo_round"])
def test_finalization_missing_deferred(field: str) -> None:
    with pytest.raises(ChainCheckError, match="finalization_evidence_missing") as exc:
        observe_finalization(IDENTITY, replace(final_evidence(), **{field: None}))
    assert exc.value.disposition == "deferred"


def test_conflict_takes_priority_over_missing() -> None:
    bad = replace(
        final_evidence(), mongo_block=None, rest_block=BlockIdentity(42, TESTNET, NEMESIS)
    )
    with pytest.raises(ChainCheckError, match="finalized_hash_mismatch") as exc:
        observe_finalization(IDENTITY, bad)
    assert exc.value.disposition == "blocked"


def test_finalized_above_tip() -> None:
    evidence = final_evidence()
    bad = replace(evidence, chain_info=replace(evidence.chain_info, height=41))
    with pytest.raises(ChainCheckError, match="finalized_height_above_tip"):
        observe_finalization(IDENTITY, bad)


def test_finalization_round_mismatch() -> None:
    evidence = final_evidence()
    bad = replace(evidence, mongo_round=replace(evidence.mongo_round, point=4))
    with pytest.raises(ChainCheckError, match="finalization_record_mismatch"):
        observe_finalization(IDENTITY, bad)


def test_naive_observation_time_rejected() -> None:
    with pytest.raises(ChainCheckError, match="invalid_observation_time"):
        observe_finalization(
            IDENTITY, replace(final_evidence(), observed_at=NOW.replace(tzinfo=None))
        )


def test_registered_chain_changed() -> None:
    verify_registered_identity(IDENTITY, IDENTITY)
    with pytest.raises(ChainCheckError, match="registered_chain_mismatch"):
        verify_registered_identity(IDENTITY, replace(IDENTITY, nemesis_hash=FINAL))


def test_previous_anchor_verified() -> None:
    current = observe_finalization(IDENTITY, final_evidence())
    saved = FinalizedAnchor(IDENTITY.chain_id, 40, b"a" * 32)
    block = BlockIdentity(40, TESTNET, saved.block_hash)
    verify_previous_anchor(current, saved, evidence=AnchorEvidence(block, block))


def test_previous_anchor_conflict() -> None:
    current = observe_finalization(IDENTITY, final_evidence())
    saved = FinalizedAnchor(IDENTITY.chain_id, 42, NEMESIS)
    with pytest.raises(ChainCheckError, match="saved_anchor_hash_mismatch") as exc:
        verify_previous_anchor(current, saved, evidence=AnchorEvidence(None, None))
    assert exc.value.disposition == "blocked"


def test_previous_anchor_missing_or_regressed() -> None:
    current = observe_finalization(IDENTITY, final_evidence())
    for height, code in ((40, "saved_anchor_evidence_missing"), (43, "finalization_regressed")):
        saved = FinalizedAnchor(IDENTITY.chain_id, height, NEMESIS)
        with pytest.raises(ChainCheckError, match=code) as exc:
            verify_previous_anchor(current, saved, evidence=AnchorEvidence(None, None))
        assert exc.value.disposition == "deferred"


def test_genesis_finalization_must_match_identity() -> None:
    record = FinalizationRecord(1, 1, 1, FINAL)
    block = BlockIdentity(1, TESTNET, FINAL)
    evidence = FinalizationEvidence(ChainInfo(1, record), block, block, record, NOW)
    with pytest.raises(ChainCheckError, match="nemesis_hash_mismatch"):
        observe_finalization(IDENTITY, evidence)
