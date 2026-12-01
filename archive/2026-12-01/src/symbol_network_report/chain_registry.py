"""Explicit chain generations; observations alone never register or activate anything."""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from symbol_network_report.chain_identity import (
    ChainCheckError,
    ChainIdentity,
    IdentityObservation,
    _hash,
    _network,
    _utc,
)

type Action = Literal["register", "activate"]

_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
_MAX_EPOCH_SECONDS = (1 << 40) - 1


def approval_reference(value: object) -> str:
    """Short label of the administrator's record; free text and secrets are not accepted."""
    if type(value) is not str or not _REFERENCE.fullmatch(value):
        raise ChainCheckError("invalid_approval_reference")
    return value


def epoch_seconds(value: object) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_EPOCH_SECONDS:
        raise ChainCheckError("invalid_epoch_adjustment")
    return value


@dataclass(frozen=True, slots=True, repr=False)
class Approval:
    """Administrator decision naming the exact chain and the generation it replaces."""

    action: Action
    chain_id: bytes
    expected_active: bytes | None
    reference: str
    approved_at: datetime

    def __post_init__(self) -> None:
        if self.action not in ("register", "activate"):
            raise ChainCheckError("invalid_approval_action")
        _hash(self.chain_id)
        if self.expected_active is not None:
            _hash(self.expected_active)
        approval_reference(self.reference)
        _utc(self.approved_at)


@dataclass(frozen=True, slots=True, repr=False)
class Generation:
    identity: ChainIdentity
    number: int
    epoch_adjustment_seconds: int
    first_observed_at: datetime
    registered_at: datetime
    reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.identity, ChainIdentity):
            raise ChainCheckError("invalid_generation")
        if type(self.number) is not int or self.number < 1:
            raise ChainCheckError("invalid_generation_number")
        epoch_seconds(self.epoch_adjustment_seconds)
        if _utc(self.first_observed_at) > _utc(self.registered_at):
            raise ChainCheckError("invalid_observation_time")
        approval_reference(self.reference)


@dataclass(frozen=True, slots=True, repr=False)
class Activation:
    network_identifier: int
    chain_id: bytes
    previous: bytes | None
    activated_at: datetime
    reference: str


@dataclass(frozen=True, slots=True, repr=False)
class ChainRegistry:
    """Append-only histories; the last activation per network is the active generation."""

    generations: tuple[Generation, ...] = ()
    activations: tuple[Activation, ...] = ()

    def __post_init__(self) -> None:
        known = {item.identity.chain_id: item for item in self.generations}
        numbers = {(item.identity.network_identifier, item.number) for item in self.generations}
        if len(known) != len(self.generations) or len(numbers) != len(self.generations):
            raise ChainCheckError("duplicate_generation")
        current: dict[int, bytes] = {}
        for item in self.activations:
            owner = known.get(item.chain_id)
            if owner is None or owner.identity.network_identifier != item.network_identifier:
                raise ChainCheckError("activation_without_generation")
            if current.get(item.network_identifier) != item.previous:
                raise ChainCheckError("activation_history_mismatch")
            if item.previous == item.chain_id:
                raise ChainCheckError("generation_already_active")
            current[item.network_identifier] = item.chain_id

    def find(self, chain_id: bytes) -> Generation | None:
        return next((g for g in self.generations if g.identity.chain_id == chain_id), None)

    def active(self, network: int) -> Generation | None:
        _network(network)
        rows = [item for item in self.activations if item.network_identifier == network]
        return self.find(rows[-1].chain_id) if rows else None


def require_active(registry: ChainRegistry, network: int) -> Generation:
    generation = registry.active(network)
    if generation is None:
        raise ChainCheckError("no_active_generation")
    return generation


def _approved(approval: Approval, action: Action, chain_id: bytes, now: datetime) -> None:
    if not isinstance(approval, Approval) or approval.action != action:
        raise ChainCheckError("approval_required")
    if approval.chain_id != chain_id:
        raise ChainCheckError("approval_chain_mismatch")
    if _utc(approval.approved_at) > now:
        raise ChainCheckError("approval_not_yet_valid")


def register(
    registry: ChainRegistry,
    observation: IdentityObservation,
    *,
    epoch_adjustment_seconds: int,
    observed_at: datetime,
    approval: Approval,
    now: datetime,
) -> ChainRegistry:
    """Add a generation without activating it. Existing generations are never replaced."""
    now = _utc(now)
    if not observation.independent_seed_matched:
        raise ChainCheckError("independent_seed_required")
    identity = observation.identity
    _approved(approval, "register", identity.chain_id, now)
    active = registry.active(identity.network_identifier)
    if approval.expected_active != (active.identity.chain_id if active else None):
        raise ChainCheckError("approval_active_mismatch")
    if registry.find(identity.chain_id) is not None:
        raise ChainCheckError("generation_already_registered")
    peers = [
        item.number
        for item in registry.generations
        if item.identity.network_identifier == identity.network_identifier
    ]
    generation = Generation(
        identity,
        max(peers, default=0) + 1,
        epoch_seconds(epoch_adjustment_seconds),
        _utc(observed_at),
        now,
        approval.reference,
    )
    return replace(registry, generations=(*registry.generations, generation))


def activate(registry: ChainRegistry, approval: Approval, *, now: datetime) -> ChainRegistry:
    """Switch the active generation only from the exact generation named in the approval."""
    now = _utc(now)
    generation = registry.find(approval.chain_id)
    if generation is None:
        raise ChainCheckError("generation_not_registered")
    _approved(approval, "activate", generation.identity.chain_id, now)
    network = generation.identity.network_identifier
    active = registry.active(network)
    previous = active.identity.chain_id if active else None
    if approval.expected_active != previous:
        raise ChainCheckError("approval_active_mismatch")
    entry = Activation(network, approval.chain_id, previous, now, approval.reference)
    return replace(registry, activations=(*registry.activations, entry))
