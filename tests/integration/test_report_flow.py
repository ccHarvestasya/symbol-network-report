"""模擬チェーン＋実SQLiteでの基本統計の取得・計算・保存・改訂（Phase 03完了条件）。"""

from dataclasses import replace

import pytest

from support.fake_chain import EPOCH_ADJUSTMENT, FakeChain
from support.report_flow import LIMITS, prepare, settings_candidate, start
from symbol_network_report.acquisition.boundary import ChunkProgress, after_success
from symbol_network_report.core.quality import Completeness, Finality, NetworkIdentifier
from symbol_network_report.core.ranges import HeightRange
from symbol_network_report.operations import aggregation
from symbol_network_report.operations.adoption import (
    adopt_chunk,
    recompute_pending,
    record_attempt,
    save_shrunk_progress,
)
from symbol_network_report.operations.aggregation import (
    read_base_window,
    read_standard_metric,
)
from symbol_network_report.statistics.metrics import ACC_BLOCK
from symbol_network_report.storage.chain import adopt_settings_range, save_settings_candidate
from symbol_network_report.storage.errors import AdoptionConflict
from symbol_network_report.storage.progress import (
    current_coverage,
    list_pending,
    load_cursor,
    load_progress,
    register_pending,
)
from symbol_network_report.storage.transaction import write_transaction

ORIGIN = EPOCH_ADJUSTMENT * 1000
FIRST = ORIGIN // 1_800_000 * 1_800_000  # 高1..44を含む30分窓
BLOCK_COUNT = "block.count"


def ts(height: int) -> int:
    return ORIGIN + height * 30_000


def snapshot(connection) -> dict[str, object]:
    tables = (
        "block_revisions",
        "block_heads",
        "transactions",
        "coverage_intervals",
        "collection_cursors",
        "chunk_progress",
        "aggregate_revisions",
        "aggregate_heads",
        "pending_recomputations",
    )
    state: dict[str, object] = {
        table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
        for table in tables
    }
    state["data_revision"] = connection.execute(
        "SELECT data_revision FROM reference_state"
    ).fetchone()
    return state


def metric(connection, flow, metric_id, finality, start=FIRST):
    return read_standard_metric(connection, flow.generation_id, metric_id, finality, start)


@pytest.fixture
def chain():
    return FakeChain()


@pytest.fixture
def flow(writer, chain):
    return start(writer, chain, prepare(writer, chain))


def test_finalized_and_provisional_series_are_separate(writer, flow):
    flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    flow.adopt(HeightRange(21, 25), Finality.PROVISIONAL)
    finalized = metric(writer, flow, BLOCK_COUNT, Finality.FINALIZED)
    provisional = metric(writer, flow, BLOCK_COUNT, Finality.PROVISIONAL)
    assert finalized.value == 20 and provisional.value == 25  # 同一高を二重計上しない
    # 直後のブロックが未確定なので後半の基礎窓は待機中（部分）。
    assert finalized.completeness is Completeness.PARTIAL
    assert "awaiting_finalization" in finalized.codes
    assert not finalized.pending
    assert metric(writer, flow, "block.interval_mean", Finality.FINALIZED).value == 30_000
    # 高1(Nemesis)は間隔の適用外、19個の間隔はすべて30秒。
    assert metric(writer, flow, "block.interval_median", Finality.FINALIZED).value == 30_000
    assert metric(writer, flow, "difficulty.max", Finality.FINALIZED).value == 2**64 - 5
    total = metric(writer, flow, "difficulty.mean", Finality.FINALIZED).value
    assert total * 20 == 2**64 - 5 + 19 * 10**14  # 64bit超の正確な合計
    # 偶数高のTransfer(10件)と3の倍数高のAggregate(6件)。
    assert metric(writer, flow, "transaction.top_level_count", Finality.FINALIZED).value == 16
    assert metric(writer, flow, "transaction.embedded_count", Finality.FINALIZED).value == 12
    assert metric(writer, flow, "transaction.transfer_count", Finality.FINALIZED).value == {
        "top_level": 10,
        "embedded": 6,
        "total": 16,
    }
    # 暫定headは確定系列に入らない。
    assert metric(writer, flow, "transaction.top_level_count", Finality.PROVISIONAL).value == 20


