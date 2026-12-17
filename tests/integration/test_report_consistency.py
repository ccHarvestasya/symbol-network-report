"""固定境界・設定の適用根拠・進捗・再計算待ち・書込み境界の整合の試験。

取得元は模擬チェーン、保存先は一時ディレクトリの実SQLite。30分窓FIRSTは高1..44、次の窓SECONDは
高45..104、その次のTHIRDは高105..164を含む（生成間隔30秒）。
"""

from dataclasses import replace

import pytest
from bson import Int64

from support.fake_chain import EPOCH_ADJUSTMENT, FakeChain
from support.report_flow import LIMITS, prepare, settings_candidate, start
from symbol_network_report.acquisition.boundary import (
    ChunkProgress,
    after_success,
    next_chunk,
    start_progress,
)
from symbol_network_report.acquisition.identity import SettingsCheck
from symbol_network_report.core.identifiers import new_uuid
from symbol_network_report.core.quality import (
    Acquisition,
    Completeness,
    Disposition,
    Finality,
    IdentityStatus,
)
from symbol_network_report.core.ranges import HeightRange
from symbol_network_report.operations import adoption as adoption_module
from symbol_network_report.operations import aggregation
from symbol_network_report.operations.adoption import (
    adopt_chunk,
    recompute_pending,
    save_shrunk_progress,
)
from symbol_network_report.operations.aggregation import read_base_window, read_standard_metric
from symbol_network_report.statistics.metrics import ACC_BLOCK, ACC_FEE
from symbol_network_report.storage.chain import (
    adopt_settings_range,
    begin_run,
    latest_settings_check_success,
    record_settings_check,
    save_settings_candidate,
    settings_at,
)
from symbol_network_report.storage.codec import load_json
from symbol_network_report.storage.errors import AdoptionConflict
from symbol_network_report.storage.progress import current_coverage, list_pending, load_progress
from symbol_network_report.storage.transaction import write_transaction

FINALIZED, PROVISIONAL = Finality.FINALIZED, Finality.PROVISIONAL
HALF_HOUR = 1_800_000
FIRST = EPOCH_ADJUSTMENT * 1000 // HALF_HOUR * HALF_HOUR
SECOND, THIRD = FIRST + HALF_HOUR, FIRST + 2 * HALF_HOUR
FEE_IDS = ("fee.total", "fee.transaction_paid_total", "fee.transaction_mean")
STATE_TABLES = (
    "block_revisions",
    "block_heads",
    "transactions",
    "coverage_intervals",
    "collection_cursors",
    "chunk_progress",
    "aggregate_revisions",
    "aggregate_heads",
    "pending_recomputations",
    "reference_state",
)


@pytest.fixture
def chain():
    return FakeChain(height=120, finalized=110)


def begin(writer, chain, **kwargs):
    return start(writer, chain, prepare(writer, chain, **kwargs))


def metric(writer, flow, metric_id, finality=FINALIZED, start_ms=FIRST):
    return read_standard_metric(writer, flow.generation_id, metric_id, finality, start_ms)


def states(writer, flow, *metric_ids, finality=FINALIZED):
    return {metric(writer, flow, name, finality).completeness for name in metric_ids}


def base(writer, flow, accumulator=ACC_BLOCK, finality=FINALIZED, start_ms=FIRST):
    return read_base_window(writer, flow.generation_id, accumulator, finality, start_ms)


def base_heights(writer, flow, start_ms, finality=PROVISIONAL):
    """30分窓を構成する2つの15分窓の入力高の範囲。"""
    result = []
    for half in (start_ms, start_ms + HALF_HOUR // 2):
        stored = base(writer, flow, finality=finality, start_ms=half)
        result.append(None if stored is None else stored[0].coverage["heights"])
    return result


def top_level(chain, height):
    return next(
        t
        for t in chain.transactions
        if int(t["meta"]["height"]) == height and "aggregateId" not in t["meta"]
    )


def snapshot(writer):
    return {
        table: writer.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
        for table in STATE_TABLES
    }


def revision_count(writer, table="block_revisions"):
    return writer.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


# ---- 暫定統計の固定境界 -------------------------------------------------------------------


def test_provisional_series_excludes_finalized_heights_above_ceiling(writer):
    chain = FakeChain(height=62, finalized=60)  # P=57 < F=60
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert metric(writer, flow, "block.count", FINALIZED, SECOND).value == 16
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 13
    assert base_heights(writer, flow, SECOND)[0] == ["45", "57"]


def test_provisional_series_follows_advancing_ceiling_without_head_change(writer):
    """Pの上昇で確定済みの高が新たに範囲へ入る場合も、影響する窓を再計算する。"""
    flow = begin(writer, FakeChain(height=62, finalized=60))
    flow.adopt(HeightRange(1, 60), FINALIZED)
    later = start(writer, FakeChain(height=70, finalized=60))  # P=65
    adoption = later.adopt(HeightRange(1, 20), FINALIZED)
    assert adoption.changes == ()
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 16


def retreat(writer):
    """P=95まで採用した後、P=60の実行を開始する。"""
    flow = begin(writer, FakeChain(height=100, finalized=20))
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 95), PROVISIONAL)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 51
    return flow, start(writer, FakeChain(height=65, finalized=20))


def test_provisional_series_drops_heights_above_retreated_ceiling(writer):
    flow, later = retreat(writer)
    revisions = revision_count(writer)
    adoption = later.adopt(HeightRange(21, 60), PROVISIONAL)
    assert adoption.changes == ()  # 範囲内の内容は同じでも、範囲外になった高を除く
    count = metric(writer, flow, "block.count", PROVISIONAL, SECOND)
    assert (count.value, count.pending) == (16, False)
    assert base_heights(writer, flow, SECOND) == [["45", "60"], None]
    # 確定系列には影響せず、旧改訂は履歴に残る。
    assert metric(writer, flow, "block.count").value == 20
    assert revision_count(writer) == revisions
    covered = current_coverage(writer, flow.generation_id, "blocks", PROVISIONAL)
    assert max(segment.end for segment in covered) == 60


def test_heights_above_retreated_ceiling_wait_for_reconfirmation(writer):
    """範囲外になった暫定高は、Pが戻っただけでは復帰せず、再取得で復帰する。"""
    flow, later = retreat(writer)
    later.adopt(HeightRange(21, 60), PROVISIONAL)
    revisions = revision_count(writer)
    again = start(writer, FakeChain(height=100, finalized=20))
    again.adopt(HeightRange(21, 60), PROVISIONAL)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 16
    again.adopt(HeightRange(61, 95), PROVISIONAL)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 51
    assert revision_count(writer) == revisions  # 同じ内容の再確認で改訂を増やさない


def test_window_left_without_inputs_is_not_current_normal_value(writer):
    flow = begin(writer, FakeChain(height=200, finalized=20))
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 195), PROVISIONAL)
    assert metric(writer, flow, "block.count", PROVISIONAL, THIRD).value == 60
    later = start(writer, FakeChain(height=65, finalized=20))
    later.adopt(HeightRange(21, 60), PROVISIONAL)
    count = metric(writer, flow, "block.count", PROVISIONAL, THIRD)
    assert count.value is None and count.completeness is not Completeness.COMPLETE


def test_advancing_finalization_excludes_unconfirmed_provisional_heights(writer):
    flow = begin(writer, FakeChain(height=70, finalized=20))
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 65), PROVISIONAL)
    later = start(writer, FakeChain(height=70, finalized=60))
    later.adopt(HeightRange(21, 40), FINALIZED)
    # 41..60はF以下なので暫定headでは補わない（確定系で独立して取得する）。61..65は暫定部分。
    first = metric(writer, flow, "block.count", PROVISIONAL, FIRST)
    assert (first.value, first.pending) == (40, False)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).pending  # 61..65が未照合
    later.adopt(HeightRange(61, 65), PROVISIONAL)
    second = metric(writer, flow, "block.count", PROVISIONAL, SECOND)
    assert (second.value, second.pending) == (5, False)


def test_retreated_windows_over_budget_are_pending_and_healed(writer):
    flow, later = retreat(writer)
    adoption = later.adopt(HeightRange(21, 60), PROVISIONAL, window_limit=0)
    assert adoption.pending_windows
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).pending
    while recompute_pending(writer, later.context, later.clock.utc_ms(), 1):
        pass
    count = metric(writer, flow, "block.count", PROVISIONAL, SECOND)
    assert (count.value, count.pending) == (16, False)
    assert list_pending(writer, flow.generation_id) == []


def test_recompute_pending_applies_changed_boundary(writer):
    """取得する範囲がない実行でも、固定境界の変化を暫定系列へ反映できる。"""
    flow, later = retreat(writer)
    recompute_pending(writer, later.context, later.clock.utc_ms(), 100)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).pending  # 残る暫定は未照合
    confirmed = {height: later.chain.hash(height) for height in range(21, 61)}
    recompute_pending(writer, later.context, 1, 100, confirmed=confirmed)
    count = metric(writer, flow, "block.count", PROVISIONAL, SECOND)
    assert (count.value, count.pending) == (16, False)


def forked(height, finalized, at):
    """高 `at` から別のブロックに分岐したチェーン。"""
    chain = FakeChain(height=height, finalized=finalized)
    for h in range(at, height + 1):
        chain.blocks[h]["meta"]["hash"] = type(chain.hash(h))(bytes([h]) * 32)
        if h > at:
            chain.blocks[h]["block"]["previousBlockHash"] = chain.hash(h - 1)
    return chain


