"""Integrated gate through the real readers over a simulated chain."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from pymongo.errors import AutoReconnect, OperationFailure

from sim_chain import SimChain, digest
from symbol_network_report.chain_identity import ChainCheckError, FinalizedAnchor
from symbol_network_report.chain_registry import Approval, ChainRegistry, activate, register
from symbol_network_report.gate import (
    RunContext,
    acquire_datetime_period,
    inspect_identity,
    open_gate,
    recheck,
)
from symbol_network_report.models import MAINNET, TESTNET
from symbol_network_report.operator_evidence import OperatorEvidence
from symbol_network_report.periods import DateTimePeriod, PeriodError, from_unix_ms, preset_period

NOW = datetime(2026, 11, 29, tzinfo=UTC)


def evidence(chain: SimChain) -> OperatorEvidence:
    return OperatorEvidence(
        network="mainnet" if chain.network == MAINNET else "testnet",
        independent_seed=chain.seed,
        seed_reference="seed-source",
        epoch_adjustment_seconds=chain.epoch,
        catapult_version="1.0.3.11",
        mongodb_version="7.0.45",
        rest_version="2.5.2",
        image_digests=("a", "b", "c"),
        mongo_auth="none",
        deployment="same_host",
        approval_reference="ticket-1",
        approved_at=NOW - timedelta(days=1),
        expires_at=NOW + timedelta(days=1),
        max_heights_per_run=100,
    )


def registered(chain: SimChain, registry: ChainRegistry | None = None) -> ChainRegistry:
    registry = registry or ChainRegistry()
    observation, properties, _ = inspect_identity(
        chain.network, chain.rest(), chain.mongo(), evidence(chain)
    )
    chain_id = observation.identity.chain_id
    active = registry.active(chain.network)
    previous = active.identity.chain_id if active else None
    registry = register(
        registry,
        observation,
        epoch_adjustment_seconds=properties.epoch_adjustment_seconds,
        observed_at=NOW,
        approval=Approval("register", chain_id, previous, "ticket-1", NOW),
        now=NOW,
    )
    return activate(registry, Approval("activate", chain_id, previous, "ticket-2", NOW), now=NOW)


def gate(chain: SimChain, registry: ChainRegistry | None = None, **options) -> RunContext:
    options.setdefault("evidence", evidence(chain))
    return open_gate(
        chain.network,
        chain.rest(),
        chain.mongo(),
        registry=registry if registry is not None else registered(chain),
        clock=lambda: NOW,
        **options,
    )


def blocked(chain: SimChain, code: str, disposition: str = "blocked", **options) -> None:
    registry = options.pop("registry", None) or registered(chain)
    prepare = options.pop("prepare", lambda: None)
    prepare()
    with pytest.raises(ChainCheckError, match=code) as exc:
        gate(chain, registry, **options)
    assert exc.value.disposition == disposition


def test_gate_pins_one_verified_view() -> None:
    chain = SimChain()
    context = gate(chain)
    assert context.finalization.anchor.height == 50
    assert context.versions == ("catapult:1.0.3.11", "mongodb:7.0.45", "rest:2.5.2")
    assert context.generation.number == 1
    recheck(context, chain.rest(), chain.mongo())


def test_networks_have_distinct_chains() -> None:
    test, main = SimChain(TESTNET), SimChain(MAINNET, epoch=1_615_853_185)
    registry = registered(main, registered(test))
    assert gate(test, registry).chain_id != gate(main, registry).chain_id


def test_unregistered_generation_is_blocked() -> None:
    with pytest.raises(ChainCheckError, match="no_active_generation") as exc:
        gate(SimChain(), ChainRegistry())
    assert exc.value.disposition == "blocked"


def test_reset_requires_explicit_switch() -> None:
    old, new = SimChain(tag="old"), SimChain(tag="new")
    registry = registered(old)
    with pytest.raises(ChainCheckError, match="registered_chain_mismatch"):
        gate(new, registry)
    switched = registered(new, registry)
    assert gate(new, switched).generation.number == 2
    assert switched.find(gate(old, registry).chain_id) is not None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("node_version", 0x0100030C),
        ("mongo_version", "7.0.46"),
        ("rest_versions", "2.5.3"),
    ],
)
def test_unknown_version_is_blocked(name: str, value: object) -> None:
    chain = SimChain()
    blocked(chain, "source_version_mismatch", prepare=lambda: setattr(chain, name, value))


@pytest.mark.parametrize("name", ["apiNode", "db"])
def test_unhealthy_node_is_deferred(name: str) -> None:
    chain = SimChain()
    blocked(
        chain, "node_unhealthy", "deferred", prepare=lambda: chain.health.update({name: "down"})
    )


def test_independent_seed_and_epoch() -> None:
    chain = SimChain()
    blocked(
        chain,
        "independent_seed_mismatch",
        evidence=replace(evidence(chain), independent_seed=b"x" * 32),
    )
    blocked(
        chain,
        "epoch_adjustment_mismatch",
        evidence=replace(evidence(chain), epoch_adjustment_seconds=1),
    )
    changed = SimChain()
    registry = registered(changed)
    changed.epoch += 1
    blocked(changed, "epoch_adjustment_mismatch", registry=registry)


def test_mongo_on_another_chain() -> None:
    chain, other = SimChain(), SimChain(tag="other")
    with pytest.raises(ChainCheckError, match="nemesis_hash_mismatch"):
        open_gate(
            TESTNET,
            chain.rest(),
            other.mongo(),
            evidence=evidence(chain),
            registry=registered(chain),
        )


def test_missing_nemesis_is_blocked() -> None:
    chain = SimChain()
    blocked(chain, "nemesis_evidence_missing", prepare=lambda: chain.blocks.pop(0))


def test_finalization_lag_is_deferred_and_conflict_blocked() -> None:
    chain = SimChain()
    blocked(chain, "finalization_evidence_missing", "deferred", prepare=chain.final_rounds.clear)
    chain = SimChain()
    blocked(
        chain,
        "finalized_hash_mismatch|finalization_record_mismatch",
        prepare=lambda: chain.rest_hashes.update({50: digest("conflict")}),
    )


def test_saved_history() -> None:
    chain = SimChain()
    context = gate(chain)
    good = FinalizedAnchor(context.chain_id, 40, chain.blocks[39]["meta"]["hash"])
    gate(chain, saved_anchors=(good,))
    blocked(
        chain,
        "saved_anchor_hash_mismatch",
        saved_anchors=(good, replace(good, height=41)),
    )
    blocked(
        chain,
        "finalization_regressed",
        "deferred",
        saved_anchors=(replace(good, height=55, block_hash=chain.blocks[54]["meta"]["hash"]),),
    )
    other = replace(good, chain_id=b"z" * 32)
    blocked(chain, "saved_anchor_chain_mismatch", saved_anchors=(other,))


def test_source_failures_are_classified() -> None:
    chain = SimChain()
    blocked(
        chain,
        "source_unavailable",
        "deferred",
        prepare=lambda: chain.fail_gets.append(httpx.Response(503)),
    )
    chain = SimChain()
    blocked(
        chain,
        "source_unavailable",
        "deferred",
        prepare=lambda: chain.fail_finds.append(AutoReconnect("secret")),
    )
    chain = SimChain()
    blocked(
        chain,
        "source_invalid",
        prepare=lambda: chain.fail_finds.append(OperationFailure("secret", 13)),
    )
    chain = SimChain()
    blocked(
        chain, "source_invalid", prepare=lambda: chain.fail_gets.append(httpx.Response(200, json=1))
    )


def test_recheck_detects_changes() -> None:
    chain = SimChain()
    context = gate(chain)
    chain.final_height = 49
    with pytest.raises(ChainCheckError, match="finalization_regressed") as exc:
        recheck(context, chain.rest(), chain.mongo())
    assert exc.value.disposition == "deferred"
    chain.final_height = 50
    chain.blocks[49]["meta"]["hash"] = digest("reorganized")
    with pytest.raises(ChainCheckError, match="hash_mismatch") as exc:
        recheck(context, chain.rest(), chain.mongo())
    assert exc.value.disposition == "blocked"
    chain = SimChain()
    context = gate(chain)
    chain.seed = digest("other")
    with pytest.raises(ChainCheckError, match="seed_mismatch"):
        recheck(context, chain.rest(), chain.mongo())


def test_period_through_readers() -> None:
    chain = SimChain()
    context = gate(chain)
    offset = chain.epoch * 1000
    first, after = chain.blocks[9], chain.blocks[19]
    period = DateTimePeriod(
        from_unix_ms(first["block"]["timestamp"] + offset),
        from_unix_ms(after["block"]["timestamp"] + offset),
    )
    chain.finds.clear()
    result = acquire_datetime_period(period, context, chain.rest(), chain.mongo())
    assert (result.first_height, result.last_height) == (10, 19)
    assert chain.finds == ["blocks"] * 4
    future = preset_period("week", date(2040, 1, 1))
    with pytest.raises(PeriodError, match="not_finalized") as exc:
        acquire_datetime_period(future, context, chain.rest(), chain.mongo())
    assert exc.value.disposition == "deferred"
