"""Bounded acquisition: retries, re-reads, splitting, and time budgets."""

import httpx
import pytest
from bson import Int64
from pymongo.errors import AutoReconnect, OperationFailure

from sim_chain import SimChain
from symbol_network_report.acquisition import (
    Pacing,
    RetryingSource,
    RunBudget,
    acquire_chunk,
    with_retry,
)
from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.chunks import ChunkError
from symbol_network_report.http_reads import HttpReadError
from symbol_network_report.mongo_reads import MongoReadError
from test_chunks import point
from test_gate import gate


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def pacing(self) -> Pacing:
        return Pacing(self.sleep, lambda low, high: high)

    def budget(self, seconds: float = 100) -> RunBudget:
        return RunBudget(seconds, clock=self)


def failing(*errors: Exception):
    remaining = list(errors)

    def operation() -> str:
        if remaining:
            raise remaining.pop(0)
        return "ok"

    return operation


def unavailable() -> MongoReadError:
    return MongoReadError("x", "unavailable")


def test_retry_backoff_and_limit() -> None:
    clock = Clock()
    result = with_retry(
        failing(unavailable(), unavailable()), budget=clock.budget(), pacing=clock.pacing()
    )
    assert result == "ok"
    assert clock.sleeps == [2.0, 4.0]
    with pytest.raises(MongoReadError):
        with_retry(
            failing(*(unavailable() for _ in range(3))),
            budget=clock.budget(),
            pacing=clock.pacing(),
        )
    assert len(clock.sleeps) == 4


@pytest.mark.parametrize("kind", ["missing", "limit", "invalid", "budget", "incomplete"])
def test_permanent_failures_are_not_retried(kind: str) -> None:
    clock = Clock()
    with pytest.raises(MongoReadError):
        with_retry(failing(MongoReadError("x", kind)), budget=clock.budget(), pacing=clock.pacing())
    assert clock.sleeps == []


def test_retry_after_and_budget() -> None:
    clock = Clock()
    error = HttpReadError("unavailable", "x", 20)
    assert with_retry(failing(error), budget=clock.budget(), pacing=clock.pacing()) == "ok"
    assert clock.sleeps == [20]
    clock = Clock()
    with pytest.raises(HttpReadError):
        with_retry(failing(error), budget=clock.budget(10), pacing=clock.pacing())
    assert clock.sleeps == []
    budget = clock.budget(1)
    clock.now += 1
    with pytest.raises(ChunkError, match="budget") as exc:
        with_retry(failing(), budget=budget, pacing=clock.pacing())
    assert exc.value.disposition == "deferred"


def test_jitter_stays_within_bounds() -> None:
    clock, ranges = Clock(), []

    def uniform(low: float, high: float) -> float:
        ranges.append((low, high))
        return low

    with_retry(failing(unavailable()), budget=clock.budget(), pacing=Pacing(clock.sleep, uniform))
    assert ranges == [(1.0, 2.0)]
    assert clock.sleeps == [1.0]


@pytest.mark.parametrize("seconds", [0, -1, 86_401, float("nan")])
def test_invalid_budget(seconds: float) -> None:
    with pytest.raises(ValueError):
        RunBudget(seconds)


def test_retrying_source_over_real_readers() -> None:
    chain, clock = SimChain(), Clock()
    chain.fail_gets.append(httpx.Response(503, headers={"retry-after": "3"}))
    rest = RetryingSource(chain.rest(), clock.budget(), clock.pacing())
    assert rest.chain_info().finalized.height == 50
    chain.fail_finds.append(AutoReconnect("x"))
    mongo = RetryingSource(chain.mongo(), clock.budget(), clock.pacing())
    assert mongo.block_identity(5).height == 5
    assert clock.sleeps == [3, 2.0]
    chain.fail_finds.append(OperationFailure("x", 13))
    with pytest.raises(MongoReadError):
        mongo.block_identity(5)
    assert len(clock.sleeps) == 2


def acquire(chain: SimChain, low: int = 2, high: int = 50, clock: Clock | None = None):
    context = gate(chain)
    chain.finds.clear()
    return acquire_chunk(
        context,
        chain.mongo(),
        point(chain, low - 1),
        low,
        high,
        budget=(clock or Clock()).budget(),
    )


def test_whole_chunk() -> None:
    chunk = acquire(SimChain())
    assert (chunk.low, chunk.high) == (2, 50)


def test_declared_counts_shorten_the_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("symbol_network_report.acquisition.MAX_TX_ROWS", 100)
    monkeypatch.setattr("symbol_network_report.mongo_reads.MAX_TX_ROWS", 100)
    chain = SimChain(dense=30)
    chunk = acquire(chain)
    assert (chunk.low, chunk.high) == (2, 4)
    # Predecessor, one block read, and one transaction read; no oversized read was attempted.
    assert chain.finds == ["blocks", "blocks", "transactions"]
    following = acquire(chain, 5, 50)
    assert (following.low, following.high) == (5, 7)