def provisional_windows(writer, flow):
    """FIRSTの15分窓2つと30分窓の、暫定系列の再計算待ち。"""
    halves = (FIRST, FIRST + HALF_HOUR // 2)
    return (
        *(base(writer, flow, finality=PROVISIONAL, start_ms=half).pending for half in halves),
        metric(writer, flow, "block.count", PROVISIONAL).pending,
    )


def provisional_flow(writer):
    flow = begin(writer, FakeChain(height=70, finalized=20))
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 65), PROVISIONAL)
    assert provisional_windows(writer, flow) == (False, False, False)
    return flow


def test_provisional_values_of_another_run_are_not_mixed(writer):
    """別の実行の暫定値は、この実行で照合するまで、確定値と合成した現行値にしない。"""
    flow = provisional_flow(writer)
    later = start(writer, forked(70, 25, at=30))
    later.adopt(HeightRange(21, 25), FINALIZED)
    # 高1..14の窓は確定値だけなので影響しない。高15..44の窓は未照合の26..44に依存する。
    assert provisional_windows(writer, flow) == (False, True, True)
    finalized = metric(writer, flow, "block.count")
    assert (finalized.value, finalized.pending) == (25, False)
    # 一部だけ照合しても、残りに依存する窓は使えない。
    later.adopt(HeightRange(26, 40), PROVISIONAL)
    assert provisional_windows(writer, flow) == (False, True, True)
    later.adopt(HeightRange(41, 65), PROVISIONAL)
    assert provisional_windows(writer, flow) == (False, False, False)
    assert metric(writer, flow, "block.count", PROVISIONAL).value == 44
    stored = base(writer, flow, finality=PROVISIONAL, start_ms=FIRST + HALF_HOUR // 2)
    assert stored.head.coverage["following"][1] == bytes([45]).hex() * 32
    assert list_pending(writer, flow.generation_id) == []


def test_unverified_boundary_block_makes_window_pending(writer):
    """窓の外でも、境界の根拠にする直後の高が未照合なら、その窓は使わない。"""
    flow = provisional_flow(writer)
    later = start(writer, FakeChain(height=70, finalized=20))
    later.adopt(HeightRange(21, 44), PROVISIONAL)
    assert provisional_windows(writer, flow) == (False, True, True)
    later.adopt(HeightRange(45, 45), PROVISIONAL)
    assert provisional_windows(writer, flow) == (False, False, False)


def reversed_chain(finalized=20):
    """確定20の時刻が後の窓（THIRD）にあり、21以降の時刻が19の直後に戻るチェーン。"""
    chain = FakeChain(height=40, finalized=finalized)
    earlier = int(chain.blocks[19]["block"]["timestamp"])
    chain.blocks[20]["block"]["timestamp"] = Int64(2 * HALF_HOUR + 60_000)
    for height in range(21, 41):
        chain.blocks[height]["block"]["timestamp"] = Int64(earlier + (height - 20) * 100)
    return chain


def test_unverified_block_is_found_when_time_order_is_reversed(writer):
    """空の窓の直前が暫定22、直後が確定20でも、未照合の22を根拠に使わない。"""
    chain = reversed_chain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 22), PROVISIONAL)
    empty = (SECOND, SECOND + HALF_HOUR // 2)
    for half in empty:
        coverage = base(writer, flow, finality=PROVISIONAL, start_ms=half).head.coverage
        assert (coverage["previous"][0], coverage["following"][0]) == ("22", "20")
    later = start(writer, chain)
    later.adopt(HeightRange(1, 20), FINALIZED)
    assert all(base(writer, flow, finality=PROVISIONAL, start_ms=half).pending for half in empty)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).pending
    while recompute_pending(writer, later.context, 1, 100):
        pass
    assert all(base(writer, flow, finality=PROVISIONAL, start_ms=half).pending for half in empty)
    later.adopt(HeightRange(21, 22), PROVISIONAL)
    assert list_pending(writer, flow.generation_id) == []


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_reversed_time_order_is_never_complete(writer, finality):
    """時刻順が逆転した高を含む窓・逆転した高に挟まれた窓は、照合済みでも完全としない。"""
    flow = begin(writer, reversed_chain(22 if finality is FINALIZED else 20))
    if finality is FINALIZED:
        flow.adopt(HeightRange(1, 22), FINALIZED)
    else:
        flow.adopt(HeightRange(1, 20), FINALIZED)
        flow.adopt(HeightRange(21, 35), PROVISIONAL)
    assert list_pending(writer, flow.generation_id) == []
    halves = [FIRST + HALF_HOUR // 2, SECOND, SECOND + HALF_HOUR // 2, THIRD]
    stored = [base(writer, flow, finality=finality, start_ms=half) for half in halves]
    assert all(item.head.completeness is not Completeness.COMPLETE for item in stored)
    for period in (FIRST, SECOND, THIRD):
        for name in ("block.count", "transaction.total_count", "fee.total"):
            value = metric(writer, flow, name, finality, period)
            assert value.completeness is not Completeness.COMPLETE, (name, period)


def test_empty_windows_follow_new_heights_when_time_order_is_reversed(writer):
    """時刻で隣り合う高が替わった空の窓も、高さの順によらず計算し直す。"""
    flow = begin(writer, reversed_chain())
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 22), PROVISIONAL)
    flow.adopt(HeightRange(23, 24), PROVISIONAL)
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        stored = base(writer, flow, finality=PROVISIONAL, start_ms=half)
        assert stored.head.coverage["previous"][0] == "24"


def distant_chain(finalized, height=30):
    """高23と高18の時刻が空の30分窓SECONDを挟み、間の高19〜22の時刻がさらに後（THIRDの次）にあるチェーン。"""
    chain = FakeChain(height=height, finalized=finalized)
    for number in range(18, height + 1):
        offset = 2 * HALF_HOUR if number == 18 else 3 * HALF_HOUR
        timestamp = 22 * 30_000 if number == 23 else offset + number * 1000
        chain.blocks[number]["block"]["timestamp"] = Int64(timestamp)
    return chain


