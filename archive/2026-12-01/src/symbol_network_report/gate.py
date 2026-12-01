"""Integrated run gate: versions, identity, generation, finality, and saved history."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from symbol_network_report.chain_identity import (
    AnchorEvidence,
    ChainCheckError,
    FinalizationEvidence,
    FinalizationObservation,
    FinalizedAnchor,
    IdentityEvidence,
    IdentityObservation,
    observe_finalization,
    observe_identity,
    verify_previous_anchor,
    verify_registered_identity,
)
from symbol_network_report.chain_registry import ChainRegistry, Generation, require_active
from symbol_network_report.models import (
    BlockIdentity,
    BlockRecord,
    ChainInfo,
    EmbeddedTransactionRecord,
    FinalizationRecord,
    NetworkProperties,
    NodeHealth,
    RestNodeIdentity,
    TransactionRecord,
)
from symbol_network_report.operator_evidence import OperatorEvidence
from symbol_network_report.periods import (
    BoundaryBlock,
    DateTimePeriod,
    PeriodBoundaries,
    ResolvedPeriod,
    period_timestamps,
    resolve_datetime_period,
)
from symbol_network_report.rest_normalization import catapult_version
from symbol_network_report.source_errors import read, read_optional


class RestSource(Protocol):
    def chain_info(self) -> ChainInfo: ...
    def node_info(self) -> RestNodeIdentity: ...
    def network_properties(self) -> NetworkProperties: ...
    def block_identity(self, height: int) -> BlockIdentity: ...
    def server_version(self) -> str: ...
    def health(self) -> NodeHealth: ...


class MongoSource(Protocol):
    def server_version(self) -> str: ...
    def block_identity(self, height: int) -> BlockIdentity: ...
    def finalized_round(self, epoch: int, point: int) -> FinalizationRecord: ...
    def blocks(self, low: int, high: int) -> tuple[BlockRecord, ...]: ...
    def transactions(
        self, low: int, high: int
    ) -> tuple[tuple[TransactionRecord, ...], tuple[EmbeddedTransactionRecord, ...]]: ...
    def first_at_or_after(self, timestamp_ms: int) -> BlockRecord | None: ...
    def last_before(self, timestamp_ms: int) -> BlockRecord | None: ...


@dataclass(frozen=True, slots=True, repr=False)
class RunContext:
    """One pinned, verified view. It is evidence for a run, not a reusable permission."""

    network_identifier: int
    generation: Generation
    finalization: FinalizationObservation
    properties: NetworkProperties
    versions: tuple[str, ...]

    @property
    def chain_id(self) -> bytes:
        return self.generation.identity.chain_id


def _now() -> datetime:
    return datetime.now(UTC)


def check_runtime(rest: RestSource, mongo: MongoSource, evidence: OperatorEvidence) -> tuple:
    """Node health and exact approved versions. A changed version needs a new approval."""
    health = read(rest.health)
    if not (health.api_up and health.database_up):
        raise ChainCheckError("node_unhealthy", "deferred")
    node = read(rest.node_info)
    observed = (
        f"catapult:{catapult_version(node.version)}",
        f"mongodb:{read(mongo.server_version)}",
        f"rest:{read(rest.server_version)}",
    )
    if observed != (*evidence.mongo_versions, *evidence.rest_versions):
        raise ChainCheckError("source_version_mismatch")
    return node, observed


def inspect_identity(
    network: int, rest: RestSource, mongo: MongoSource, evidence: OperatorEvidence
) -> tuple[IdentityObservation, NetworkProperties, tuple[str, ...]]:
    """Versions and identity only; used before a generation has been registered."""
    node, versions = check_runtime(rest, mongo, evidence)
    properties = read(rest.network_properties)
    observation = observe_identity(
        network,
        IdentityEvidence(
            node,
            properties,
            read_optional(lambda: rest.block_identity(1)),
            read_optional(lambda: mongo.block_identity(1)),
            evidence.independent_seed,
        ),
    )
    if not observation.independent_seed_matched:
        raise ChainCheckError("independent_seed_required")
    if properties.epoch_adjustment_seconds != evidence.epoch_adjustment_seconds:
        raise ChainCheckError("epoch_adjustment_mismatch")
    return observation, properties, versions


def _anchor_evidence(rest: RestSource, mongo: MongoSource, height: int) -> AnchorEvidence:
    return AnchorEvidence(
        read_optional(lambda: rest.block_identity(height)),
        read_optional(lambda: mongo.block_identity(height)),
    )


def open_gate(
    network: int,
    rest: RestSource,
    mongo: MongoSource,
    *,
    evidence: OperatorEvidence,
    registry: ChainRegistry,
    saved_anchors: tuple[FinalizedAnchor, ...] = (),
    clock: Callable[[], datetime] = _now,
) -> RunContext:
    """Fail closed unless every mandatory item matches one registered active generation."""
    generation = require_active(registry, network)
    observation, properties, versions = inspect_identity(network, rest, mongo, evidence)
    verify_registered_identity(observation.identity, generation.identity)
    if properties.epoch_adjustment_seconds != generation.epoch_adjustment_seconds:
        raise ChainCheckError("epoch_adjustment_mismatch")
    info = read(rest.chain_info)
    record = info.finalized
    blocks = _anchor_evidence(rest, mongo, record.height)
    finalization = observe_finalization(
        generation.identity,
        FinalizationEvidence(
            info,
            blocks.rest_block,
            blocks.mongo_block,
            read_optional(lambda: mongo.finalized_round(record.epoch, record.point)),
            clock(),
        ),
    )
    for saved in saved_anchors:
        verify_previous_anchor(
            finalization, saved, evidence=_anchor_evidence(rest, mongo, saved.height)
        )
    return RunContext(network, generation, finalization, properties, versions)


def recheck(context: RunContext, rest: RestSource, mongo: MongoSource) -> None:
    """Confirm just before saving that neither source left the pinned chain or boundary."""
    identity, pinned = context.generation.identity, context.finalization
    node = read(rest.node_info)
    if node.generation_hash_seed != identity.generation_hash_seed:
        raise ChainCheckError("seed_mismatch")
    current = read(rest.chain_info).finalized
    if current.height == pinned.anchor.height and current.block_hash != pinned.anchor.block_hash:
        raise ChainCheckError("finalized_hash_mismatch")
    verify_previous_anchor(
        pinned, pinned.anchor, evidence=_anchor_evidence(rest, mongo, pinned.anchor.height)
    )
    if current.height < pinned.anchor.height:
        raise ChainCheckError("finalization_regressed", "deferred")


def _boundary(rest: RestSource, block: BlockRecord | None) -> BoundaryBlock | None:
    if block is None:
        return None
    return BoundaryBlock(block, read_optional(lambda: rest.block_identity(block.height)))


def acquire_datetime_period(
    period: DateTimePeriod, context: RunContext, rest: RestSource, mongo: MongoSource
) -> ResolvedPeriod:
    """Read only the four boundary blocks and prove the period against the pinned run."""
    start, end = period_timestamps(period, context.generation)
    rows = PeriodBoundaries(
        _boundary(rest, read(lambda: mongo.last_before(start))),
        _boundary(rest, read(lambda: mongo.first_at_or_after(start))),
        _boundary(rest, read(lambda: mongo.last_before(end))),
        _boundary(rest, read(lambda: mongo.first_at_or_after(end))),
    )
    return resolve_datetime_period(period, rows, context.generation, context.finalization)
