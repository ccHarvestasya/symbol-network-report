"""Explicit registration and switching; past generations are preserved."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from symbol_network_report.chain_identity import (
    ChainCheckError,
    ChainIdentity,
    IdentityObservation,
)
from symbol_network_report.chain_registry import (
    Approval,
    ChainRegistry,
    activate,
    register,
    require_active,
)
from symbol_network_report.models import MAINNET, TESTNET

NOW = datetime(2026, 11, 29, tzinfo=UTC)
OLD = ChainIdentity(TESTNET, b"s" * 32, b"n" * 32)
NEW = ChainIdentity(TESTNET, b"t" * 32, b"m" * 32)
MAIN = ChainIdentity(MAINNET, b"s" * 32, b"n" * 32)


def approve(action: str, identity: ChainIdentity, active: ChainIdentity | None = None) -> Approval:
    return Approval(action, identity.chain_id, active.chain_id if active else None, "ticket-1", NOW)


def add(
    registry: ChainRegistry, identity: ChainIdentity, active: ChainIdentity | None = None
) -> ChainRegistry:
    return register(
        registry,
        IdentityObservation(identity, True),
        epoch_adjustment_seconds=1,
        observed_at=NOW,
        approval=approve("register", identity, active),
        now=NOW,
    )


def test_registration_does_not_activate() -> None:
    registry = add(ChainRegistry(), OLD)
    assert registry.generations[0].number == 1
    assert registry.active(TESTNET) is None
    with pytest.raises(ChainCheckError, match="no_active_generation"):
        require_active(registry, TESTNET)


def test_switch_preserves_past_generation_and_can_return() -> None:
    registry = activate(add(ChainRegistry(), OLD), approve("activate", OLD), now=NOW)
    registry = add(registry, NEW, OLD)
    assert require_active(registry, TESTNET).identity == OLD
    switched = activate(registry, approve("activate", NEW, OLD), now=NOW)
    assert require_active(switched, TESTNET).identity == NEW
    assert [g.number for g in switched.generations] == [1, 2]
    assert switched.find(OLD.chain_id) == registry.find(OLD.chain_id)
    back = activate(switched, approve("activate", OLD, NEW), now=NOW)
    assert require_active(back, TESTNET).identity == OLD
    assert len(back.activations) == 3


def test_networks_are_independent() -> None:
    registry = activate(add(ChainRegistry(), OLD), approve("activate", OLD), now=NOW)
    registry = activate(add(registry, MAIN), approve("activate", MAIN), now=NOW)
    assert require_active(registry, TESTNET).identity == OLD
    assert require_active(registry, MAINNET).identity == MAIN
    assert [g.number for g in registry.generations] == [1, 1]


@pytest.mark.parametrize(
    ("approval", "code"),
    [
        (approve("activate", OLD), "approval_required"),
        (approve("register", NEW), "approval_chain_mismatch"),
        (approve("register", OLD, NEW), "approval_active_mismatch"),
        (replace(approve("register", OLD), approved_at=NOW + timedelta(1)), "not_yet_valid"),
        (None, "approval_required"),
    ],
)
def test_registration_requires_exact_approval(approval: object, code: str) -> None:
    with pytest.raises(ChainCheckError, match=code) as exc:
        register(
            ChainRegistry(),
            IdentityObservation(OLD, True),
            epoch_adjustment_seconds=1,
            observed_at=NOW,
            approval=approval,
            now=NOW,
        )
    assert exc.value.disposition == "blocked"


def test_unconfirmed_seed_and_duplicates_rejected() -> None:
    with pytest.raises(ChainCheckError, match="independent_seed_required"):
        register(
            ChainRegistry(),
            IdentityObservation(OLD, False),
            epoch_adjustment_seconds=1,
            observed_at=NOW,
            approval=approve("register", OLD),
            now=NOW,
        )
    with pytest.raises(ChainCheckError, match="already_registered"):
        add(add(ChainRegistry(), OLD), OLD)


def test_activation_guards() -> None:
    registry = add(ChainRegistry(), OLD)
    with pytest.raises(ChainCheckError, match="not_registered"):
        activate(registry, approve("activate", NEW), now=NOW)
    with pytest.raises(ChainCheckError, match="approval_required"):
        activate(registry, approve("register", OLD), now=NOW)
    active = activate(registry, approve("activate", OLD), now=NOW)
    with pytest.raises(ChainCheckError, match="approval_active_mismatch"):
        activate(active, approve("activate", OLD), now=NOW)
    with pytest.raises(ChainCheckError, match="already_active"):
        activate(active, approve("activate", OLD, OLD), now=NOW)


@pytest.mark.parametrize("value", ["", "has space", "a" * 65, "../x", 1, "mongodb://u:p@h"])
def test_reference_is_a_short_label(value: object) -> None:
    with pytest.raises(ChainCheckError, match="reference"):
        Approval("register", OLD.chain_id, None, value, NOW)


@pytest.mark.parametrize("value", [True, -1, 1 << 40, "1"])
def test_epoch_boundary(value: object) -> None:
    with pytest.raises(ChainCheckError, match="epoch"):
        register(
            ChainRegistry(),
            IdentityObservation(OLD, True),
            epoch_adjustment_seconds=value,
            observed_at=NOW,
            approval=approve("register", OLD),
            now=NOW,
        )


def test_tampered_history_rejected() -> None:
    registry = activate(add(ChainRegistry(), OLD), approve("activate", OLD), now=NOW)
    with pytest.raises(ChainCheckError, match="activation_without_generation"):
        ChainRegistry((), registry.activations)
    with pytest.raises(ChainCheckError, match="activation_history_mismatch"):
        ChainRegistry(registry.generations, registry.activations * 2)
    with pytest.raises(ChainCheckError, match="duplicate_generation"):
        ChainRegistry(registry.generations * 2)