def distant_windows(writer, flow, finality):
    """空の2つの15分窓と30分統計が、時刻不明の高を理由に持つか、再計算待ちか。"""
    halves = [
        base(writer, flow, finality=finality, start_ms=start)
        for start in (SECOND, SECOND + HALF_HOUR // 2)
    ]
    for half in halves:
        coverage = half.head.coverage
        assert (coverage["previous"][0], coverage["following"][0]) == ("23", "18")
    period = metric(writer, flow, "block.count", finality, SECOND)
    assert all(item.head.completeness is not Completeness.COMPLETE for item in halves)
    assert period.completeness is not Completeness.COMPLETE
    return (
        [
            "time_unassigned" in codes
            for codes in (*(half.head.coverage["codes"] for half in halves), period.codes)
        ],
        [item.pending for item in (*halves, period)],
    )


@pytest.mark.parametrize("limit", [None, 0])
@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_distant_empty_windows_follow_assigned_time(writer, finality, limit):
    """時刻が不明だった高の時刻を補完したら、その高を確認範囲に含む離れた空の窓も更新する。"""
    chain = distant_chain(30 if finality is FINALIZED else 17)
    block = chain.blocks[21]["block"]
    original, block["timestamp"] = block["timestamp"], Int64(-1)
    flow = begin(writer, chain)
    if finality is PROVISIONAL:
        flow.adopt(HeightRange(1, 17), FINALIZED)
    flow.adopt(HeightRange(1 if finality is FINALIZED else 18, 25), finality)
    assert distant_windows(writer, flow, finality) == ([True] * 3, [False] * 3)
    block["timestamp"] = original
    flow.adopt(HeightRange(21, 21), finality, window_limit=limit)
    if limit == 0:
        assert distant_windows(writer, flow, finality)[1] == [True] * 3
        while recompute_pending(writer, flow.context, 1, 100):
            pass
    assert distant_windows(writer, flow, finality) == ([False] * 3, [False] * 3)


def test_distant_empty_windows_follow_new_height_without_time(writer):
    """時刻が不明な高を新たに採用したときも、離れた空の窓へ反映する。"""
    chain = distant_chain(30)
    chain.blocks[21]["block"]["timestamp"] = Int64(-1)
    flow = begin(writer, chain)
    for chunk in (HeightRange(1, 17), HeightRange(22, 25), HeightRange(18, 20)):
        flow.adopt(chunk, FINALIZED)
    assert distant_windows(writer, flow, FINALIZED) == ([False] * 3, [False] * 3)
    flow.adopt(HeightRange(21, 21), FINALIZED)
    assert distant_windows(writer, flow, FINALIZED) == ([True] * 3, [False] * 3)


def chain_with_minutes(minutes, finalized=30):
    """`minutes` の高はその分数（チェーンのepochから）、それ以外は通常の時刻を持つチェーン。

    epochはFIRSTの開始の約7.8分後なので、SECONDの2つの15分窓は約22.2分と約37.2分に始まる。
    """
    chain = FakeChain(height=30, finalized=finalized)
    for height, value in minutes.items():
        chain.blocks[height]["block"]["timestamp"] = Int64(round(value * 60_000))
    return chain


def spread(start, end, minute):
    return {height: minute + height / 60 for height in range(start, end + 1)}


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
@pytest.mark.parametrize(
    ("minutes", "late", "count", "known"),
    [
        # 空の窓の直前（高23）が直後（高18）より高い。
        ({**spread(18, 30, 120), 18: 61, 23: 11}, (21, 25), 0, None),
        # 空の窓の前後（高17と高23）の間に、時刻が窓の後の高（高18〜22）がある。
        ({**spread(18, 30, 120), 23: 61}, (21, 25), 0, None),
        # 空だった窓に入る高（高23）が、直後の高（高18）より高い。隣の高22は未取得。
        ({**spread(18, 30, 61), 23: 40}, (23, 23), 0, 1),
        # 上と同じで、時刻で次の高（高24）は順に並び、離れた高（高18）だけが逆転している。
        ({**spread(18, 30, 61), 23: 40, 24: 56}, (23, 24), 0, 1),
        # 窓に加わる高（高24）と窓内の高の間に、時刻が窓の後の高（高22）がある。
        ({**spread(18, 21, 31), **spread(22, 30, 90), 24: 50}, (24, 24), 4, 5),
    ],
)
def test_complete_window_is_withdrawn_when_time_order_contradicts(
    writer, finality, minutes, late, count, known
):
    """完全と採用した窓でも、後から時刻順の逆転が分かれば、取得順によらず完全のままにしない。"""
    provisional = finality is PROVISIONAL
    flow = begin(writer, chain_with_minutes(minutes, 17 if provisional else 30))
    first_end = 22 if count else 18
    if provisional:
        flow.adopt(HeightRange(1, 17), FINALIZED)
    flow.adopt(HeightRange(18 if provisional else 1, first_end), finality)
    before = metric(writer, flow, "block.count", finality, SECOND)
    assert (before.completeness, before.value) == (Completeness.COMPLETE, count)
    flow.adopt(HeightRange(*late), finality)
    after = metric(writer, flow, "block.count", finality, SECOND)
    assert (after.completeness, after.value) == (Completeness.MISMATCH, known)
    assert "timestamp_order_mismatch" in after.codes
    assert not after.pending


def adopt_parts(writer, flow, finality, *chunks):
    """確定系列では `chunks` をそのまま、暫定系列では高1〜9を確定として先に採用する。"""
    if finality is PROVISIONAL:
        flow.adopt(HeightRange(1, 9), FINALIZED)
    for start_height, end_height in chunks:
        if finality is PROVISIONAL:
            start_height = max(start_height, 10)
        if start_height <= end_height:
            flow.adopt(HeightRange(start_height, end_height), finality)


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
@pytest.mark.parametrize(
    ("first", "second"),
    [((20, 21), (10, 11)), ((10, 11), (20, 21))],  # 高さの逆転、離れた高の混在
)
def test_period_is_not_complete_when_halves_are_not_consecutive(writer, finality, first, second):
    """2つの15分窓の高さが続いていなければ、それぞれの隣接高が揃っていても完全としない。"""
    minutes = {**spread(1, 9, 10), **spread(12, 12, 70), **spread(13, 19, 15), **spread(22, 30, 90)}
    minutes |= dict(zip((*first, *second), (27, 32, 42, 47), strict=True))
    flow = begin(writer, chain_with_minutes(minutes, 9 if finality is PROVISIONAL else 30))
    adopt_parts(writer, flow, finality, (1, 12))
    assert (
        metric(writer, flow, "block.count", finality, SECOND).completeness is Completeness.COMPLETE
    )
    flow.adopt(HeightRange(13, 22), finality)
    for half, heights in ((SECOND, first), (SECOND + HALF_HOUR // 2, second)):
        head = base(writer, flow, finality=finality, start_ms=half).head
        assert head.completeness is Completeness.MISMATCH
        assert head.coverage["heights"] == [str(height) for height in heights]
    for name in ("block.count", "transaction.total_count", "fee.total", "difficulty.latest"):
        value = metric(writer, flow, name, finality, SECOND)
        assert value.completeness is Completeness.MISMATCH, name
        assert "timestamp_order_mismatch" in value.codes
    assert list_pending(writer, flow.generation_id) == []


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_reversed_times_inside_window_are_a_contradiction(writer, finality):
    """窓内の高の時刻順が逆転していれば、間の高が未取得でも欠損ではなく矛盾とする。"""
    minutes = {**spread(10, 30, 90), 20: 32, 23: 27}
    flow = begin(writer, chain_with_minutes(minutes, 9 if finality is PROVISIONAL else 30))
    adopt_parts(writer, flow, finality, (1, 9), (20, 20), (23, 23))
    stored = base(writer, flow, finality=finality, start_ms=SECOND).head
    assert stored.completeness is Completeness.MISMATCH
    assert "timestamp_order_mismatch" in stored.coverage["codes"]


def order_evidence(writer, flow, finality, start_ms):
    """15分窓に残した順序の矛盾の根拠（高、改訂）。hashと確定区分も採用中のheadと一致すること。"""
    stored = base(writer, flow, finality=finality, start_ms=start_ms).head
    assert stored.completeness is Completeness.MISMATCH
    result = []
    for height, block_hash, revision, kind in stored.coverage["order_evidence"]:
        row = writer.execute(
            "SELECT lower(hex(b.block_hash)), r.revision, h.finality FROM block_heads h "
            "JOIN blocks b ON b.block_id = h.block_id "
            "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
            "WHERE h.height = ?",
            (int(height),),
        ).fetchone()
        assert row == (block_hash, int(revision), kind)
        result.append((int(height), int(revision)))
    return result


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_order_contradiction_keeps_its_evidence(writer, finality):
    """時刻順の矛盾と判定した窓外の高を、hash・改訂とともに根拠に残す。"""
    minutes = {**spread(10, 17, 12), **spread(18, 30, 61), 23: 40}
    flow = begin(writer, chain_with_minutes(minutes, 9 if finality is PROVISIONAL else 30))
    adopt_parts(writer, flow, finality, (1, 18), (23, 23))
    # 後半の窓の高23より低い高18が、時刻では窓の後にある。前半の空の窓は高17と高23の間に高18がある。
    assert order_evidence(writer, flow, finality, SECOND + HALF_HOUR // 2) == [(18, 1)]
    assert order_evidence(writer, flow, finality, SECOND) == [(18, 1)]


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_empty_window_between_distant_heights_remembers_lower_late_height(writer, finality):
    """空の窓の前後が離れた高でも、それより低い高の時刻が窓の後にあれば矛盾とする。"""
    minutes = {**spread(10, 17, 12), **spread(18, 30, 61), 22: 13, 24: 56}
    flow = begin(writer, chain_with_minutes(minutes, 9 if finality is PROVISIONAL else 30))
    adopt_parts(writer, flow, finality, (1, 18), (22, 22), (24, 24))
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        coverage = base(writer, flow, finality=finality, start_ms=half).head.coverage
        assert (coverage["previous"][0], coverage["following"][0]) == ("22", "24")
        assert order_evidence(writer, flow, finality, half) == [(18, 1)]


def bracketed_chain(finality, extra, finalized=30):
    """SECONDの2つの窓に高20・21だけがあり、隣接する高19・22で境界を確認できるチェーン。"""
    minutes = {**spread(10, 18, 12), 19: 21, 20: 27, 21: 42, 22: 62, **spread(23, 30, 70), **extra}
    return chain_with_minutes(minutes, 9 if finality is PROVISIONAL else finalized)


def assert_contradicted(writer, flow, finality, expected):
    """SECONDの2つの15分窓と30分統計が、根拠 `expected`（高、改訂）とともに不一致であること。"""
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        assert order_evidence(writer, flow, finality, half) == expected
    for name in ("block.count", "transaction.total_count", "fee.total", "difficulty.latest"):
        value = metric(writer, flow, name, finality, SECOND)
        assert value.completeness is Completeness.MISMATCH, name
        assert "timestamp_order_mismatch" in value.codes
        assert not value.pending


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
@pytest.mark.parametrize("limit", [None, 0])
@pytest.mark.parametrize("parts", ["together", "later"])
@pytest.mark.parametrize(("height", "minute"), [(5, 53), (5, 500), (25, 12)])
def test_confirmed_window_is_contradicted_by_distant_height(
    writer, finality, limit, parts, height, minute
):
    """隣接高で境界を確認できる窓でも、離れた高の時刻が逆転していれば完全としない。"""
    if finality is PROVISIONAL and height == 5:
        height = 12
    chain = bracketed_chain(finality, {height: minute})
    flow = begin(writer, chain)
    if parts == "together":
        chunks = [(1, 25)]
    else:
        chunks = [(1, height - 1), (height + 1, 22), (height, height)]
        if height == 25:
            chunks = [(1, 22), (25, 25)]
    adopt_parts(writer, flow, finality, *chunks[:-1])
    if parts == "later":
        before = metric(writer, flow, "block.count", finality, SECOND)
        assert (before.completeness, before.value) == (Completeness.COMPLETE, 2)
    if finality is PROVISIONAL and parts == "together":
        flow.adopt(HeightRange(1, 9), FINALIZED)
    last = chunks[-1]
    start_height = max(last[0], 10) if finality is PROVISIONAL else last[0]
    flow.adopt(HeightRange(start_height, last[1]), finality, window_limit=limit)
    if limit == 0:
        assert metric(writer, flow, "block.count", finality, SECOND) is None or (
            metric(writer, flow, "block.count", finality, SECOND).pending
        )
        while recompute_pending(writer, flow.context, 1, 100):
            pass
    assert_contradicted(writer, flow, finality, [(height, 1)])
    assert metric(writer, flow, "block.count", finality, SECOND).value == 2


def test_windows_recover_when_no_order_contradiction_remains(writer):
    """逆転していた暫定の高が時刻の正しいブロックに替われば、離れた窓も完全に戻る。"""
    flow = begin(writer, bracketed_chain(PROVISIONAL, {12: 53}))
    adopt_parts(writer, flow, PROVISIONAL, (1, 25))
    assert_contradicted(writer, flow, PROVISIONAL, [(12, 1)])
    fixed = bracketed_chain(PROVISIONAL, {})
    for number in range(12, 31):
        fixed.blocks[number]["meta"]["hash"] = type(fixed.blocks[number]["meta"]["hash"])(
            bytes([0xEE, number]) * 16
        )
        if number > 12:
            fixed.blocks[number]["block"]["previousBlockHash"] = fixed.blocks[number - 1]["meta"][
                "hash"
            ]
    later = start(writer, fixed)
    later.adopt(HeightRange(10, 25), PROVISIONAL)
    value = metric(writer, later, "block.count", PROVISIONAL, SECOND)
    assert (value.completeness, value.value) == (Completeness.COMPLETE, 2)
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        head = base(writer, later, finality=PROVISIONAL, start_ms=half).head
        assert "order_evidence" not in head.coverage


# 固定Fの時刻は実行開始時の照合で分かる。採用した高Fで確認できない時刻は、改訂0として時刻とともに根拠に残す。


def fixed_reference(chain, height, minute):
    timestamp = EPOCH_ADJUSTMENT * 1000 + round(minute * 60_000)
    return [str(height), chain.hash(height).hex(), "0", "finalized", str(timestamp)]


def fixed_evidence(writer, flow, start_ms, finality=FINALIZED):
    stored = base(writer, flow, finality=finality, start_ms=start_ms).head
    assert stored.completeness is Completeness.MISMATCH
    return stored.coverage["order_evidence"]


@pytest.mark.parametrize("minute", [12, 30, 45])
def test_window_after_fixed_finalized_time_is_never_complete(writer, minute):
    """固定Fの時刻より後の期間は、高Fを採用する前でも後でも完全としない。"""
    chain = bracketed_chain(FINALIZED, {30: minute})
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 22), FINALIZED)
    value = metric(writer, flow, "block.count", FINALIZED, SECOND)
    assert value.completeness is Completeness.MISMATCH
    late = SECOND + HALF_HOUR // 2
    assert fixed_evidence(writer, flow, late) == [fixed_reference(chain, 30, minute)]
    flow.adopt(HeightRange(30, 30), FINALIZED)
    value = metric(writer, flow, "block.count", FINALIZED, SECOND)
    assert value.completeness is Completeness.MISMATCH
    if minute == 12:
        assert_contradicted(writer, flow, FINALIZED, [(30, 1)])


def test_fixed_finalized_time_is_used_while_adopted_height_has_no_time(writer):
    """高Fを採用しても時刻を読めなければ、実行開始時に照合した固定Fの時刻との矛盾を残す。"""
    chain = bracketed_chain(FINALIZED, {30: 12})
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 22), FINALIZED)
    original = chain.blocks[30]["block"]["timestamp"]
    chain.blocks[30]["block"]["timestamp"] = Int64(-1)
    flow.adopt(HeightRange(30, 30), FINALIZED)
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        assert fixed_evidence(writer, flow, half) == [fixed_reference(chain, 30, 12)]
    chain.blocks[30]["block"]["timestamp"] = original
    flow.adopt(HeightRange(30, 30), FINALIZED)
    assert_contradicted(writer, flow, FINALIZED, [(30, 2)])