def test_rerun_does_not_add_revisions(writer, flow, chain):
    flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    flow.adopt(HeightRange(21, 25), Finality.PROVISIONAL)
    before = snapshot(writer)
    again = flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    assert again.changes == () and again.windows == {}
    rerun = start(writer, chain)
    rerun.adopt(HeightRange(1, 20), Finality.FINALIZED)
    rerun.adopt(HeightRange(21, 25), Finality.PROVISIONAL)
    after = snapshot(writer)
    for table in ("block_revisions", "aggregate_revisions", "transactions"):
        assert after[table] == before[table], table


def test_recompute_of_window_with_empty_bins_is_unchanged(writer, flow):
    # 高1だけの基礎窓は生成間隔が適用外で、値別度数 `intervals` が空になる。
    flow.adopt(HeightRange(1, 1), Finality.FINALIZED)
    stored = read_base_window(writer, flow.generation_id, ACC_BLOCK, Finality.FINALIZED, FIRST)
    blocks = stored.value
    assert blocks.block_count == 1 and blocks.intervals == {}
    before = snapshot(writer)["aggregate_revisions"]
    with write_transaction(writer):
        register_pending(
            writer,
            flow.generation_id,
            "base_window",
            {"start_ms": FIRST, "finality": "finalized"},
            flow.context.run_id,
            "test",
            1,
        )
    assert recompute_pending(writer, flow.context, flow.clock.utc_ms(), 10) == 1
    assert not list_pending(writer, flow.generation_id)
    assert snapshot(writer)["aggregate_revisions"] == before


def test_interval_within_period_mean_is_null_for_incomplete_period(writer, flow):
    flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    stored = metric(writer, flow, "block.interval_within_period_mean", Finality.FINALIZED)
    assert stored.completeness is Completeness.PARTIAL and stored.value is None


