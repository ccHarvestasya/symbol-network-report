"""Vertical runs: simulated sources through real readers, gates, checks, and storage."""

import os
import signal
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from bson import Int64
from pymongo.errors import AutoReconnect

from sim_chain import SimChain, digest
from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.chain_registry import ChainRegistry
from symbol_network_report.chunks import ChunkError
from symbol_network_report.collector import RunLimits, RunResult, Runtime, collect, initialize
from symbol_network_report.metrics import compute_metrics, definitions_digest
from symbol_network_report.models import MAINNET, TESTNET
from symbol_network_report.preflight import ResourceError
from symbol_network_report.storage import DataRoot, StatisticsStore, Stream
from test_acquisition import Clock
from test_gate import evidence, registered
from test_storage import states

NOW = datetime(2026, 11, 29, tzinfo=UTC)


class Bench:
    def __init__(self, path: Path, *chains: SimChain) -> None:
        self.path = path
        self.chains = {chain.network: chain for chain in chains or (SimChain(),)}
        self.clock = Clock()
        self.now = NOW
        self.jobs = 0
        registry = ChainRegistry()
        for chain in self.chains.values():
            registry = registered(chain, registry)
        self.registry = registry
        with DataRoot(path) as root:
            root.registry().save(registry, expected=ChainRegistry())

    @property
    def chain(self) -> SimChain:
        return next(iter(self.chains.values()))

    def runtime(self, network: int | None = None, **changes: object) -> Runtime:
        chain = self.chains[network] if network else self.chain
        values = {
            "network": chain.network,
            "rest": chain.rest(),
            "mongo": chain.mongo(),
            "evidence": evidence(chain),
            "budget": self.clock.budget(1000),
            "pacing": self.clock.pacing(),
            "clock": lambda: self.now,
            **changes,
        }
        return Runtime(**values)

    def init(self, start: int = 2, network: int | None = None) -> RunResult:
        self.jobs += 1
        with DataRoot(self.path) as root:
            return initialize(
                root,
                self.runtime(network),
                start_height=start,
                reference="ticket",
                job_id=f"job-{self.jobs}",
            )

    def run(
        self, network: int | None = None, width: int = 2000, maximum: int = 2000, **changes
    ) -> RunResult:
        self.jobs += 1
        with DataRoot(self.path) as root:
            return collect(
                root,
                self.runtime(network, **changes),
                RunLimits(width, maximum),
                job_id=f"job-{self.jobs}",
            )

    def view[T](self, use: Callable[[StatisticsStore, Stream], T], network: int | None = None) -> T:
        chain = self.chains[network] if network else self.chain
        with DataRoot(self.path) as root:
            store = root.statistics(root.registry().load().active(chain.network))
            stream = store.stream(definitions_digest())
            store.verify(stream)
            return use(store, stream)

    def snapshot(self, network: int | None = None) -> dict[int, str]:
        return self.view(states, network)

    def height(self) -> int:
        return self.view(lambda _store, stream: stream.next_height - 1)

    @staticmethod
    def job_rows_locked(root: DataRoot) -> list[str]:
        return [row["job_id"] for row in root.jobs().rows() if row["state"] == "blocked"]

    def job_rows(self) -> list[dict]:
        with DataRoot(self.path) as root:
            return root.jobs().rows()


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    result = Bench(tmp_path / "data")
    assert result.init() == RunResult("completed", None, 0, 0, False)
    return result


def test_end_to_end(bench: Bench) -> None:
    assert bench.run() == RunResult("completed", None, 1, 49, True)
    assert bench.height() == 50

    def check(store: StatisticsStore, stream: Stream) -> None:
        hours = [hour for hour, _ in store.states(stream)]
        total = store.closed_total(
            stream, hours[1], hours[-1], epoch_adjustment_seconds=bench.chain.epoch
        )
        values = compute_metrics(total)
        rows = [
            row
            for row in bench.chain.blocks
            if hours[1] <= row["block"]["timestamp"] + bench.chain.epoch * 1000 < hours[-1]
        ]
        assert values["block.count"] == len(rows)
        assert values["fee.total"] == sum(row["meta"]["totalFee"] for row in rows)
        assert values["transaction.entity.count"] == sum(
            row["meta"]["totalTransactionsCount"] for row in rows
        )

    bench.view(check)


@pytest.mark.parametrize("width", [1, 2, 7, 13, 48, 49])
def test_chunk_width_and_batch_agree(tmp_path: Path, width: int) -> None:
    whole, parts = Bench(tmp_path / "a"), Bench(tmp_path / "b")
    whole.init()
    parts.init()
    whole.run()
    assert parts.run(width=width).caught_up
    assert parts.snapshot() == whole.snapshot()