def test_byte_limit_halves_the_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = SimChain(dense=20)
    context = gate(chain)
    previous = point(chain, 1)
    monkeypatch.setattr("symbol_network_report.mongo_reads._MAX_BSON_BYTES", 30_000)
    chunk = acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())
    assert chunk.low == 2
    assert 2 <= chunk.high < 50


def test_single_oversized_block_is_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("symbol_network_report.acquisition.MAX_TX_ROWS", 10)
    with pytest.raises(ChunkError, match="single_block_read_limit") as exc:
        acquire(SimChain(dense=11))
    assert exc.value.disposition == "blocked"
    chain = SimChain(dense=20)
    context, previous = gate(chain), point(chain, 1)
    monkeypatch.setattr("symbol_network_report.acquisition.MAX_TX_ROWS", 20_000)
    monkeypatch.setattr("symbol_network_report.mongo_reads._MAX_BSON_BYTES", 2_000)
    with pytest.raises(ChunkError, match="single_block_read_limit"):
        acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())


def test_underdeclared_dense_block_is_not_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Metadata may not hide documents beyond the bounded read."""
    monkeypatch.setattr("symbol_network_report.acquisition.MAX_TX_ROWS", 10)
    monkeypatch.setattr("symbol_network_report.mongo_reads.MAX_TX_ROWS", 10)
    chain = SimChain(dense=11)
    for block in chain.blocks[1:]:
        block["meta"]["transactionsCount"] = 1
        block["meta"]["totalTransactionsCount"] = 1
    with pytest.raises(ChunkError, match="single_block_read_limit"):
        acquire(chain)


def test_mismatch_is_reread_once_then_blocked() -> None:
    chain = SimChain()
    removed = chain.transactions.pop()
    assert removed["meta"]["height"] > 50
    target = next(row for row in chain.transactions if row["meta"]["height"] == 9)
    chain.transactions.remove(target)
    context, previous = gate(chain), point(chain, 1)
    chain.finds.clear()
    with pytest.raises(ChunkError, match="top_level_count_mismatch"):
        acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())
    assert chain.finds == ["blocks", "transactions"] * 2


def test_reread_can_recover_a_transient_gap() -> None:
    chain = SimChain()
    context, previous = gate(chain), point(chain, 1)
    gap = chain.blocks.pop(19)
    calls = []

    def restore(name: str) -> None:
        calls.append(name)
        if len(calls) == 2:
            chain.blocks.insert(19, gap)

    chain.before_find = restore
    chunk = acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())
    assert chunk.high == 50
    assert calls == ["blocks", "blocks", "transactions"]


def test_missing_height_is_never_an_empty_block() -> None:
    chain = SimChain()
    context, previous = gate(chain), point(chain, 1)
    del chain.blocks[19]
    with pytest.raises(ChunkError, match="block_range_incomplete") as exc:
        acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())
    assert exc.value.disposition == "blocked"


def test_unfinalized_height_is_never_requested() -> None:
    chain = SimChain()
    context, previous = gate(chain), point(chain, 1)
    chain.finds.clear()
    with pytest.raises(ChunkError, match="height_not_finalized") as exc:
        acquire_chunk(context, chain.mongo(), previous, 2, 51, budget=Clock().budget())
    assert exc.value.disposition == "deferred"
    with pytest.raises(ChunkError, match="invalid_chunk_range"):
        acquire_chunk(context, chain.mongo(), previous, 2, 2002, budget=Clock().budget())
    assert chain.finds == []


def test_structure_and_transport_errors() -> None:
    chain = SimChain()
    context, previous = gate(chain), point(chain, 1)
    chain.blocks[4]["block"]["height"] = 5
    with pytest.raises(ChainCheckError, match="block_range_incomplete|source_invalid"):
        acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())
    chain.blocks[4]["block"]["height"] = Int64(5)
    chain.fail_finds.append(AutoReconnect("x"))
    with pytest.raises(ChainCheckError, match="source_unavailable") as exc:
        acquire_chunk(context, chain.mongo(), previous, 2, 50, budget=Clock().budget())
    assert exc.value.disposition == "deferred"


def test_reader_deadline_caps_every_operation() -> None:
    chain = SimChain()
    seen = []
    reader = chain.mongo(remaining=lambda: 1.5)
    database = reader._database
    original = database.command
    database.command = lambda command: (seen.append(command["maxTimeMS"]), original(command))[1]
    reader.block_identity(5)
    assert seen == [1500]
    expired = chain.mongo(remaining=lambda: 0.0)
    for operation in (lambda: expired.block_identity(5), expired.server_version):
        with pytest.raises(MongoReadError, match="budget") as exc:
            operation()
        assert exc.value.kind == "budget"
