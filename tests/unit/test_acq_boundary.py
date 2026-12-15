"""確定・暫定取得境界、縮小チャンクの引継ぎ、期間の時刻境界（P02-05）。"""

import pytest

from support.fake_chain import FakeChain
from symbol_network_report.acquisition.boundary import (
    BoundaryBlock,
    BoundaryError,
    ChunkProgress,
    RunBoundary,
    after_failure,
    after_success,
    boundary_block,
    evaluate_period,
    finalized_target,
    fix_boundary,
    next_chunk,
    provisional_target,
    start_progress,
)
from symbol_network_report.acquisition.rest import ChainInfo, Fetched
from symbol_network_report.acquisition.runtime import AcquisitionLimits
from symbol_network_report.core.identifiers import NetworkIdentifier, new_uuid
from symbol_network_report.core.quality import Completeness, Finality
from symbol_network_report.core.ranges import HeightRange

NET = NetworkIdentifier.TESTNET
GEN = b"\x11" * 32
LIMITS = AcquisitionLimits()


def boundary(h, f) -> RunBoundary:
    info = ChainInfo(h, f, b"\x22" * 32, 1, 1)
    return fix_boundary(NET, GEN, Fetched(info, 10, 20, 1))


def test_boundary_fixes_h_f_p():
    b = boundary(1000, 990)
    assert (b.height, b.finalized_height, b.provisional_ceiling, b.observed_at_ms) == (
        1000,
        990,
        995,
        20,
    )
    assert boundary(3, 1).provisional_ceiling == 0
    with pytest.raises(BoundaryError):
        boundary(10, 11)


def test_provisional_target_newest_first_and_overflow():
    target = provisional_target(boundary(5000, 990), 2000)
    assert target.target == HeightRange(2996, 4995)
    assert target.overflow == HeightRange(991, 2995)
    target = provisional_target(boundary(1000, 990), 2000)
    assert target.target == HeightRange(991, 995) and target.overflow is None
    # FがP以上なら暫定部分は空（ファイナライズ済みは確定系）
    assert provisional_target(boundary(1000, 998), 2000) == provisional_target(
        boundary(1000, 995), 2000
    )
    assert provisional_target(boundary(1000, 998), 2000).target is None


def test_finalized_target_oldest_first():
    b = boundary(10_000, 9000)
    assert finalized_target(b, 1, 4000) == HeightRange(1, 4000)
    assert finalized_target(b, 8000, 4000) == HeightRange(8000, 9000)
    assert finalized_target(b, 9001, 4000) is None


DEFAULT_PENDING = HeightRange(1, 1000)


def progress(pending=DEFAULT_PENDING, saved=None, finality=Finality.FINALIZED):
    return start_progress(GEN, "blocks", b"", finality, pending, new_uuid(), LIMITS, saved)


def test_shrink_halves_to_minimum_and_marks_deferred():
    p = progress()
    chunk = next_chunk(p)
    assert chunk == HeightRange(1, 500)
    run = new_uuid()
    widths = []
    for _ in range(5):
        p = after_failure(p, next_chunk(p), "timeout", run, LIMITS)
        widths.append(p.width)
    assert widths == [250, 125, 62, 50, 50]
    assert p.min_width_failed and p.reason == "timeout" and p.pending == HeightRange(1, 1000)


def test_remainder_smaller_than_minimum_keeps_width():
    p = progress(HeightRange(1, 30))
    p = after_failure(p, next_chunk(p), "row_limit_exceeded", new_uuid(), LIMITS)
    assert p.width == 30 and p.min_width_failed


def test_non_shrinkable_failure_keeps_width():
    p = progress()
    p = after_failure(p, next_chunk(p), "authentication_failed", new_uuid(), LIMITS)
    assert p.width == 500 and p.reason == "authentication_failed" and not p.min_width_failed


def test_success_removes_range_and_doubles_gradually():
    p = progress()
    run = new_uuid()
    p = after_failure(p, next_chunk(p), "byte_limit_exceeded", run, LIMITS)
    p = after_failure(p, next_chunk(p), "byte_limit_exceeded", run, LIMITS)
    assert p.width == 125
    p = after_success(p, next_chunk(p), run, LIMITS)
    assert p.pending == HeightRange(126, 1000) and p.width == 250 and p.reason is None
    p = after_success(p, next_chunk(p), run, LIMITS)
    assert p.pending == HeightRange(376, 1000) and p.width == 500
    p = after_success(p, next_chunk(p), run, LIMITS)
    assert p.width == 500
    assert after_success(p, next_chunk(p), run, LIMITS) is None