@pytest.mark.parametrize("parts", ["together", "later", "pending"])
@pytest.mark.parametrize("minute", [80, None])
@pytest.mark.parametrize("fixed", [30, 22])
def test_adopted_time_does_not_hide_contradicting_fixed_finalized_time(
    writer, fixed, minute, parts
):
    """同じ高Fの明細の時刻が固定Fの時刻と違う、または読めなくても、確認済みの逆転を落とさない。"""
    chain = bracketed_chain(FINALIZED, {fixed: 12}, finalized=fixed)
    flow = begin(writer, chain)
    chain.blocks[fixed]["block"]["timestamp"] = Int64(-1 if minute is None else minute * 60_000)
    if parts == "later":
        flow.adopt(HeightRange(1, 21), FINALIZED)
        flow.adopt(HeightRange(22, fixed), FINALIZED)
    else:
        flow.adopt(HeightRange(1, fixed), FINALIZED, window_limit=0 if parts == "pending" else None)
        while recompute_pending(writer, flow.context, 1, 100):
            pass
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        assert fixed_evidence(writer, flow, half) == [fixed_reference(chain, fixed, 12)]
    value = metric(writer, flow, "block.count", FINALIZED, SECOND)
    assert (value.completeness, value.value) == (Completeness.MISMATCH, 2)
    assert "timestamp_order_mismatch" in value.codes


def test_empty_window_before_disputed_fixed_finalized_height_is_not_complete(writer):
    """空の窓の直後の高が固定Fでも、固定Fの時刻が窓より前なら、その後の期間を完全としない。"""
    chain = chain_with_minutes({**spread(1, 19, 5), 20: 12}, finalized=20)
    flow = begin(writer, chain)
    chain.blocks[20]["block"]["timestamp"] = Int64(70 * 60_000)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        assert fixed_evidence(writer, flow, half) == [fixed_reference(chain, 20, 12)]


def test_unacquired_fixed_finalized_height_in_window_is_not_a_contradiction(writer):
    """固定Fの時刻が窓の中にあっても、順序が逆転していなければ、未取得の高があるだけとする。"""
    flow = begin(writer, FakeChain(height=120, finalized=50))
    for end, completeness, codes in (
        (47, Completeness.PARTIAL, ["awaiting_finalization"]),
        (50, Completeness.PARTIAL, ["awaiting_finalization"]),
    ):
        flow.adopt(HeightRange(1 if end == 47 else 48, end), FINALIZED)
        head = base(writer, flow, start_ms=SECOND).head
        assert (head.completeness, head.coverage["codes"]) == (completeness, codes)
        assert "order_evidence" not in head.coverage
        assert metric(writer, flow, "block.count").completeness is Completeness.COMPLETE