@pytest.mark.parametrize("steps", [(50,), (12, 13, 30, 50), tuple(range(3, 51))])
def test_start_frequency_agrees_with_batch(tmp_path: Path, steps: tuple) -> None:
    whole = Bench(tmp_path / "a")
    whole.init()
    whole.run()
    parts = Bench(tmp_path / "b", SimChain(tip=60, finalized=2))
    parts.init()
    for height in steps:
        parts.chain.finalize(height)
        assert parts.run(width=5).caught_up
        assert parts.height() == height
    assert parts.snapshot() == whole.snapshot()


def test_empty_and_transaction_bearing_deltas(tmp_path: Path) -> None:
    bench = Bench(tmp_path / "d", SimChain(finalized=10))
    bench.init()
    bench.run()
    for height in (11, 12, 15):
        bench.chain.finalize(height)
        before = bench.height()
        assert bench.run().blocks == height - before
    counts = bench.view(
        lambda store, stream: sum(state.blocks for _hour, state in store.states(stream))
    )
    assert counts == 14


def test_no_progress_records_observation_only(bench: Bench) -> None:
    bench.run()
    before = bench.snapshot()
    bench.now += timedelta(minutes=30)
    assert bench.run() == RunResult("completed", None, 0, 0, True)
    assert bench.snapshot() == before
    observed = bench.view(
        lambda store, _stream: store._db.execute(
            "SELECT count(*), count(DISTINCT observed_ms) FROM finalization_observations"
        ).fetchone()
    )
    assert observed == (3, 2)


def test_coverage_start_must_be_explicit(tmp_path: Path) -> None:
    bench = Bench(tmp_path / "d")
    assert bench.run() == RunResult("failed", "coverage_start_required", 0, 0, False)
    assert bench.init(51).code == "invalid_coverage_start"
    assert bench.init(0).code == "invalid_coverage_start"
    assert bench.init(30).state == "completed"
    assert bench.run().blocks == 21
    assert bench.init(10).code == "stream_exists"
    bench = Bench(tmp_path / "g")
    assert bench.init(1).state == "completed"
    assert bench.run().blocks == 50


def test_height_caps(bench: Bench) -> None:
    result = bench.run(maximum=10, width=4)
    assert result == RunResult("completed", None, 3, 10, False)
    limited = replace(evidence(bench.chain), max_heights_per_run=5)
    assert bench.run(evidence=limited).blocks == 5
    assert bench.height() == 16


@pytest.mark.parametrize(("width", "maximum"), [(0, 1), (2001, 1), (1, 0), (True, 1), (1, 100_001)])
def test_invalid_limits(width: object, maximum: object) -> None:
    with pytest.raises(ChainCheckError, match="invalid_run_limits"):
        RunLimits(width, maximum)


def test_never_reads_above_finalized_height(bench: Bench) -> None:
    ranges = []
    for name in ("blocks", "transactions"):
        reader = bench.chain.mongo()
        original = getattr(reader, name)
        setattr(reader, name, lambda low, high, f=original: (ranges.append(high), f(low, high))[1])
        with DataRoot(bench.path) as root:
            collect(root, bench.runtime(mongo=reader), RunLimits(), job_id=f"spy-{name}")
        bench.chain.finalize(bench.chain.final_height + 5)
    assert ranges == [50, 55]


def test_networks_are_isolated(tmp_path: Path) -> None:
    main = SimChain(MAINNET, epoch=1_615_853_185, finalized=40)
    bench = Bench(tmp_path / "d", SimChain(TESTNET), main)
    for network in (TESTNET, MAINNET):
        assert bench.init(network=network).state == "completed"
    assert bench.run(TESTNET).blocks == 49
    before = bench.snapshot(TESTNET)
    main.health["db"] = "down"
    assert bench.run(MAINNET) == RunResult("deferred", "node_unhealthy", 0, 0, False)
    main.health["db"] = "up"
    main.blocks[20]["block"]["size"] += 1
    assert bench.run(MAINNET).state == "blocked"
    assert bench.snapshot(TESTNET) == before
    # A blocked network does not stop the other one.
    assert bench.run(TESTNET).state == "completed"
    assert bench.run(MAINNET).code == "unresolved_blocked_job"


def test_swapped_sources_are_blocked(tmp_path: Path) -> None:
    main = SimChain(MAINNET, epoch=1_615_853_185)
    bench = Bench(tmp_path / "d", SimChain(TESTNET), main)
    bench.init(network=TESTNET)
    result = bench.run(TESTNET, mongo=main.mongo())
    assert (result.state, result.blocks) == ("blocked", 0)


