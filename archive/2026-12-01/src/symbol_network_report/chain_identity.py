"""Pure chain identity checks. Matching evidence is not runtime authorization."""

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from symbol_network_report.models import (
    MAINNET,
    TESTNET,
    BlockIdentity,
    ChainInfo,
    FinalizationRecord,
    NetworkProperties,
    RestNodeIdentity,
)

MAX_HEIGHT = (1 << 63) - 1
MAX_ROUND = (1 << 32) - 1
type Disposition = Literal["blocked", "deferred"]


class ChainCheckError(ValueError):
    """Fixed reason code; no raw source values."""

    def __init__(self, code: str, disposition: Disposition = "blocked") -> None:
        super().__init__(code)
        self.code = code
        self.disposition = disposition


def _network(value: int) -> int:
    if type(value) is not int or value not in (MAINNET, TESTNET):
        raise ChainCheckError("invalid_network_identifier")
    return value


def _hash(value: bytes) -> bytes:
    if type(value) is not bytes or len(value) != 32:
        raise ChainCheckError("invalid_hash_width")
    return value


def _height(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_HEIGHT:
        raise ChainCheckError("invalid_height")
    return value


def _round(value: int) -> int:
    if type(value) is not int or not 0 <= value <= MAX_ROUND:
        raise ChainCheckError("invalid_finalization_round")
    return value


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ChainCheckError("invalid_observation_time")
    try:
        return value.astimezone(UTC)
    except OverflowError, ValueError:
        raise ChainCheckError("invalid_observation_time") from None


def chain_id(network: int, seed: bytes, nemesis_hash: bytes) -> bytes:
    """SHA-256 of the exact 65-byte, Phase 0 identity encoding."""
    return sha256(bytes([_network(network)]) + _hash(seed) + _hash(nemesis_hash)).digest()


def fingerprint(identity: bytes, height: int, block_hash: bytes) -> bytes:
    """SHA-256 of chain ID, unsigned big-endian height, and block hash."""
    return sha256(_hash(identity) + _height(height).to_bytes(8, "big") + _hash(block_hash)).digest()


@dataclass(frozen=True, slots=True, repr=False)
class ChainIdentity:
    network_identifier: int
    generation_hash_seed: bytes
    nemesis_hash: bytes

    def __post_init__(self) -> None:
        _network(self.network_identifier)
        _hash(self.generation_hash_seed)
        _hash(self.nemesis_hash)

    @property
    def chain_id(self) -> bytes:
        return chain_id(self.network_identifier, self.generation_hash_seed, self.nemesis_hash)


@dataclass(frozen=True, slots=True, repr=False)
class FinalizedAnchor:
    chain_id: bytes
    height: int
    block_hash: bytes

    def __post_init__(self) -> None:
        _hash(self.chain_id)
        _height(self.height)
        _hash(self.block_hash)

    @property
    def fingerprint(self) -> bytes:
        return fingerprint(self.chain_id, self.height, self.block_hash)


@dataclass(frozen=True, slots=True, repr=False)
class IdentityEvidence:
    node: RestNodeIdentity | None
    properties: NetworkProperties | None
    rest_nemesis: BlockIdentity | None
    mongo_nemesis: BlockIdentity | None
    independent_seed: bytes | None = None


@dataclass(frozen=True, slots=True, repr=False)
class FinalizationEvidence:
    chain_info: ChainInfo | None
    rest_block: BlockIdentity | None
    mongo_block: BlockIdentity | None
    mongo_round: FinalizationRecord | None
    observed_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class AnchorEvidence:
    rest_block: BlockIdentity | None
    mongo_block: BlockIdentity | None


@dataclass(frozen=True, slots=True, repr=False)
class IdentityObservation:
    identity: ChainIdentity
    independent_seed_matched: bool


@dataclass(frozen=True, slots=True, repr=False)
class FinalizationObservation:
    network_identifier: int
    anchor: FinalizedAnchor
    tip_height: int
    epoch: int
    point: int
    observed_at: datetime


def _check_block(record: BlockIdentity, network: int, height: int) -> bytes:
    if not isinstance(record, BlockIdentity):
        raise ChainCheckError("invalid_block_identity")
    if _network(record.network_identifier) != network:
        raise ChainCheckError("network_mismatch")
    if _height(record.height) != height:
        raise ChainCheckError("block_height_mismatch")
    return _hash(record.block_hash)


def observe_identity(expected_network: int, evidence: IdentityEvidence) -> IdentityObservation:
    """Compare the two REST seed observations and both nemesis identities."""
    network = _network(expected_network)
    node, props = evidence.node, evidence.properties
    if node is None or props is None:
        raise ChainCheckError("identity_evidence_missing")
    if _network(node.network_identifier) != network:
        raise ChainCheckError("network_mismatch")
    if _network(props.network_identifier) != network:
        raise ChainCheckError("network_mismatch")
    seed = _hash(node.generation_hash_seed)
    if seed != _hash(props.generation_hash_seed):
        raise ChainCheckError("seed_mismatch")
    independent = evidence.independent_seed
    if independent is not None and seed != _hash(independent):
        raise ChainCheckError("independent_seed_mismatch")
    if evidence.rest_nemesis is None or evidence.mongo_nemesis is None:
        raise ChainCheckError("nemesis_evidence_missing")
    rest_hash = _check_block(evidence.rest_nemesis, network, 1)
    mongo_hash = _check_block(evidence.mongo_nemesis, network, 1)
    if rest_hash != mongo_hash:
        raise ChainCheckError("nemesis_hash_mismatch")
    return IdentityObservation(ChainIdentity(network, seed, rest_hash), independent is not None)


def observe_finalization(
    identity: ChainIdentity, evidence: FinalizationEvidence
) -> FinalizationObservation:
    """Compare one pinned REST finalization record with both sources."""
    at = _utc(evidence.observed_at)
    info = evidence.chain_info
    if info is None:
        raise ChainCheckError("finalization_evidence_missing", "deferred")
    tip = _height(info.height)
    record = info.finalized
    if record is None:
        raise ChainCheckError("finalization_evidence_missing", "deferred")
    height = _height(record.height)
    if height > tip:
        raise ChainCheckError("finalized_height_above_tip")
    epoch, point = _round(record.epoch), _round(record.point)
    block_hash = _hash(record.block_hash)
    network = identity.network_identifier
    if height == 1 and block_hash != identity.nemesis_hash:
        raise ChainCheckError("nemesis_hash_mismatch")
    # Check all available contradictory evidence before reporting a missing source.
    for row in (evidence.rest_block, evidence.mongo_block):
        if row is not None and _check_block(row, network, height) != block_hash:
            raise ChainCheckError("finalized_hash_mismatch")
    other = evidence.mongo_round
    if other is not None:
        actual = (_height(other.height), _round(other.epoch), _round(other.point))
        if actual != (height, epoch, point) or _hash(other.block_hash) != block_hash:
            raise ChainCheckError("finalization_record_mismatch")
    if evidence.rest_block is None or evidence.mongo_block is None or other is None:
        raise ChainCheckError("finalization_evidence_missing", "deferred")
    return FinalizationObservation(
        network, FinalizedAnchor(identity.chain_id, height, block_hash), tip, epoch, point, at
    )


def verify_registered_identity(observed: ChainIdentity, registered: ChainIdentity) -> None:
    """A different chain requires explicit registration, never automatic activation."""
    if observed != registered:
        raise ChainCheckError("registered_chain_mismatch")


def verify_previous_anchor(
    current: FinalizationObservation,
    saved: FinalizedAnchor,
    *,
    evidence: AnchorEvidence,
) -> None:
    """Compare persisted finalized history, even when the chain ID has not changed."""
    network = _network(current.network_identifier)
    if current.anchor.chain_id != saved.chain_id:
        raise ChainCheckError("saved_anchor_chain_mismatch")
    # A same-height conflicting hash is fatal even if another source is missing.
    if current.anchor.height == saved.height and current.anchor.block_hash != saved.block_hash:
        raise ChainCheckError("saved_anchor_hash_mismatch")
    for row in (evidence.rest_block, evidence.mongo_block):
        if row is not None and _check_block(row, network, saved.height) != saved.block_hash:
            raise ChainCheckError("saved_anchor_hash_mismatch")
    if current.anchor.height < saved.height:
        raise ChainCheckError("finalization_regressed", "deferred")
    if evidence.rest_block is None or evidence.mongo_block is None:
        raise ChainCheckError("saved_anchor_evidence_missing", "deferred")