@pytest.mark.parametrize("limit", [None, 1])
def test_complete_window_follows_fixed_finalized_height_of_each_run(writer, limit):
    """完全と採用した窓も、次の実行の固定Fと矛盾すれば取り消し、根拠がなくなれば計算し直す。"""
    flow = begin(writer, bracketed_chain(FINALIZED, {28: 12}, finalized=25))
    flow.adopt(HeightRange(1, 22), FINALIZED)
    for finality in (FINALIZED, PROVISIONAL):
        value = metric(writer, flow, "block.count", finality, SECOND)
        assert value.completeness is Completeness.COMPLETE

    def run(finalized):
        later = start(writer, bracketed_chain(FINALIZED, {28: 12}, finalized=finalized))
        while recompute_pending(writer, later.context, 1, limit or 100):
            pass
        return later

    chain = run(28).chain
    for half in (SECOND, SECOND + HALF_HOUR // 2):
        assert fixed_evidence(writer, flow, half) == [fixed_reference(chain, 28, 12)]
    assert metric(writer, flow, "block.count", FINALIZED, SECOND).completeness is (
        Completeness.MISMATCH
    )
    # 次の実行の固定Fとは矛盾せず、高28はまだ採用していない。
    later = run(30)
    value = metric(writer, flow, "block.count", FINALIZED, SECOND)
    assert (value.completeness, value.value) == (Completeness.COMPLETE, 2)
    later.adopt(HeightRange(23, 30), FINALIZED)
    assert_contradicted(writer, flow, FINALIZED, [(28, 1)])


def test_windows_without_contradiction_have_no_order_evidence(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert "order_evidence" not in base(writer, flow).head.coverage


@pytest.mark.parametrize("limit", [None, 0])
@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_distant_windows_follow_revised_order_evidence(writer, finality, limit):
    """矛盾の根拠の高が改訂されたら、その高と時刻が離れた窓の根拠も同じ採用で改める。"""
    chain = distant_chain(30 if finality is FINALIZED else 9)
    block = chain.blocks[20]["block"]
    flow = begin(writer, chain)
    size = block.pop("size")
    adopt_parts(writer, flow, finality, (1, 18), (20, 20), (23, 25))
    assert order_evidence(writer, flow, finality, SECOND) == [(20, 1)]
    block["size"] = size
    flow.adopt(HeightRange(20, 20), finality, window_limit=limit)
    if limit == 0:
        assert base(writer, flow, finality=finality, start_ms=SECOND).pending
        while recompute_pending(writer, flow.context, 1, 100):
            pass
    assert order_evidence(writer, flow, finality, SECOND) == [(20, 2)]
    assert list_pending(writer, flow.generation_id) == []


def test_missing_heights_do_not_withdraw_complete_window(writer):
    """時刻順の矛盾がない欠損では、完全な確定値を維持する。"""
    flow = begin(writer, chain_with_minutes(spread(18, 30, 61)))
    flow.adopt(HeightRange(1, 18), FINALIZED)
    flow.adopt(HeightRange(21, 25), FINALIZED)
    value = metric(writer, flow, "block.count", FINALIZED, SECOND)
    assert (value.completeness, value.value) == (Completeness.COMPLETE, 0)


def test_unverified_windows_do_not_consume_recomputation_budget(writer):
    flow = provisional_flow(writer)
    later = start(writer, FakeChain(height=70, finalized=25))
    adoption = later.adopt(HeightRange(21, 25), FINALIZED, window_limit=0)
    assert (FINALIZED, FIRST + HALF_HOUR // 2) in adoption.pending_windows
    while recompute_pending(writer, later.context, 1, 1):
        pass
    assert not metric(writer, flow, "block.count").pending
    assert provisional_windows(writer, flow) == (False, True, True)
    revision = writer.execute("SELECT data_revision FROM reference_state").fetchone()
    assert recompute_pending(writer, later.context, 1, 1) == 0
    # 照合待ちだけが残るなら、何度実行しても何も書き込まない。
    assert writer.execute("SELECT data_revision FROM reference_state").fetchone() == revision


def test_hash_comparison_confirms_provisional_values(writer):
    """明細を再取得しなくても、取得元とhashが一致すれば照合済みとして使う。"""
    flow = provisional_flow(writer)
    revisions = revision_count(writer), revision_count(writer, "aggregate_revisions")
    later = start(writer, FakeChain(height=70, finalized=20))
    recompute_pending(writer, later.context, 1, 100)
    assert provisional_windows(writer, flow) == (False, True, True)
    before = snapshot(writer)
    hashes = {height: later.chain.hash(height) for height in range(21, 66)}
    for confirmed, code in (
        ({**hashes, 40: bytes(32)}, "provisional_hash_mismatch"),
        ({66: bytes(32)}, "height_outside_boundary"),
        ({20: later.chain.hash(20)}, "height_outside_boundary"),
    ):
        with pytest.raises(AdoptionConflict, match=code):
            recompute_pending(writer, later.context, 1, 100, confirmed=confirmed)
        assert snapshot(writer) == before
    recompute_pending(writer, later.context, 1, 100, confirmed=hashes)
    assert provisional_windows(writer, flow) == (False, False, False)
    assert (revision_count(writer), revision_count(writer, "aggregate_revisions")) == revisions


@pytest.mark.parametrize("disposition", [Disposition.DEFER, Disposition.STOP_NETWORK])
def test_run_without_onchain_permission_changes_nothing(writer, disposition):
    flow = provisional_flow(writer)
    later = start(writer, FakeChain(height=60, finalized=19))
    later.context = replace(later.context, disposition=disposition)
    before = snapshot(writer)
    with pytest.raises(AdoptionConflict, match="onchain_not_allowed"):
        recompute_pending(writer, later.context, 1, 100)
    result = flow.acquire(HeightRange(21, 30), PROVISIONAL)
    result = replace(result, run_id=later.context.run_id)
    with pytest.raises(AdoptionConflict, match="onchain_not_allowed"):
        adopt_chunk(writer, later.context, result, 1)
    assert snapshot(writer) == before


def test_empty_windows_follow_partial_backfill_of_distant_heights(writer):
    """空の窓は離れた高を境界の根拠にするため、隣接しない補完でも計算し直す。"""
    chain = FakeChain(height=200, finalized=190)
    flow = begin(writer, chain)
    missing = {height: chain.blocks.pop(height) for height in range(40, 170)}
    start(writer, chain).adopt(HeightRange(1, 180), FINALIZED)
    last_empty = THIRD + HALF_HOUR // 2  # 高135..164の窓
    for finality in (FINALIZED, PROVISIONAL):
        assert base(writer, flow, finality=finality, start_ms=last_empty)[0].coverage["previous"][
            0
        ] == str(39)
    chain.blocks.update(missing)
    start(writer, chain).adopt(HeightRange(40, 50), FINALIZED)
    for finality in (FINALIZED, PROVISIONAL):
        stored = base(writer, flow, finality=finality, start_ms=last_empty)
        assert stored[0].coverage["previous"][0] == "50"
        assert stored[0].completeness is Completeness.GAP


def test_boundary_change_is_rolled_back_with_the_chunk(writer, monkeypatch):
    flow, later = retreat(writer)
    before = snapshot(writer)
    with monkeypatch.context() as patch:
        patch.setattr(adoption_module, "bump_data_revision", _broken)
        with pytest.raises(RuntimeError):
            later.adopt(HeightRange(21, 60), PROVISIONAL)
    assert snapshot(writer) == before
    later.adopt(HeightRange(21, 60), PROVISIONAL)
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 16


def _broken(*args, **kwargs):
    raise RuntimeError("injected")


# ---- 部分再取得での手数料照合 ---------------------------------------------------------------


def test_finalized_fee_mismatch_is_detected_even_if_other_item_is_missing(writer, chain):
    row = top_level(chain, 10)
    size = row["transaction"].pop("size")
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    before = metric(writer, flow, "fee.total")
    assert before.completeness is Completeness.COMPLETE  # まだ照合できない
    row["transaction"]["size"] = size
    block_size = chain.blocks[10]["block"].pop("size")
    adoption = start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == (10,)
    assert states(writer, flow, *FEE_IDS) == {Completeness.MISMATCH}
    assert metric(writer, flow, "fee.total").value == before.value  # 原値は維持する
    assert base(writer, flow, ACC_FEE)[0].completeness is Completeness.MISMATCH
    assert states(writer, flow, "block.size_total", "block.count") == {Completeness.COMPLETE}

    # 保存済みと同じ照合不能な内容では解除しない。
    revisions = revision_count(writer)
    row["transaction"].pop("size")
    chain.blocks[10]["block"]["size"] = block_size
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *FEE_IDS) == {Completeness.MISMATCH}
    assert revision_count(writer) == revisions

    # 不足項目を補っても、照合が不一致なら不一致のまま（値は取得した原値）。
    row["transaction"]["size"] = size
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    total = metric(writer, flow, "fee.total")
    assert total.completeness is Completeness.MISMATCH and total.codes == ("fee_mismatch",)
    assert total.value == before.value


def test_fee_mismatch_found_on_partial_refetch_is_released_by_reconciled_refetch(writer, chain):
    """照合の入力が揃って一致すれば、無関係な項目が欠けていても不一致を解除する。"""
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    original = chain.blocks[10]["meta"]["totalFee"]
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *FEE_IDS) == {Completeness.MISMATCH}
    chain.blocks[10]["meta"]["totalFee"] = original
    chain.blocks[10]["block"].pop("size")
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *FEE_IDS) == {Completeness.COMPLETE}
    assert base(writer, flow, ACC_FEE).head.completeness is Completeness.COMPLETE
    assert states(writer, flow, "block.size_total") == {Completeness.COMPLETE}
    chain.blocks[10]["block"]["size"] = 1  # 別の項目の矛盾は手数料へ波及しない
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, "block.size_total") == {Completeness.MISMATCH}
    assert states(writer, flow, *FEE_IDS) == {Completeness.COMPLETE}


def test_conflict_is_kept_for_items_missing_in_partial_refetch(writer, chain):
    """部分再取得では、読み直して一致した項目の矛盾だけを解消し、欠けた項目の矛盾は残す。"""
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    value = metric(writer, flow, "fee.total").value
    block, row = chain.blocks[10], top_level(chain, 10)["transaction"]
    fee, size, signer = block["meta"]["totalFee"], block["block"]["size"], row["signerPublicKey"]
    block["meta"]["totalFee"], block["block"]["size"] = Int64(7), 1
    row["signerPublicKey"] = type(signer)(b"\x07" * 32)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    ids = ("block.size_total", "transaction.transfer_count")
    assert states(writer, flow, *FEE_IDS, *ids) == {Completeness.MISMATCH}

    # 手数料は読み直して一致。サイズと署名者は読めない。
    block["meta"]["totalFee"] = fee
    block["block"].pop("size")
    row.pop("signerPublicKey")
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert recorded_conflicts(writer, 10) == {"size", "transactions"}
    assert states(writer, flow, *ids) == {Completeness.MISMATCH}
    total = metric(writer, flow, "fee.total")
    assert total.value == value

    block["block"]["size"], row["signerPublicKey"] = size, signer
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert recorded_conflicts(writer, 10) == set()
    assert states(writer, flow, *FEE_IDS, *ids) == {Completeness.COMPLETE}


def transaction_coverage(writer, flow, finality=FINALIZED):
    return [
        (segment.start, segment.end, segment.completeness)
        for segment in current_coverage(writer, flow.generation_id, "transactions", finality)
    ]


