"""Finite chunk acquisition: bounded retries, one re-read, splitting, and a run budget."""

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from symbol_network_report.chunks import BlockChunk, ChainPoint, ChunkError, verify_chunk
from symbol_network_report.gate import MongoSource, RunContext
from symbol_network_report.mongo_reads import MAX_CHUNK_BLOCKS, MAX_TX_ROWS
from symbol_network_report.source_errors import SOURCE_ERRORS, failure_kind, source_check_error

MAX_ATTEMPTS = 3
FIRST_DELAY_SECONDS = 2.0
MAX_DELAY_SECONDS = 30.0


class RunBudget:
    """Wall-clock budget of one finite batch, measured on a monotonic clock."""

    def __init__(self, seconds: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        if not 0 < seconds <= 24 * 3600:
            raise ValueError("invalid run budget")
        self._clock = clock
        self._deadline = clock() + seconds

    def remaining(self) -> float:
        return self._deadline - self._clock()

    def require(self, seconds: float = 0.0) -> None:
        if self.remaining() <= seconds:
            raise ChunkError("run_budget_exhausted", "deferred")


@dataclass(frozen=True, slots=True)
class Pacing:
    sleep: Callable[[float], None] = time.sleep
    uniform: Callable[[float, float], float] = random.uniform


def with_retry[T](
    operation: Callable[[], T], *, budget: RunBudget, pacing: Pacing | None = None
) -> T:
    """Retry temporary failures only, honouring Retry-After within the remaining budget."""
    pacing = pacing or Pacing()
    attempt = 1
    while True:
        budget.require()
        try:
            return operation()
        except SOURCE_ERRORS as error:
            if failure_kind(error) != "unavailable" or attempt >= MAX_ATTEMPTS:
                raise
            base = min(FIRST_DELAY_SECONDS * 2 ** (attempt - 1), MAX_DELAY_SECONDS)
            delay = max(pacing.uniform(base / 2, base), getattr(error, "retry_after", None) or 0)
            if delay >= budget.remaining():
                raise
            pacing.sleep(delay)
            attempt += 1


class RetryingSource:
    """Applies the retry policy to the fixed methods of one source."""

    def __init__(self, source: object, budget: RunBudget, pacing: Pacing | None = None) -> None:
        self._source, self._budget, self._pacing = source, budget, pacing

    def __getattr__(self, name: str) -> Callable:
        method = getattr(self._source, name)

        def call(*arguments: int) -> object:
            return with_retry(lambda: method(*arguments), budget=self._budget, pacing=self._pacing)

        return call


def _tx_prefix(blocks: tuple, maximum: int) -> tuple:
    """Longest prefix whose declared transaction documents fit one bounded read."""
    total = 0
    for position, block in enumerate(blocks):
        total += block.total_transaction_count
        if total > maximum:
            return blocks[:position]
    return blocks


def _attempt(
    context: RunContext, mongo: MongoSource, previous: ChainPoint | None, low: int, high: int
) -> BlockChunk:
    """One read of at most [low, high]; limits shorten the chunk instead of failing it."""
    while True:
        try:
            blocks = _tx_prefix(mongo.blocks(low, high), MAX_TX_ROWS)
            if not blocks:
                raise ChunkError("single_block_read_limit")
            last = low + len(blocks) - 1
            top, embedded = mongo.transactions(low, last)
            break
        except SOURCE_ERRORS as error:
            if failure_kind(error) != "limit":
                raise
            if low == high:
                raise ChunkError("single_block_read_limit") from None
            high = low + (high - low) // 2
    identity = context.generation.identity
    return verify_chunk(
        context.chain_id,
        context.network_identifier,
        identity.nemesis_hash,
        previous,
        low,
        last,
        blocks,
        top,
        embedded,
    )


def acquire_chunk(
    context: RunContext,
    mongo: MongoSource,
    previous: ChainPoint | None,
    low: int,
    high: int,
    *,
    budget: RunBudget,
) -> BlockChunk:
    """Acquire and verify a chunk below the pinned finalized height; re-read once on mismatch."""
    if high - low + 1 > MAX_CHUNK_BLOCKS:
        raise ChunkError("invalid_chunk_range")
    if high > context.finalization.anchor.height:
        raise ChunkError("height_not_finalized", "deferred")
    for final in (False, True):
        budget.require()
        try:
            return _attempt(context, mongo, previous, low, high)
        except ChunkError as error:
            if final or error.disposition == "deferred" or error.code == "single_block_read_limit":
                raise
        except SOURCE_ERRORS as error:
            kind = failure_kind(error)
            if kind not in ("incomplete", "invalid"):
                raise source_check_error(error) from None
            if final:
                if kind == "incomplete":
                    raise ChunkError("block_range_incomplete") from None
                raise source_check_error(error) from None
    raise AssertionError("unreachable")
