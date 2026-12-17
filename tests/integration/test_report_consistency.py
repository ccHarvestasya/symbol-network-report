"""固定境界・設定の適用根拠・進捗・再計算待ち・書込み境界の整合の試験。

取得元は模擬チェーン、保存先は一時ディレクトリの実SQLite。30分窓FIRSTは高1..44、次の窓SECONDは
高45..104、その次のTHIRDは高105..164を含む（生成間隔30秒）。
"""

from dataclasses import replace

import pytest
from bson import Int64

from support.fake_chain import EPOCH_ADJUSTMENT, FakeChain
from support.report_flow import LIMITS, prepare, settings_candidate, start
from symbol_network_report.acquisition.boundary import ChunkProgress, after_success
from symbol_network_report.acquisition.identity import SettingsCheck
from symbol_network_report.core.identifiers import new_uuid
from symbol_network_report.core.quality import (
    Acquisition,
    Completeness,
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
    assert metric(writer, flow, "block.count", PROVISIONAL, FIRST).value == 40
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 5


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
    assert metric(writer, flow, "block.count", PROVISIONAL, SECOND).value == 16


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
    assert states(writer, flow, "block.size_total") == {Completeness.COMPLETE}
    chain.blocks[10]["block"]["size"] = 1  # 別の項目の矛盾は手数料へ波及しない
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, "block.size_total") == {Completeness.MISMATCH}
    assert states(writer, flow, *FEE_IDS) == {Completeness.COMPLETE}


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
        assert stored_progress(writer, flow) == after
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
    assert stored_progress(writer, flow).pending == HeightRange(11, 20)


def test_progress_is_kept_when_adoption_fails(writer, monkeypatch):
    flow = begin(writer, FakeChain())
    current = progress_of(flow)
    save_shrunk_progress(writer, current)
    after = after_success(current, HeightRange(1, 10), flow.context.run_id, LIMITS)
    monkeypatch.setattr(adoption_module, "bump_data_revision", _broken)
    with pytest.raises(RuntimeError):
        flow.adopt(HeightRange(1, 10), FINALIZED, progress=(current, after))
    assert stored_progress(writer, flow) == current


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
    assert stored_progress(writer, flow) == progress
    # 現在の入力から計算し直せば採用できる。
    adopt_chunk(writer, flow.context, result, 1, progress=(progress, None))
    assert metric(writer, flow, "block.count").value == 40
    assert stored_progress(writer, flow) is None