@pytest.mark.parametrize("other", ["missing", "conflict"])
def test_coverage_follows_resolved_transaction_conflict(writer, chain, other):
    """取引の矛盾を解消した改訂とcoverageの品質を、同じ採用で一致させる。"""
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    block, row = chain.blocks[10]["block"], top_level(chain, 10)["transaction"]
    size, signer = block["size"], row["signerPublicKey"]
    row["signerPublicKey"] = type(signer)(b"\x07" * 32)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    mismatch = [(1, 9, "complete"), (10, 10, "mismatch"), (11, 60, "complete")]
    assert transaction_coverage(writer, flow) == mismatch
    rows = writer.execute("SELECT signer_public_key FROM transactions").fetchall()

    # 署名者を読めない再取得では、矛盾もcoverageも解消しない。
    row.pop("signerPublicKey")
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert recorded_conflicts(writer, 10) == {"transactions"}
    assert transaction_coverage(writer, flow) == mismatch

    row["signerPublicKey"] = signer
    if other == "missing":
        block.pop("size")
    else:
        block["size"] = 1
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert recorded_conflicts(writer, 10) == (set() if other == "missing" else {"size"})
    assert transaction_coverage(writer, flow) == [(1, 60, "complete")]
    assert states(writer, flow, "transaction.transfer_count") == {Completeness.COMPLETE}
    assert set(writer.execute("SELECT signer_public_key FROM transactions")) == set(rows)
    block["size"] = size


def recorded_conflicts(writer, height):
    text = writer.execute(
        "SELECT r.evidence_json FROM block_heads h JOIN block_revisions r "
        "ON r.block_revision_id = h.block_revision_id WHERE h.height = ?",
        (height,),
    ).fetchone()[0]
    return set(load_json(text).get("conflict", {"fields": []})["fields"])


def provisional_mismatch(writer):
    chain = FakeChain()
    chain.blocks[22]["meta"]["totalFee"] = Int64(7)
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    assert metric(writer, flow, "fee.total", PROVISIONAL).completeness is Completeness.MISMATCH
    return chain, flow


def test_provisional_fee_mismatch_survives_unverifiable_replacement(writer):
    chain, flow = provisional_mismatch(writer)
    second_half = FIRST + HALF_HOUR // 2
    chain.blocks[22]["meta"]["totalFee"] = Int64(8)  # 値は変わったが取引集合が不完全で照合できない
    index = top_level(chain, 22)["meta"].pop("index")
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    assert metric(writer, flow, "fee.total", PROVISIONAL).completeness is Completeness.MISMATCH
    stored = base(writer, flow, ACC_FEE, PROVISIONAL, second_half)
    assert stored[0].completeness is Completeness.MISMATCH
    top_level(chain, 22)["meta"]["index"] = index
    chain.blocks[22]["meta"]["totalFee"] = FakeChain().blocks[22]["meta"]["totalFee"]
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    total = metric(writer, flow, "fee.total", PROVISIONAL)
    assert total.completeness is Completeness.PARTIAL  # 窓の待機だけが残る
    assert set(total.codes) == {"awaiting_finalization"}


def test_fee_mismatch_survives_unverifiable_finalization(writer):
    _, flow = provisional_mismatch(writer)
    later = FakeChain(finalized=25)
    later.blocks[22]["meta"]["totalFee"] = Int64(7)
    top_level(later, 22)["meta"].pop("index")
    start(writer, later).adopt(HeightRange(21, 25), FINALIZED)
    for finality in (FINALIZED, PROVISIONAL):
        assert metric(writer, flow, "fee.total", finality).completeness is Completeness.MISMATCH


# ---- 設定の適用根拠と確認成功 ---------------------------------------------------------------


def test_changed_item_evidence_creates_new_settings_version(writer, chain):
    version = prepare(writer, chain)
    candidate = settings_candidate(chain)
    evidence = {**candidate.evidence, "max_transactions_per_block": "administrator_confirmed"}
    changed = replace(candidate, evidence=evidence)
    assert not candidate.same_content(changed)
    with write_transaction(writer):
        assert save_settings_candidate(writer, candidate) == version
        assert save_settings_candidate(writer, changed) == version + 1
        # 観測時刻だけの違いでは増やさない。
        assert save_settings_candidate(writer, replace(changed, observed_at_ms=1)) == version + 1


def adopt_range(writer, chain, version, start_height, end, evidence):
    with write_transaction(writer):
        run_id = new_uuid()
        begin_run(writer, run_id, "test", 1, bytes(32))
        adopt_settings_range(
            writer,
            chain.identity.generation_id,
            version,
            start_height,
            end,
            evidence,
            1,
            run_id=run_id,
        )


def test_settings_range_is_limited_to_effective_heights(writer, chain):
    candidate = replace(
        settings_candidate(chain), effective_from_height=30, effective_to_height_exclusive=51
    )
    version = prepare(writer, chain, settings=candidate, range_start=None)
    evidence = {"open_end_evidence": "fixture", "items": {"max_transactions_per_block": "fixture"}}
    for bounds in ((1, 51), (30, 52), (30, None)):
        with pytest.raises(AdoptionConflict, match="settings_range_outside_effective"):
            adopt_range(writer, chain, version, *bounds, evidence)
    adopt_range(writer, chain, version, 30, 51, evidence)
    generation_id = chain.identity.generation_id
    assert settings_at(writer, generation_id, 10) is None
    assert settings_at(writer, generation_id, 30).item("max_transactions_per_block") == 6000


def test_only_items_with_applicability_evidence_are_provided(writer, chain):
    version = prepare(writer, chain, range_start=None)
    items = {"currency_divisibility": "fixture"}
    adopt_range(writer, chain, version, 1, 200, {"items": items})
    applied = settings_at(writer, chain.identity.generation_id, 10)
    assert applied.item("currency_divisibility") == 6
    assert applied.item("max_transactions_per_block") is None
    flow = start(writer, chain, version)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    used = metric(writer, flow, "transaction.capacity_used")
    assert used.value is None and used.completeness is Completeness.PARTIAL
    assert states(writer, flow, "transaction.total_count") == {Completeness.COMPLETE}


@pytest.mark.parametrize(
    ("start_height", "duration", "usable"),
    [
        (30, 0, {30, 45, 50}),  # 無期限の定義は開始高から
        (30, 15, {30}),  # 開始高30、期間15は高44まで
        (1, 0, {10, 30, 45, 50}),
        (None, 0, set()),  # 開始高が不明な現在の定義を、過去へ適用しない
        (30, None, set()),  # 有効期間が不明
    ],
)
def test_currency_definition_applies_only_to_its_heights(
    writer, chain, start_height, duration, usable
):
    candidate = settings_candidate(
        chain, currency_start_height=start_height, currency_duration=duration
    )
    version = prepare(writer, chain, settings=candidate, range_start=None)
    items = {"currency_divisibility": "rest_mosaic", "max_transactions_per_block": "fixture"}
    adopt_range(writer, chain, version, 1, 51, {"items": items})
    applied = {h: settings_at(writer, chain.identity.generation_id, h) for h in (10, 30, 45, 50)}
    assert {h for h, s in applied.items() if s.item("currency_divisibility") == 6} == usable
    # 定義に依存しない項目は、範囲全体で使える。
    assert {s.item("max_transactions_per_block") for s in applied.values()} == {6000}


@pytest.mark.parametrize(
    ("start_height", "duration", "reason", "usable"),
    [
        (None, None, "generation_settings_document", {30, 35, 44}),
        (None, 0, "generation_settings_document", {30, 35, 44}),
        (33, None, "generation_settings_document", {35, 44}),  # 分かっている開始高は守る
        (None, None, "rest_mosaic", set()),  # 現在の定義を読んだだけでは適用範囲が分からない
        (None, None, None, set()),  # 項目の適用根拠がない
    ],
)
def test_confirmed_range_applies_currency_definition_with_unknown_bounds(
    writer, chain, start_height, duration, reason, usable
):
    """定義の開始高・期間が不明でも、資料で確認した適用範囲の中では桁数を使える。"""
    candidate = settings_candidate(
        chain, currency_start_height=start_height, currency_duration=duration
    )
    version = prepare(writer, chain, settings=candidate, range_start=None)
    items = {"max_transactions_per_block": "fixture"}
    if reason is not None:
        items["currency_divisibility"] = reason
    adopt_range(writer, chain, version, 30, 45, {"items": items})
    applied = {
        height: settings_at(writer, chain.identity.generation_id, height)
        for height in (10, 29, 30, 35, 44, 45)
    }
    assert {h for h, s in applied.items() if s and s.item("currency_divisibility") == 6} == usable


def test_settings_range_requires_item_evidence(writer, chain):
    version = prepare(writer, chain, range_start=None)
    for items in (None, {}, {"unknown_item": "fixture"}, {"currency_divisibility": ""}):
        with pytest.raises(AdoptionConflict, match="settings_item_evidence_missing"):
            adopt_range(writer, chain, version, 1, 200, {"source": "test", "items": items})


def test_partial_settings_check_does_not_advance_success_time(writer, chain):
    version = prepare(writer, chain)
    run_id = writer.execute("SELECT run_id FROM collection_runs LIMIT 1").fetchone()[0]

    def check(finished, acquisition, succeeded):
        return SettingsCheck(
            chain.network,
            chain.identity.generation_id,
            finished - 1,
            finished,
            acquisition,
            IdentityStatus.VERIFIED,
            None,
            (),
            succeeded=succeeded,
        )

    with write_transaction(writer):
        for item in (
            check(100, Acquisition.ACQUIRED, True),
            check(200, Acquisition.ACQUIRED, False),
            check(300, Acquisition.FAILED, False),
        ):
            record_settings_check(writer, item, run_id, "settings_refresh", version)
    assert latest_settings_check_success(writer, chain.network, chain.identity.generation_id) == 100


# ---- 種別を確認できない取引 -----------------------------------------------------------------

CAPACITY_IDS = ("transaction.capacity_used", "transaction.capacity_utilization")
COUNT_IDS = (
    "transaction.top_level_count",
    "transaction.embedded_count",
    "transaction.total_count",
)