def damage_missing(chain: SimChain) -> None:
    del chain.blocks[29]


def damage_count(chain: SimChain) -> None:
    chain.blocks[29]["meta"]["transactionsCount"] += 1


def damage_fee(chain: SimChain) -> None:
    chain.blocks[29]["meta"]["totalFee"] = Int64(1)


def damage_link(chain: SimChain) -> None:
    chain.blocks[29]["block"]["previousBlockHash"] = digest("x")


def damage_rest(chain: SimChain) -> None:
    chain.rest_hashes[30] = digest("x")


@pytest.mark.parametrize(
    "damage", [damage_missing, damage_count, damage_fee, damage_link, damage_rest]
)
def test_bad_chunk_stops_at_last_good_commit(bench: Bench, damage: Callable) -> None:
    clean = Bench(bench.path.parent / "clean")
    clean.init()
    clean.run(maximum=28)
    damage(bench.chain)
    result = bench.run(width=1 if damage is damage_rest else 7)
    assert result.state == "blocked"
    assert bench.height() == 29
    assert bench.snapshot() == clean.snapshot()
    assert bench.run().code == "unresolved_blocked_job"
    assert bench.height() == 29


def test_unblock_requires_reverification(bench: Bench) -> None:
    original = bench.chain.blocks[29]["meta"]["totalFee"]
    damage_fee(bench.chain)
    assert bench.run(width=7).state == "blocked"
    blocked = bench.job_rows()[-1]["job_id"]
    with DataRoot(bench.path) as root:
        root.jobs().unblock(blocked, reference="ticket", now=NOW)
    again = bench.run(width=7)
    assert (again.state, again.code) == ("blocked", "total_fee_mismatch")
    bench.chain.blocks[29]["meta"]["totalFee"] = original
    with DataRoot(bench.path) as root:
        root.jobs().unblock(bench.job_rows_locked(root)[-1], reference="ticket", now=NOW)
    assert bench.run().caught_up


def test_saved_history_conflict_is_not_repaired(bench: Bench) -> None:
    bench.run()
    before = bench.snapshot()
    chain = bench.chain
    chain.finalize(55)
    chain.blocks[49]["meta"]["hash"] = digest("rewritten")
    result = bench.run()
    assert (result.state, result.code) == ("blocked", "saved_anchor_hash_mismatch")
    assert bench.snapshot() == before
    assert bench.height() == 50


def test_finalization_regression_is_deferred(bench: Bench) -> None:
    bench.run()
    chain = bench.chain
    chain.final_height, chain.round = 40, (2, 9)
    chain.final_rounds.append(chain._round(40, 2, 9))
    result = bench.run()
    assert (result.state, result.code) == ("deferred", "finalization_regressed")
    assert bench.height() == 50
    chain.finalize(55)
    assert bench.run().blocks == 5


def test_observed_boundary_is_checked_even_before_collection(bench: Bench) -> None:
    """A finalized height seen by an earlier run is protected although not processed yet."""
    bench.run(maximum=3)
    bench.chain.finalize(56)
    bench.chain.blocks[49]["meta"]["hash"] = digest("rewritten")
    assert bench.run().code == "saved_anchor_hash_mismatch"


def test_chain_reset_needs_a_new_generation(bench: Bench) -> None:
    bench.run()
    before = bench.snapshot()
    cursor = bench.view(lambda _store, stream: stream.cursor)
    reset = SimChain(tag="reset")
    bench.chains = {reset.network: reset}
    result = bench.run()
    assert (result.state, result.code) == ("blocked", "registered_chain_mismatch")
    with DataRoot(bench.path) as root:
        root.jobs().unblock(bench.job_rows_locked(root)[-1], reference="ticket", now=NOW)
        updated = registered(reset, bench.registry)
        root.registry().save(updated, expected=bench.registry)
    assert bench.run().code == "coverage_start_required"
    with DataRoot(bench.path) as root:
        old = root.statistics(updated.generations[0])
        assert states(old, old.stream(definitions_digest())) == before
    assert bench.init().state == "completed"
    assert bench.run().blocks == 49
    current = bench.view(lambda _store, stream: stream.cursor)
    assert (current.height, current.block_hash != cursor.block_hash) == (50, True)


def test_mid_run_chain_change_is_not_committed(bench: Bench) -> None:
    chain = bench.chain
    calls = []

    def change(name: str) -> None:
        calls.append(name)
        if name == "transactions" and calls.count(name) == 3:
            chain.blocks[49]["meta"]["hash"] = digest("reorganized")

    chain.before_find = change
    result = bench.run(width=10)
    assert (result.state, result.commits) == ("blocked", 2)
    assert bench.height() == 21