def test_failure_in_transaction_rolls_back_everything(writer, flow, monkeypatch):
    flow.adopt(HeightRange(1, 10), Finality.FINALIZED)
    before = snapshot(writer)

    def broken(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr("symbol_network_report.operations.adoption.bump_data_revision", broken)
    with pytest.raises(RuntimeError):
        flow.adopt(HeightRange(11, 20), Finality.FINALIZED)
    assert snapshot(writer) == before


def test_not_adoptable_result_is_recorded_separately(writer, flow, chain):
    flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    tampered = dict(chain.blocks[15]["meta"])
    tampered["hash"] = b"\x05" * 32
    chain.blocks[15]["meta"] = tampered
    rerun = start(writer, chain)
    result = rerun.acquire(HeightRange(11, 20), Finality.FINALIZED)
    assert not result.adoptable
    before = snapshot(writer)
    with pytest.raises(AdoptionConflict):
        adopt_chunk(writer, rerun.context, result, rerun.clock.utc_ms())
    assert snapshot(writer) == before
    record_attempt(writer, result, rerun.clock.utc_ms())
    assert writer.execute("SELECT count(*) FROM acquisition_attempts").fetchone()[0] == 1


def test_coverage_and_cursor_do_not_cross_gaps(writer, flow):
    flow.adopt(HeightRange(1, 8), Finality.FINALIZED)
    flow.adopt(HeightRange(13, 20), Finality.FINALIZED)
    cursor = load_cursor(writer, flow.generation_id, "blocks")
    assert (cursor.origin_height, cursor.contiguous_height) == (1, 8)
    segments = current_coverage(writer, flow.generation_id, "blocks", Finality.FINALIZED)
    # 欠損越しの区間の先頭(13)は前の高が未取得のため接続未確認。
    assert [(s.start, s.end, s.completeness) for s in segments] == [
        (1, 8, "complete"),
        (13, 13, "unverified"),
        (14, 20, "complete"),
    ]
    # 欠損(9..12)を含む窓は欠損で、0にしない。
    gap = metric(writer, flow, BLOCK_COUNT, Finality.FINALIZED)
    assert gap.value == 16 and gap.completeness is Completeness.GAP
    flow.adopt(HeightRange(9, 12), Finality.FINALIZED)
    cursor = load_cursor(writer, flow.generation_id, "blocks")
    assert cursor.contiguous_height == 20 and cursor.anchor_hash == flow.chain.hash(20)
    segments = current_coverage(writer, flow.generation_id, "blocks", Finality.FINALIZED)
    assert {s.completeness for s in segments} == {"complete"}
    segments = current_coverage(writer, flow.generation_id, "transactions", Finality.FINALIZED)
    assert [(s.start, s.end, s.completeness) for s in segments] == [(1, 20, "complete")]
    healed = metric(writer, flow, BLOCK_COUNT, Finality.FINALIZED)
    assert healed.value == 20 and healed.completeness is Completeness.PARTIAL


def test_finalization_replaces_provisional_heads(writer, chain):
    flow = start(writer, chain, prepare(writer, chain))
    flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    flow.adopt(HeightRange(21, 25), Finality.PROVISIONAL)
    later = FakeChain(finalized=25)
    rerun = start(writer, later)
    rerun.adopt(HeightRange(21, 25), Finality.FINALIZED)
    heads = writer.execute(
        "SELECT finality, count(*) FROM block_heads WHERE height BETWEEN 21 AND 25 GROUP BY finality"
    ).fetchall()
    assert heads == [("finalized", 5)]
    assert not current_coverage(writer, flow.generation_id, "blocks", Finality.PROVISIONAL)
    assert metric(writer, rerun, BLOCK_COUNT, Finality.FINALIZED).value == 25
    # 暫定系列はF=25の境界で確定headから再構成され、二重計上しない。
    assert metric(writer, rerun, BLOCK_COUNT, Finality.PROVISIONAL).value == 25


def test_provisional_cannot_overwrite_finalized(writer, flow):
    flow.adopt(HeightRange(1, 20), Finality.FINALIZED)
    result = flow.acquire(HeightRange(21, 25), Finality.PROVISIONAL)
    records = result.records
    assert records is not None
    # 確定済みの高さを暫定として採用しようとすると拒否する。
    shifted = replace(result, requested_range=HeightRange(16, 25))
    shifted_records = replace(
        records,
        blocks=tuple(replace(b, height=b.height - 5) for b in records.blocks),
    )
    before = snapshot(writer)
    with pytest.raises(AdoptionConflict):
        adopt_chunk(writer, flow.context, replace(shifted, records=shifted_records), 1)
    assert snapshot(writer) == before


def test_unknown_epoch_registers_time_unassigned_pending(writer, chain):
    candidate = settings_candidate(chain, epoch_adjustment_seconds=None)
    flow = start(writer, chain, prepare(writer, chain, settings=candidate))
    adoption = flow.adopt(HeightRange(1, 10), Finality.FINALIZED, epoch=None)
    assert adoption.windows == {}
    assert adoption.unassigned_heights == (HeightRange(1, 10),)
    pending = list_pending(writer, flow.generation_id, "window_assignment")
    # 対象は正準JSON（整数は10進文字列）で保存する。
    assert [(p.target["start_height"], p.target["end_height"], p.reason) for p in pending] == [
        ("1", "10", "time_unassigned")
    ]
    # 原時刻・高さ・hashは保持する。
    stored = writer.execute(
        "SELECT count(*) FROM block_revisions WHERE timestamp_ms IS NOT NULL "
        "AND timestamp_utc_ms IS NULL"
    ).fetchone()[0]
    assert stored == 10


def test_epoch_mismatch_is_rejected(writer, chain):
    flow = start(writer, chain, prepare(writer, chain))
    result = flow.acquire(HeightRange(1, 5), Finality.FINALIZED, epoch=EPOCH_ADJUSTMENT + 1)
    before = snapshot(writer)
    with pytest.raises(AdoptionConflict, match="settings_mismatch"):
        adopt_chunk(writer, flow.context, result, 1)
    assert snapshot(writer) == before


def test_window_limit_defers_and_pending_recompute_heals(writer, flow):
    adoption = flow.adopt(HeightRange(1, 20), Finality.FINALIZED, window_limit=1)
    assert adoption.pending_windows
    stale = metric(writer, flow, BLOCK_COUNT, Finality.FINALIZED)
    assert stale is None or stale.pending
    assert recompute_pending(writer, flow.context, flow.clock.utc_ms(), 10) == len(
        adoption.pending_windows
    )
    assert not list_pending(writer, flow.generation_id, "base_window")
    assert not list_pending(writer, flow.generation_id, "metric_period")
    healed = metric(writer, flow, BLOCK_COUNT, Finality.FINALIZED)
    assert healed.value == 20 and not healed.pending


def test_shrunk_progress_is_saved_and_cleared(writer, flow):
    progress = ChunkProgress(
        generation_id=flow.generation_id,
        data_kind="blocks",
        scope_key=b"\x01" * 32,
        finality=Finality.FINALIZED,
        pending=HeightRange(1, 20),
        width=10,
        reason="timeout",
        updated_run_id=flow.context.run_id,
    )
    save_shrunk_progress(writer, progress)
    restored = load_progress(writer, flow.generation_id, "blocks", Finality.FINALIZED, b"\x01" * 32)
    assert restored == progress
    result = flow.acquire(HeightRange(1, 10), Finality.FINALIZED)
    remaining = after_success(progress, HeightRange(1, 10), flow.context.run_id, LIMITS)
    adopt_chunk(writer, flow.context, result, 1, progress=(progress, remaining))
    restored = load_progress(writer, flow.generation_id, "blocks", Finality.FINALIZED, b"\x01" * 32)
    assert restored == remaining and restored.pending == HeightRange(11, 20)
    result = flow.acquire(HeightRange(11, 20), Finality.FINALIZED)
    adopt_chunk(writer, flow.context, result, 1, progress=(remaining, None))
    assert (
        load_progress(writer, flow.generation_id, "blocks", Finality.FINALIZED, b"\x01" * 32)
        is None
    )


def test_other_generation_or_network_result_is_rejected(writer, chain):
    flow = start(writer, chain, prepare(writer, chain))
    result = flow.acquire(HeightRange(1, 5), Finality.FINALIZED)
    with pytest.raises(AdoptionConflict, match="generation_mismatch"):
        adopt_chunk(writer, flow.context, replace(result, generation_id=b"\x01" * 32), 1)
    # 別networkの結果を登録済み世代・実行へ混在させない。
    with pytest.raises(AdoptionConflict, match="run_mismatch"):
        adopt_chunk(writer, flow.context, replace(result, network=NetworkIdentifier.MAINNET), 1)
    assert writer.execute("SELECT count(*) FROM block_heads").fetchone()[0] == 0


def test_settings_ranges_do_not_overlap(writer, chain):
    prepare(writer, chain)
    with write_transaction(writer):
        version = save_settings_candidate(
            writer, settings_candidate(chain, max_transactions_per_block=7)
        )
        with pytest.raises(AdoptionConflict, match="settings_range_overlap"):
            adopt_settings_range(
                writer,
                chain.identity.generation_id,
                version,
                5,
                10,
                {"source": "test", "items": {"max_transactions_per_block": "test"}},
                1,
                run_id=writer.execute("SELECT run_id FROM collection_runs LIMIT 1").fetchone()[0],
            )


def test_definitions_are_registered(writer, flow):
    flow.adopt(HeightRange(1, 5), Finality.FINALIZED)
    count = writer.execute("SELECT count(*) FROM metric_definitions").fetchone()[0]
    assert count == len(aggregation.METRICS)