def test_top_level_transaction_without_type_is_partial(writer, chain):
    top_level(chain, 10)["transaction"].pop("type")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *COUNT_IDS, "fee.total") == {Completeness.COMPLETE}
    for metric_id in (
        "transaction.count_by_type",
        "transaction.transfer_count",
        "transaction.aggregate_complete_count",
        "transaction.aggregate_bonded_count",
    ):
        stored = metric(writer, flow, metric_id)
        assert (stored.completeness, stored.codes) == (Completeness.PARTIAL, ("field_missing",))
        assert stored.population["unclassified"] == 1
        assert stored.population["transactions"] > 1
    for metric_id in CAPACITY_IDS:
        stored = metric(writer, flow, metric_id)
        assert stored.completeness is Completeness.PARTIAL
        assert (stored.population["eligible"], stored.population["valid"]) == (43, 42)


def test_embedded_transaction_without_type_does_not_affect_top_level_metrics(writer, chain):
    row = next(
        t
        for t in chain.transactions
        if int(t["meta"]["height"]) == 9 and "aggregateId" in t["meta"]
    )
    row["transaction"].pop("type")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *COUNT_IDS, "transaction.aggregate_complete_count") == {
        Completeness.COMPLETE
    }
    assert states(
        writer, flow, "transaction.count_by_type", "transaction.transfer_count", *CAPACITY_IDS
    ) == {Completeness.PARTIAL}


@pytest.mark.parametrize("target", ["transaction", "block"])
@pytest.mark.parametrize("version", [None, 99])
def test_capacity_is_unverified_without_known_version(writer, chain, target, version):
    document = top_level(chain, 10)["transaction"] if target == "transaction" else None
    document = document if document is not None else chain.blocks[10]["block"]
    if version is None:
        document.pop("version")
    else:
        document["version"] = version
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *CAPACITY_IDS) == {Completeness.PARTIAL}
    assert states(writer, flow, *COUNT_IDS) == {Completeness.COMPLETE}


AGGREGATE, KEY_LINK = 0x4141, 0x4243


@pytest.mark.parametrize(
    ("transaction_type", "version", "expected"),
    [
        (AGGREGATE, 1, Completeness.COMPLETE),
        (AGGREGATE, 2, Completeness.COMPLETE),
        (AGGREGATE, 3, Completeness.COMPLETE),
        (AGGREGATE, 4, Completeness.PARTIAL),
        (AGGREGATE, 0, Completeness.PARTIAL),
        (KEY_LINK, 1, Completeness.COMPLETE),
        (KEY_LINK, 2, Completeness.PARTIAL),
    ],
)
def test_capacity_uses_only_supported_transaction_versions(
    writer, chain, transaction_type, version, expected
):
    document = top_level(chain, 9 if transaction_type == AGGREGATE else 10)["transaction"]
    if transaction_type == AGGREGATE:
        assert document["type"] == AGGREGATE
    document["type"], document["version"] = transaction_type, version
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *CAPACITY_IDS) == {expected}
    assert states(writer, flow, *COUNT_IDS) == {Completeness.COMPLETE}


# ---- 縮小チャンクの継続状態 -----------------------------------------------------------------


def progress_of(flow, pending=None, width=10, finality=FINALIZED):
    return ChunkProgress(
        generation_id=flow.generation_id,
        data_kind="blocks",
        scope_key=b"\x01" * 32,
        finality=finality,
        pending=pending or HeightRange(1, 20),
        width=width,
        reason="timeout",
        updated_run_id=flow.context.run_id,
    )


def stored_progress(writer, flow):
    return load_progress(writer, flow.generation_id, "blocks", FINALIZED, b"\x01" * 32)


def test_progress_keeps_unprocessed_range_until_all_is_adopted(writer):
    flow = begin(writer, FakeChain())
    current = progress_of(flow)
    save_shrunk_progress(writer, current)
    for chunk in (HeightRange(1, 10), HeightRange(11, 20)):
        after = after_success(current, chunk, flow.context.run_id, LIMITS)
        flow.adopt(chunk, FINALIZED, progress=(current, after))
        assert stored_progress(writer, flow) == (() if after is None else (after,))
        current = after
    assert current is None


def test_progress_that_would_lose_unprocessed_range_is_rejected(writer):
    flow = begin(writer, FakeChain())
    current = progress_of(flow)
    save_shrunk_progress(writer, current)
    chunk = HeightRange(1, 10)
    result = flow.acquire(chunk, FINALIZED)
    after = after_success(current, chunk, flow.context.run_id, LIMITS)
    stale = progress_of(flow, HeightRange(1, 10))
    broken = [
        (current, None),  # 11..20が残っている
        (current, replace(after, pending=HeightRange(12, 20))),
        (current, replace(after, scope_key=b"\x02" * 32)),
        (stale, None),  # 保存済みの未処理範囲と一致しない
        (progress_of(flow, HeightRange(2, 20)), after),  # チャンクの開始が未処理範囲と異なる
        (progress_of(flow, width=20), after),  # 保存した幅より広い
    ]
    before = snapshot(writer)
    for progress in broken:
        with pytest.raises(AdoptionConflict, match="progress_mismatch"):
            adopt_chunk(writer, flow.context, result, 1, progress=progress)
        assert snapshot(writer) == before
    adopt_chunk(writer, flow.context, result, 1, progress=(current, after))
    assert stored_progress(writer, flow) == (after,)


def test_progress_keeps_heights_missing_in_adopted_chunk(writer):
    """部分採用したチャンクの欠損高は未処理のまま残し、次の実行で読み直して完了する。"""
    chain = FakeChain()
    missing = {height: chain.blocks.pop(height) for height in (5, 6, 10)}
    flow = begin(writer, chain)
    current = progress_of(flow)
    save_shrunk_progress(writer, current)
    for chunk in (HeightRange(1, 10), HeightRange(11, 20)):
        after = after_success(current, chunk, flow.context.run_id, LIMITS)
        flow.adopt(chunk, FINALIZED, progress=(current, after))
        tail = [] if after is None else [after.pending]
        stored = stored_progress(writer, flow)
        assert [p.pending for p in stored] == [HeightRange(5, 6), HeightRange(10, 10), *tail]
        assert {p.width for p in stored[:2]} == {10}
        current = after

    chain.blocks.update(missing)
    later = start(writer, chain)
    for saved in stored_progress(writer, later):
        chunk = saved.pending
        resumed = start_progress(
            *(saved.generation_id, saved.data_kind, saved.scope_key, saved.finality),
            *(chunk, later.context.run_id, LIMITS, saved),
        )
        assert after_success(resumed, chunk, later.context.run_id, LIMITS) is None
        later.adopt(chunk, FINALIZED, progress=(resumed, None))
    assert stored_progress(writer, later) == ()
    assert metric(writer, later, "block.count").value == 20


@pytest.mark.parametrize("field", ["index", "totalTransactionsCount"])
def test_transaction_progress_keeps_heights_without_adopted_details(writer, field):
    """取引を対象とする進捗では、ブロックを採用しても、明細を採用できなかった高は未処理のまま残す。"""
    chain = FakeChain()
    document = (top_level(chain, 4) if field == "index" else chain.blocks[4])["meta"]
    original = document.pop(field)
    if field == "totalTransactionsCount":
        document[field] = original + 1
    flow = begin(writer, chain)
    current = replace(progress_of(flow, HeightRange(1, 10)), data_kind="transactions")
    save_shrunk_progress(writer, current)
    flow.adopt(HeightRange(1, 10), FINALIZED, progress=(current, None))
    stored = load_progress(writer, flow.generation_id, "transactions", FINALIZED, b"\x01" * 32)
    assert [item.pending for item in stored] == [HeightRange(4, 4)]
    document[field] = original
    later = start(writer, chain)
    adoption = later.adopt(HeightRange(4, 4), FINALIZED, progress=(stored[0], None))
    left = load_progress(writer, flow.generation_id, "transactions", FINALIZED, b"\x01" * 32)
    if field == "index":
        assert (4, 4, "complete") in transaction_coverage(writer, flow)
        assert not left
    else:
        # 確定済みの件数は訂正の承認まで変えられず、明細も保存していないので、未処理のまま残す。
        assert adoption.conflict_heights == (4,)
        assert (4, 4, "mismatch") in transaction_coverage(writer, flow)
        assert [item.pending for item in left] == [HeightRange(4, 4)]