def test_saved_progress_restores_width_for_same_target_only():
    saved = after_failure(progress(), HeightRange(1, 500), "timeout", new_uuid(), LIMITS)
    resumed = progress(HeightRange(1, 1000), saved)
    assert resumed.width == 250 and resumed.reason == "timeout"
    # 次回runで初期幅へ自動復帰しない。上限変更で小さくなった場合はその幅
    smaller = AcquisitionLimits(chunk_size=100, min_chunk_size=50)
    resumed = start_progress(
        GEN, "blocks", b"", Finality.FINALIZED, HeightRange(1, 10), new_uuid(), smaller, saved
    )
    assert resumed.width == 100
    with pytest.raises(ValueError):
        progress(saved=saved, finality=Finality.PROVISIONAL)
    with pytest.raises(ValueError):
        start_progress(
            b"\x99" * 32,
            "blocks",
            b"",
            Finality.FINALIZED,
            HeightRange(1, 10),
            new_uuid(),
            LIMITS,
            saved,
        )


def test_progress_rejects_out_of_order_chunks():
    p = progress()
    with pytest.raises(ValueError):
        after_success(p, HeightRange(2, 10), new_uuid(), LIMITS)
    with pytest.raises(ValueError):
        ChunkProgress(GEN, "blocks", b"", Finality.REVOKED, HeightRange(1, 2), 1, None, new_uuid())


def blk(height, ts, prev=None, h=None):
    return BoundaryBlock(
        height,
        h or bytes([height]) * 32,
        ts,
        prev if prev is not None else bytes([height - 1]) * 32,
    )


def test_period_complete_and_empty():
    result = evaluate_period(
        100, 200, blk(4, 90), blk(5, 100), blk(9, 190), blk(10, 200), ceiling=20
    )
    assert result.heights == HeightRange(5, 9) and result.completeness is Completeness.COMPLETE
    # 空期間は前後の隣接が確認できた場合だけ正常な0件
    empty = evaluate_period(100, 200, blk(4, 90), blk(5, 250), blk(4, 90), blk(5, 250), ceiling=20)
    assert empty.heights is None and empty.completeness is Completeness.COMPLETE


def test_period_beyond_ceiling_or_tip_is_not_complete():
    result = evaluate_period(
        100, 200, blk(4, 90), blk(5, 100), blk(9, 190), blk(10, 200), ceiling=8
    )
    assert result.completeness is Completeness.PARTIAL and result.heights == HeightRange(5, 8)
    assert "awaiting_finalization" in result.codes
    result = evaluate_period(100, 200, blk(4, 90), blk(5, 100), blk(9, 190), None, ceiling=100)
    assert result.completeness is Completeness.GAP


def test_period_contradictions():
    result = evaluate_period(
        100, 200, blk(3, 90), blk(5, 100), blk(9, 190), blk(10, 200), ceiling=20
    )
    assert result.completeness is Completeness.MISMATCH
    assert "timestamp_order_mismatch" in result.codes
    result = evaluate_period(
        100, 200, blk(4, 90), blk(5, 100, prev=b"\x00" * 32), blk(9, 190), blk(10, 200), ceiling=20
    )
    assert "block_link_mismatch" in result.codes


def test_period_before_generation_start():
    result = evaluate_period(0, 200, None, blk(1, 0), blk(9, 190), blk(10, 200), ceiling=20)
    assert result.generation_start and result.heights == HeightRange(1, 9)
    assert result.completeness is Completeness.COMPLETE
    result = evaluate_period(0, 200, None, blk(3, 50), blk(9, 190), blk(10, 200), ceiling=20)
    assert result.completeness is Completeness.GAP


def test_boundary_block_from_mongo_rows():
    chain = FakeChain()
    block = boundary_block([chain.blocks[4]], NET)
    assert block.height == 4 and block.previous_block_hash == chain.hash(3)
    assert boundary_block([], NET) is None


def test_provisional_diff_by_height():
    from symbol_network_report.acquisition.boundary import StoredProvisional, compare_provisional

    chain = FakeChain()
    b = boundary(30, 20)  # P=25
    rows = [chain.blocks[h] for h in (21, 22, 23, 24)] + [chain.blocks[24]]
    stored = {
        18: StoredProvisional(chain.hash(18), True),
        21: StoredProvisional(chain.hash(21), True),
        22: StoredProvisional(b"\x01" * 32, True),
        23: StoredProvisional(chain.hash(23), False),
        27: StoredProvisional(b"\x02" * 32, True),
    }
    diff = compare_provisional(b, HeightRange(21, 25), stored, rows)
    assert diff.unchanged == (21,)
    assert diff.changed == (22,)
    assert diff.refetch == (HeightRange(22, 23),)
    assert diff.source_missing == (24, 25)  # 重複・欠損は取消を確定しない
    assert diff.beyond_ceiling == (27,) and diff.now_finalized == (18,)
    with pytest.raises(ValueError):
        compare_provisional(b, HeightRange(20, 25), stored, rows)
