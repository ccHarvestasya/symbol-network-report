"""One finite differential run: verify, acquire, aggregate, and commit; then exit."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from symbol_network_report.acquisition import Pacing, RetryingSource, RunBudget, acquire_chunk
from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.chain_registry import Generation, require_active
from symbol_network_report.chunks import BlockChunk, ChainPoint, ChunkError
from symbol_network_report.gate import MongoSource, RestSource, RunContext, open_gate, recheck
from symbol_network_report.metrics import definitions_digest
from symbol_network_report.mongo_reads import MAX_CHUNK_BLOCKS
from symbol_network_report.operator_evidence import OperatorEvidence
from symbol_network_report.source_errors import read
from symbol_network_report.storage import DataRoot, JobState, StatisticsStore, StorageError, Stream

CHUNK_PAUSE_SECONDS = 0.1

# Administrator input or setup; no source contradiction, so no explicit unblock is needed.
_SETUP_CODES = frozenset(
    {
        "coverage_start_required",
        "invalid_coverage_start",
        "no_active_generation",
        "stream_exists",
    }
)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class RunLimits:
    chunk_heights: int = MAX_CHUNK_BLOCKS
    max_heights: int = MAX_CHUNK_BLOCKS

    def __post_init__(self) -> None:
        for value, maximum in (
            (self.chunk_heights, MAX_CHUNK_BLOCKS),
            (self.max_heights, 100_000),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ChainCheckError("invalid_run_limits")


@dataclass(frozen=True, slots=True, repr=False)
class Runtime:
    """Everything one run needs; all external effects are injected."""

    network: int
    rest: RestSource
    mongo: MongoSource
    evidence: OperatorEvidence
    budget: RunBudget
    guard: Callable[[], None] = lambda: None
    pacing: Pacing = Pacing()
    clock: Callable[[], datetime] = _now

    def sources(self) -> tuple[RetryingSource, RetryingSource]:
        return (
            RetryingSource(self.rest, self.budget, self.pacing),
            RetryingSource(self.mongo, self.budget, self.pacing),
        )

    def check(self) -> None:
        self.budget.require()
        self.guard()
        now = self.clock()
        if not self.evidence.approved_at <= now < self.evidence.expires_at:
            raise ChainCheckError("approval_not_valid_now", "deferred")


@dataclass(frozen=True, slots=True)
class RunResult:
    """Counts and fixed codes only; safe to print and share."""

    state: JobState
    code: str | None
    commits: int
    blocks: int
    caught_up: bool


def _confirm(chunk: BlockChunk, context: RunContext, rest: RestSource, mongo: MongoSource) -> None:
    """The chunk end must be on the chain both sources agree on before it is saved."""
    if read(lambda: rest.block_identity(chunk.high)).block_hash != chunk.last.block_hash:
        raise ChunkError("chunk_rest_mismatch")
    anchor = context.finalization.anchor
    if chunk.high == anchor.height and chunk.last.block_hash != anchor.block_hash:
        raise ChunkError("finalized_hash_mismatch")
    recheck(context, rest, mongo)


def _saved(stats: StatisticsStore, stream: Stream | None) -> tuple:
    anchors = list(stream.anchors if stream else ())
    observed = stats.last_observed_anchor()
    if observed is not None and observed not in anchors:
        anchors.append(observed)
    return tuple(anchors)


def _open(
    root: DataRoot, runtime: Runtime, job_id: str
) -> tuple[Generation, StatisticsStore, Stream | None, RunContext]:
    registry = root.registry().load()
    generation = require_active(registry, runtime.network)
    stats = root.statistics(generation)
    stream = stats.stream(definitions_digest())
    if stream is not None:
        stats.verify(stream)
    runtime.check()
    rest, mongo = runtime.sources()
    context = open_gate(
        runtime.network,
        rest,
        mongo,
        evidence=runtime.evidence,
        registry=registry,
        saved_anchors=_saved(stats, stream),
        clock=runtime.clock,
    )
    stats.record_finalization(context.finalization, job_id)
    return generation, stats, stream, context


def _execute(
    root: DataRoot, runtime: Runtime, job_id: str, work: Callable[[], tuple[int, int, bool]]
) -> RunResult:
    """Run bookkeeping around one unit of work; every outcome is recorded."""
    try:
        jobs = root.jobs()
        jobs.start(job_id, runtime.network, now=runtime.clock())
    except ChainCheckError as error:
        return RunResult(error.disposition, error.code, 0, 0, False)
    state: JobState = "failed"
    code: str | None = "internal_error"
    commits = blocks = 0
    caught_up = False
    try:
        commits, blocks, caught_up = work()
        state, code = "completed", None
    except ChainCheckError as error:
        state = "failed" if error.code in _SETUP_CODES else error.disposition
        code = error.code
    except sqlite3.Error:
        code = "storage_failed"
    except KeyboardInterrupt:
        # Returned, not raised: the caller reports what was actually committed.
        state, code = "interrupted", "interrupted"
    finally:
        try:
            jobs.finish(job_id, state, code, now=runtime.clock())
        except StorageError:
            # The index is not the source of truth; the next run reconciles it.
            pass
    if state != "completed":
        row = next((row for row in jobs.rows() if row["job_id"] == job_id), None)
        commits, blocks = (row["commits"], row["blocks"]) if row else (0, 0)
    return RunResult(state, code, commits, blocks, caught_up)


def initialize(
    root: DataRoot, runtime: Runtime, *, start_height: int, reference: str, job_id: str
) -> RunResult:
    """Create the coverage start chosen by the administrator. No history is acquired."""

    def work() -> tuple[int, int, bool]:
        generation, stats, stream, context = _open(root, runtime, job_id)
        if stream is not None:
            raise StorageError("stream_exists")
        finalized = context.finalization.anchor.height
        if type(start_height) is not int or not 1 <= start_height <= finalized:
            raise StorageError("invalid_coverage_start")
        rest, mongo = runtime.sources()
        origin = None
        if start_height > 1:
            block = read(lambda: mongo.blocks(start_height - 1, start_height - 1))[0]
            identity = read(lambda: rest.block_identity(start_height - 1))
            if identity.block_hash != block.block_hash:
                raise ChunkError("chunk_rest_mismatch")
            origin = ChainPoint.of(block)
        recheck(context, rest, mongo)
        stats.create_stream(
            definitions_digest(), start_height, origin, reference=reference, now=runtime.clock()
        )
        return 0, 0, False

    return _execute(root, runtime, job_id, work)


def collect(root: DataRoot, runtime: Runtime, limits: RunLimits, *, job_id: str) -> RunResult:
    """Catch up from the committed cursor to the pinned finalized height, in order."""

    def work() -> tuple[int, int, bool]:
        generation, stats, stream, context = _open(root, runtime, job_id)
        if stream is None:
            raise StorageError("coverage_start_required")
        rest, mongo = runtime.sources()
        finalized = context.finalization.anchor.height
        allowed = min(limits.max_heights, runtime.evidence.max_heights_per_run)
        stop = min(finalized, stream.next_height - 1 + allowed)
        commits = blocks = 0
        while stream.next_height <= stop:
            runtime.check()
            low = stream.next_height
            high = min(low + limits.chunk_heights - 1, stop)
            chunk = acquire_chunk(context, mongo, stream.position, low, high, budget=runtime.budget)
            _confirm(chunk, context, rest, mongo)
            stream = stats.commit_chunk(
                stream,
                chunk,
                context.finalization,
                epoch_adjustment_seconds=generation.epoch_adjustment_seconds,
                source_versions=context.versions,
                job_id=job_id,
                now=runtime.clock(),
            )
            commits += 1
            blocks += chunk.high - chunk.low + 1
            root.jobs().progress(job_id, chain_id=context.chain_id, commits=commits, blocks=blocks)
            if stream.next_height <= stop:
                runtime.pacing.sleep(CHUNK_PAUSE_SECONDS)
        return commits, blocks, stream.next_height > finalized

    return _execute(root, runtime, job_id, work)