@pytest.mark.parametrize("kind", ["transactions", "blocks"])
def test_progress_keeps_heights_contradicting_adopted_values(writer, kind):
    """取得時の照合を通っても、採用値と矛盾して採用しなかった高は未処理のまま残す。"""
    chain = FakeChain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 10), FINALIZED)
    target, field, other = (
        (top_level(chain, 4)["transaction"], "signerPublicKey", None)
        if kind == "transactions"
        else (chain.blocks[4]["block"], "size", 1)
    )
    original = target[field]
    target[field] = other if other is not None else type(original)(b"\x07" * 32)
    later = start(writer, chain)
    current = replace(progress_of(later, HeightRange(1, 10)), data_kind=kind)
    save_shrunk_progress(writer, current)
    adoption = later.adopt(HeightRange(1, 10), FINALIZED, progress=(current, None))
    assert adoption.conflict_heights == (4,)
    stored = load_progress(writer, flow.generation_id, kind, FINALIZED, b"\x01" * 32)
    assert [(item.pending, item.width) for item in stored] == [(HeightRange(4, 4), 10)]
    target[field] = original
    start(writer, chain).adopt(HeightRange(4, 4), FINALIZED, progress=(stored[0], None))
    assert not load_progress(writer, flow.generation_id, kind, FINALIZED, b"\x01" * 32)


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("other", ["missing", "conflict"])
@pytest.mark.parametrize("kind", ["transactions", "statements"])
def test_progress_follows_details_held_by_adopted_revision(writer, kind, other, held):
    """別の項目のために候補を採用しない高は、採用中の改訂が照合済みの明細を持つ場合だけ処理済みとする。"""
    chain = FakeChain()
    block, meta = chain.blocks[4]["block"], chain.blocks[4]["meta"]
    details, name = (
        (top_level(chain, 4)["meta"], "index")
        if kind == "transactions"
        else (meta, "statementsCount")
    )
    original = details[name]
    if not held:
        del details[name]
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 10), FINALIZED)

    def complete():
        segments = current_coverage(writer, flow.generation_id, kind, FINALIZED)
        return any(s.start <= 4 <= s.end and s.completeness == "complete" for s in segments)

    def stored():
        return load_progress(writer, flow.generation_id, kind, FINALIZED, b"\x01" * 32)

    assert complete() is held
    details[name] = original
    field = "difficulty" if other == "missing" else "size"
    value = block[field]
    if other == "missing":
        del block[field]
    else:
        block[field] = 1
    later = start(writer, chain)
    current = replace(progress_of(later, HeightRange(1, 10)), data_kind=kind)
    save_shrunk_progress(writer, current)
    later.adopt(HeightRange(1, 10), FINALIZED, progress=(current, None))
    assert complete() is held
    assert [item.pending for item in stored()] == ([] if held else [HeightRange(4, 4)])
    if not held:
        block[field] = value
        start(writer, chain).adopt(HeightRange(4, 4), FINALIZED, progress=(stored()[0], None))
        assert complete()
        assert not stored()


@pytest.mark.parametrize("saved", [HeightRange(61, 65), HeightRange(21, 65)])
def test_progress_above_retreated_ceiling_is_kept_but_not_acquired(writer, saved):
    """P後退中は、Pを超える未処理範囲を取得せずに保持し、Pが戻れば保存した幅で再開する。"""
    flow = begin(writer, FakeChain(height=70, finalized=20))
    flow.adopt(HeightRange(1, 20), FINALIZED)
    save_shrunk_progress(writer, progress_of(flow, saved, width=3, finality=PROVISIONAL))

    def stored():
        rows = load_progress(writer, flow.generation_id, "blocks", PROVISIONAL, b"\x01" * 32)
        return [(item.pending.start, item.pending.end, item.width) for item in rows]

    low = start(writer, FakeChain(height=60, finalized=20))  # P=55
    current = progress_of(low, HeightRange(21, 55), width=3, finality=PROVISIONAL)
    while current is not None:
        chunk = next_chunk(current)
        after = after_success(current, chunk, low.context.run_id, LIMITS)
        low.adopt(chunk, PROVISIONAL, progress=(current, after))
        assert stored()[-1] == (max(saved.start, 56), 65, 3)
        current = after
    kept = [(max(saved.start, 56), 65, 3)]
    assert stored() == kept

    # 保持した範囲をそのまま使っても、Pを超えては取得も採用もできない。
    rows = load_progress(writer, flow.generation_id, "blocks", PROVISIONAL, b"\x01" * 32)
    beyond = next_chunk(rows[0])
    with pytest.raises(ValueError, match="outside"):
        low.acquire(beyond, PROVISIONAL)
    result = start(writer, FakeChain(height=70, finalized=20)).acquire(beyond, PROVISIONAL)
    with pytest.raises(AdoptionConflict, match="chunk_outside_boundary"):
        adopt_chunk(writer, low.context, replace(result, run_id=low.context.run_id), 1)
    heads = "SELECT max(height) FROM block_heads WHERE finality = 'provisional'"
    assert writer.execute(heads).fetchone() == (55,)
    assert stored() == kept

    again = start(writer, FakeChain(height=70, finalized=20))  # P=65
    current = rows[0]
    while current is not None:
        chunk = next_chunk(current)
        after = after_success(current, chunk, again.context.run_id, LIMITS)
        again.adopt(chunk, PROVISIONAL, progress=(current, after))
        current = after
    assert stored() == []
    assert writer.execute(heads).fetchone() == (65,)


def test_progress_outside_current_chunk_is_not_lost(writer):
    """同じ対象の別の未処理範囲は、縮小の記録でもチャンクの採用でも失わない。"""
    flow = begin(writer, FakeChain())
    save_shrunk_progress(writer, progress_of(flow, HeightRange(1, 20)))
    save_shrunk_progress(writer, progress_of(flow, HeightRange(8, 12), width=5))
    stored = [(p.pending.start, p.pending.end, p.width) for p in stored_progress(writer, flow)]
    assert stored == [(1, 7, 10), (8, 12, 5), (13, 20, 10)]
    current = progress_of(flow, HeightRange(8, 12), width=5)
    flow.adopt(HeightRange(8, 12), FINALIZED, progress=(current, None))
    assert [p.pending for p in stored_progress(writer, flow)] == [
        HeightRange(1, 7),
        HeightRange(13, 20),
    ]


def test_progress_is_kept_when_adoption_fails(writer, monkeypatch):
    flow = begin(writer, FakeChain())
    current = progress_of(flow)
    save_shrunk_progress(writer, current)
    after = after_success(current, HeightRange(1, 10), flow.context.run_id, LIMITS)
    monkeypatch.setattr(adoption_module, "bump_data_revision", _broken)
    with pytest.raises(RuntimeError):
        flow.adopt(HeightRange(1, 10), FINALIZED, progress=(current, after))
    assert stored_progress(writer, flow) == (current,)


# ---- 15分窓の再計算待ち -------------------------------------------------------------------


def test_base_window_reports_pending_recomputation(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert not base(writer, flow, ACC_FEE).pending
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    later = start(writer, chain)
    later.adopt(HeightRange(1, 60), FINALIZED, window_limit=0)
    assert metric(writer, flow, "fee.total").pending
    assert base(writer, flow, ACC_FEE).pending
    recompute_pending(writer, later.context, later.clock.utc_ms(), 100)
    stored = base(writer, flow, ACC_FEE)
    assert not stored.pending and stored.head.completeness is Completeness.MISMATCH
    assert not metric(writer, flow, "fee.total").pending


# ---- 候補計算と書込みトランザクションの分離 ----------------------------------------------------


def test_candidates_are_computed_outside_write_transaction(writer, chain, monkeypatch):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    statements: list[str] = []
    seen: list[str] = []

    def record(original):
        def wrapped(*args, **kwargs):
            opened = [s for s in statements if s.startswith(("BEGIN", "COMMIT", "ROLLBACK"))]
            seen.append(opened[-1] if opened else "")
            return original(*args, **kwargs)

        return wrapped

    for name in ("accumulate_window", "compute_metric"):
        monkeypatch.setattr(aggregation, name, record(getattr(aggregation, name)))
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    later = start(writer, chain)
    writer.set_trace_callback(statements.append)
    try:
        later.adopt(HeightRange(1, 60), FINALIZED, window_limit=1)
        recompute_pending(writer, later.context, later.clock.utc_ms(), 100)
    finally:
        writer.set_trace_callback(None)
    assert seen and "BEGIN IMMEDIATE" not in seen
    assert metric(writer, flow, "fee.total").completeness is Completeness.MISMATCH


@pytest.mark.parametrize("change", ["heads", "settings", "boundary"])
def test_inputs_changed_before_write_are_not_adopted(writer, monkeypatch, change):
    """候補の計算後、書込み開始までに入力が変われば、候補も進捗も採用しない。"""
    chain = FakeChain(height=70, finalized=40)
    flow = begin(writer, chain, range_start=None if change == "settings" else 1)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    progress = progress_of(flow, HeightRange(21, 40), width=20)
    save_shrunk_progress(writer, progress)
    result = flow.acquire(HeightRange(21, 40), FINALIZED)
    other = start(writer, FakeChain(height=72 if change == "boundary" else 70, finalized=40))
    original = adoption_module.write_transaction
    calls: list[dict] = []

    def interleaved(connection):
        if not calls:
            calls.append({})
            if change == "heads":
                other.adopt(HeightRange(21, 25), FINALIZED)
            elif change == "settings":
                items = {"max_transactions_per_block": "fixture"}
                adopt_range(writer, chain, 1, 1, 200, {"items": items})
            else:
                recompute_pending(writer, other.context, 1, 100)
            calls[0] = snapshot(writer)
        return original(connection)

    monkeypatch.setattr(adoption_module, "write_transaction", interleaved)
    with pytest.raises(AdoptionConflict, match="input_changed"):
        adopt_chunk(writer, flow.context, result, 1, progress=(progress, None))
    assert snapshot(writer) == calls[0]
    assert stored_progress(writer, flow) == (progress,)
    # 現在の入力から計算し直せば採用できる。
    adopt_chunk(writer, flow.context, result, 1, progress=(progress, None))
    assert metric(writer, flow, "block.count").value == 40
    assert stored_progress(writer, flow) == ()