def test_transient_failures_recover_within_run(bench: Bench) -> None:
    chain = bench.chain
    chain.fail_gets.append(httpx.Response(503))
    chain.fail_finds.append(AutoReconnect("x"))
    assert bench.run().caught_up
    assert 2.0 in bench.clock.sleeps


def test_persistent_outage_defers_and_resumes(bench: Bench) -> None:
    calls = []

    def fail(name: str) -> None:
        calls.append(name)
        if name == "transactions" and calls.count(name) >= 3:
            raise AutoReconnect("secret-value")

    bench.chain.before_find = fail
    result = bench.run(width=10)
    assert result == RunResult("deferred", "source_unavailable", 2, 20, False)
    assert calls.count("transactions") == 5
    bench.chain.before_find = None
    assert bench.run().blocks == 29
    assert "secret" not in str(bench.job_rows())


def test_budget_expiry_keeps_committed_chunks(bench: Bench) -> None:
    def slow(_name: str) -> None:
        bench.clock.now += 3

    bench.chain.before_find = slow
    result = bench.run(width=5, budget=bench.clock.budget(60))
    assert (result.state, result.code) == ("deferred", "run_budget_exhausted")
    assert 0 < result.blocks < 49
    assert bench.height() == 1 + result.blocks
    bench.chain.before_find = None
    assert bench.run().blocks == 49 - result.blocks


def test_guard_and_approval_are_checked_per_chunk(bench: Bench) -> None:
    calls = []

    def guard() -> None:
        calls.append(None)
        if len(calls) == 4:
            raise ResourceError("memory_guard", "deferred")

    result = bench.run(width=10, guard=guard)
    assert result == RunResult("deferred", "memory_guard", 2, 20, False)
    bench.now += timedelta(days=2)
    result = bench.run()
    assert (result.state, result.code) == ("deferred", "approval_not_valid_now")


def test_pause_between_chunks(bench: Bench) -> None:
    bench.run(width=10)
    assert bench.clock.sleeps == [0.1] * 4


@pytest.mark.parametrize("kill_at", [1, 3])
def test_killed_run_resumes_without_double_counting(bench: Bench, kill_at: int) -> None:
    whole = Bench(bench.path.parent / "whole")
    whole.init()
    whole.run()
    calls = []

    def kill(name: str) -> None:
        calls.append(name)
        if calls.count("transactions") == kill_at:
            os.kill(os.getpid(), signal.SIGKILL)

    child = os.fork()
    if child == 0:
        try:
            bench.chain.before_find = kill
            bench.run(width=10)
        finally:
            os._exit(1)
    assert os.WTERMSIG(os.waitpid(child, 0)[1]) == signal.SIGKILL
    bench.jobs += 1
    assert bench.height() == 1 + 10 * (kill_at - 1)
    assert bench.run(width=7).caught_up
    assert bench.snapshot() == whole.snapshot()
    assert [row["state"] for row in bench.job_rows()] == ["completed", "interrupted", "completed"]


def test_dense_chain_splits_and_agrees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    whole, parts = (Bench(tmp_path / name, SimChain(dense=40)) for name in "ab")
    whole.init()
    parts.init()
    whole.run()
    for module in ("acquisition", "mongo_reads"):
        monkeypatch.setattr(f"symbol_network_report.{module}.MAX_TX_ROWS", 100)
    result = parts.run()
    assert result.caught_up
    assert result.commits > 20
    assert parts.snapshot() == whole.snapshot()


def test_internal_errors_are_recorded(bench: Bench) -> None:
    def fail(_name: str) -> None:
        raise ZeroDivisionError("secret-value")

    bench.chain.before_find = fail
    with pytest.raises(ZeroDivisionError):
        bench.run()
    row = bench.job_rows()[-1]
    assert (row["state"], row["code"]) == ("failed", "internal_error")


def test_corrupted_storage_stops_before_any_source_read(bench: Bench) -> None:
    bench.run()
    with DataRoot(bench.path) as root:
        store = root.statistics(root.registry().load().active(TESTNET))
        store._db.execute("UPDATE hour_states SET digest = zeroblob(32)")
    bench.chain.finds.clear()
    bench.chain.gets.clear()
    result = bench.run()
    assert (result.state, result.code) == ("blocked", "intermediate_state_corrupted")
    assert bench.chain.finds == bench.chain.gets == []


def test_rest_conflict_is_a_chunk_error(bench: Bench) -> None:
    damage_rest(bench.chain)
    result = bench.run(width=29)
    assert result.code == "chunk_rest_mismatch"
    assert issubclass(ChunkError, ChainCheckError)
