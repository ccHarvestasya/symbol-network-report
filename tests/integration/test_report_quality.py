"""品質判定・矛盾の明示・部分取得・再取得の回帰試験。

取得元は模擬チェーン、保存先は一時ディレクトリの実SQLite。窓FIRSTは高1..44を含む完全な30分窓。
"""

import pytest
from bson import Int64

from support.fake_chain import EPOCH_ADJUSTMENT, FakeChain, h32
from support.report_flow import prepare, settings_candidate, start
from symbol_network_report.core.quality import Completeness, Finality
from symbol_network_report.core.ranges import HeightRange
from symbol_network_report.operations.aggregation import read_base_window, read_standard_metric
from symbol_network_report.statistics.metrics import (
    ACC_BLOCK,
    ACC_DIFFICULTY,
    ACC_FEE,
    ACC_TRANSACTION,
)
from symbol_network_report.storage.chain import adopt_settings_range, save_settings_candidate
from symbol_network_report.storage.progress import current_coverage, list_pending, load_cursor
from symbol_network_report.storage.transaction import write_transaction

FINALIZED, PROVISIONAL = Finality.FINALIZED, Finality.PROVISIONAL
FIRST = EPOCH_ADJUSTMENT * 1000 // 1_800_000 * 1_800_000
CONFLICT = "adopted_value_conflict"


@pytest.fixture
def chain():
    return FakeChain(height=120, finalized=110)


def begin(writer, chain, **kwargs):
    return start(writer, chain, prepare(writer, chain, **kwargs))


def metric(writer, flow, metric_id, finality=FINALIZED, start_ms=FIRST):
    return read_standard_metric(writer, flow.generation_id, metric_id, finality, start_ms)


def states(writer, flow, *metric_ids):
    return {metric(writer, flow, metric_id).completeness for metric_id in metric_ids}


def top_level(chain, height):
    return next(
        t
        for t in chain.transactions
        if int(t["meta"]["height"]) == height and "aggregateId" not in t["meta"]
    )


def coverage(writer, flow, data_kind, finality=FINALIZED):
    return {
        height: segment.completeness
        for segment in current_coverage(writer, flow.generation_id, data_kind, finality)
        for height in range(segment.start, segment.end + 1)
    }


def stored_details(writer, finality=FINALIZED):
    """採用headの改訂に、取引明細が完全に保存されている高さと件数。"""
    return {
        row[0]: row[2]
        for row in writer.execute(
            "SELECT h.height, json_extract(r.evidence_json, '$.transactions.stored'), "
            "(SELECT count(*) FROM transactions t WHERE t.block_revision_id = r.block_revision_id) "
            "FROM block_heads h JOIN block_revisions r USING (block_revision_id) "
            "WHERE h.finality = ?",
            (finality.value,),
        )
        if row[1]
    }


def counts(writer):
    return tuple(
        writer.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("block_revisions", "transactions", "aggregate_revisions")
    )


def reorganize(chain, first):
    """高first以降のブロックhashを置き換える（内容は同じ）。"""
    for height in range(first, chain.height + 1):
        document = chain.blocks[height]
        document["meta"]["hash"] = h32("reorganized", height)
        document["block"]["previousBlockHash"] = chain.hash(height - 1)


# ---- 品質判定 ---------------------------------------------------------------------


@pytest.mark.parametrize("block_type", [None, 0x9999])
def test_capacity_is_partial_when_block_type_is_unknown(writer, chain, block_type):
    if block_type is None:
        chain.blocks[10]["block"].pop("type")
    else:
        chain.blocks[10]["block"]["type"] = block_type
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    used = metric(writer, flow, "transaction.capacity_used")
    assert used.completeness is Completeness.PARTIAL and "capacity_unverified" in used.codes
    # Nemesisだけが適用外。判定できないブロックは対象に数える。
    assert (used.population["eligible"], used.population["valid"]) == (43, 42)
    assert used.population["not_applicable"] == 1
    assert states(writer, flow, "block.count", "transaction.total_count") == {Completeness.COMPLETE}


def test_paid_fee_is_unverified_without_block_fee(writer, chain):
    chain.blocks[10]["meta"].pop("totalFee")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    for metric_id in ("fee.transaction_paid_total", "fee.transaction_mean"):
        paid = metric(writer, flow, metric_id)
        assert paid.completeness is Completeness.UNVERIFIED and "fee_unverified" in paid.codes
        assert paid.value is not None and paid.population["fee_unverified_blocks"] == 1
    assert metric(writer, flow, "fee.total").completeness is Completeness.PARTIAL
    assert states(writer, flow, "fee.multiplier_distribution_all") == {Completeness.COMPLETE}


def test_transaction_count_is_unverified_when_rows_cannot_be_checked(writer, chain):
    top_level(chain, 10)["meta"].pop("index")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    for metric_id in (
        "transaction.top_level_count",
        "transaction.embedded_count",
        "transaction.total_count",
    ):
        count = metric(writer, flow, metric_id)
        assert count.completeness is Completeness.UNVERIFIED
        assert count.codes == ("coverage_unverified",)
        assert (count.population["valid"], count.population["verified"]) == (44, 43)
    # 空判定はブロックメタデータ由来で、取引の取得不良だけでは無効にしない（統計設計3.2）。
    assert states(writer, flow, "block.empty_count") == {Completeness.COMPLETE}


def test_missing_inputs_are_null_not_zero(writer, chain):
    for document in chain.blocks.values():
        document["meta"].pop("totalFee")
        document["block"].pop("size")
        document["block"].pop("feeMultiplier")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    for metric_id in (
        "fee.total",
        "block.size_total",
        "fee.transaction_paid_total",
        "fee.multiplier_distribution_all",
        "fee.multiplier_distribution_nonempty",
    ):
        stored = metric(writer, flow, metric_id)
        assert stored.value is None, metric_id
        assert stored.completeness is not Completeness.COMPLETE and stored.codes
        assert stored.population["blocks"] == 44 and stored.population["valid"] == 0


def test_window_without_any_acquired_block_is_null(writer):
    chain = FakeChain(height=200, finalized=190)
    flow = begin(writer, chain)
    for height in range(40, 125):
        del chain.blocks[height]
    chain.transactions[:] = [
        t for t in chain.transactions if not 40 <= int(t["meta"]["height"]) < 125
    ]
    flow = start(writer, chain)
    flow.adopt(HeightRange(1, 180), FINALIZED)
    for metric_id in (
        "block.count",
        "block.empty_count",
        "block.count_by_type",
        "fee.total",
        "transaction.top_level_count",
        "transaction.capacity_used",
    ):
        stored = metric(writer, flow, metric_id, start_ms=FIRST + 1_800_000)
        assert stored.value is None, metric_id
        assert stored.completeness is Completeness.GAP and "block_missing" in stored.codes
    # 一部でも取得できた窓は、有効部分の値を示す。
    assert metric(writer, flow, "block.count").value == 39


def test_count_reason_distinguishes_missing_field_from_mismatch(writer, chain):
    chain.blocks[10]["meta"].pop("transactionsCount")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    missing = metric(writer, flow, "transaction.top_level_count")
    assert missing.completeness is Completeness.PARTIAL and missing.codes == ("field_missing",)


def test_count_reason_for_real_mismatch(writer, chain):
    chain.blocks[12]["meta"]["transactionsCount"] = 3  # 実際のトップレベル取引は2件
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    mismatch = metric(writer, flow, "transaction.top_level_count")
    assert mismatch.completeness is Completeness.PARTIAL
    assert mismatch.codes == ("transaction_count_mismatch",)


# ---- 一時的な取得失敗と確定根拠の矛盾 -----------------------------------------------------


def test_finalized_contradiction_is_reported_and_value_is_kept(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    total = metric(writer, flow, "fee.total").value
    paid = metric(writer, flow, "fee.transaction_paid_total").value
    original = chain.blocks[10]["meta"]["totalFee"]

    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    adoption = start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == (10,)
    for metric_id, value in (("fee.total", total), ("fee.transaction_paid_total", paid)):
        stored = metric(writer, flow, metric_id)
        # 承認のない訂正はしない（値は維持）。ただし正常値とは示さない。
        assert stored.value == value
        assert stored.completeness is Completeness.MISMATCH and CONFLICT in stored.codes
        assert not stored.pending
    # 矛盾した項目に依存しない指標には波及させない。
    assert states(
        writer,
        flow,
        "block.count",
        "block.size_total",
        "difficulty.mean",
        "transaction.total_count",
        "transaction.capacity_used",
        "fee.multiplier_distribution_all",
    ) == {Completeness.COMPLETE}

    # 同じ矛盾の再取得では改訂を増やさない。
    before = counts(writer)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert counts(writer) == before
    # 矛盾確認後の部分取得は、矛盾の記録を消さない。
    chain.blocks[10]["meta"].pop("totalFee")
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert metric(writer, flow, "fee.total").completeness is Completeness.MISMATCH
    # 保存済みの値と完全に一致する再取得で、矛盾が解消する。
    chain.blocks[10]["meta"]["totalFee"] = original
    assert start(writer, chain).adopt(HeightRange(1, 60), FINALIZED).conflict_heights == ()
    assert states(writer, flow, "fee.total", "fee.transaction_paid_total") == {
        Completeness.COMPLETE
    }
    assert metric(writer, flow, "fee.total").value == total


def test_finalized_temporary_failure_keeps_complete_values(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    ids = ("fee.total", "fee.transaction_paid_total", "transaction.transfer_count")
    before = [metric(writer, flow, metric_id) for metric_id in ids]
    revisions = counts(writer)
    chain.blocks[16]["meta"].pop("totalFee")
    top_level(chain, 10)["meta"].pop("index")
    # 読めない行のために親子・indexを照合できない場合も、矛盾ではなく照合不能。
    top_level(chain, 12)["meta"].pop("index")
    top_level(chain, 14)["transaction"].pop("size")
    adoption = start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == ()
    assert [metric(writer, flow, metric_id) for metric_id in ids] == before
    assert counts(writer) == revisions
    assert set(coverage(writer, flow, "transactions").values()) == {"complete"}


def test_finalized_transaction_set_contradiction(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    details = stored_details(writer)
    before = metric(writer, flow, "transaction.transfer_count").value
    chain.transactions.remove(top_level(chain, 10))  # 件数照合が成立しない取引集合
    adoption = start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == (10,)
    transfers = metric(writer, flow, "transaction.transfer_count")
    assert transfers.value == before and transfers.completeness is Completeness.MISMATCH
    assert states(writer, flow, "fee.total", "block.size_total") == {Completeness.COMPLETE}
    assert stored_details(writer) == details  # 採用済み明細を失わない
    marks = coverage(writer, flow, "transactions")
    assert marks[10] == "mismatch" and marks[9] == marks[11] == "complete"


def test_finalized_transaction_value_contradiction(writer, chain):
    """件数が一致していても、保存済み取引と値が異なれば矛盾として示す。"""
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    before = metric(writer, flow, "transaction.count_by_type").value
    top_level(chain, 10)["transaction"]["type"] = 0x4148
    adoption = start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == (10,)
    by_type = metric(writer, flow, "transaction.count_by_type")
    assert by_type.value == before and by_type.completeness is Completeness.MISMATCH
    assert coverage(writer, flow, "transactions")[10] == "mismatch"


def test_finalized_timestamp_contradiction_marks_windows(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    chain.blocks[10]["block"]["timestamp"] = Int64(10 * 30_000 + 1)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    count = metric(writer, flow, "block.count")
    assert count.value == 44 and count.completeness is Completeness.MISMATCH
    assert CONFLICT in count.codes
    period = metric(writer, flow, "block.interval_within_period_mean")
    assert period.value is None and period.completeness is Completeness.MISMATCH


def test_finalized_supplement_is_adopted(writer, chain):
    original = chain.blocks[10]["meta"].pop("totalFee")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    chain.blocks[10]["meta"]["totalFee"] = original
    assert start(writer, chain).adopt(HeightRange(1, 60), FINALIZED).conflict_heights == ()
    assert states(writer, flow, "fee.total", "fee.transaction_paid_total") == {
        Completeness.COMPLETE
    }


# ---- ブロック手数料と取引別実支払の照合不一致 ------------------------------------------------------

FEE_IDS = ("fee.total", "fee.transaction_paid_total", "fee.transaction_mean")
MULTIPLIER_IDS = ("fee.multiplier_distribution_all", "fee.multiplier_distribution_nonempty")


def base(writer, flow, accumulator=ACC_FEE, half=0, finality=FINALIZED):
    """15分基礎窓の (完全性, 理由コード, 中間値)。高10は前半の窓に入る。"""
    head, value, _ = read_base_window(
        writer, flow.generation_id, accumulator, finality, FIRST + half * 900_000
    )
    return head.completeness, tuple(head.coverage["codes"]), value


def stored_fee(writer, height, finality=FINALIZED):
    return writer.execute(
        "SELECT r.total_fee FROM block_heads h JOIN block_revisions r USING (block_revision_id) "
        "WHERE h.height = ? AND h.finality = ?",
        (height, finality.value),
    ).fetchone()[0]


def test_initial_fee_mismatch_reaches_both_windows_without_correction(writer, chain):
    original = int(chain.blocks[10]["meta"]["totalFee"])
    raw_total = sum(int(chain.blocks[h]["meta"]["totalFee"]) for h in range(1, 45))
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    flow = begin(writer, chain)
    adoption = flow.adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == ()  # 採用済みの値との矛盾ではない
    for metric_id in FEE_IDS:
        fee = metric(writer, flow, metric_id)
        assert fee.completeness is Completeness.MISMATCH and fee.codes == ("fee_mismatch",)
        assert fee.population["fee_mismatch_blocks"] == 1 and not fee.pending
    # どちらの原値も、もう一方で補正・置換しない。
    assert metric(writer, flow, "fee.total").value == raw_total - original + 7
    assert metric(writer, flow, "fee.transaction_paid_total").value == raw_total
    assert int(stored_fee(writer, 10)) == 7
    # 15分窓は不一致を含む窓だけ、手数料の中間値だけを不一致にする。
    state, codes, fees = base(writer, flow)
    assert state is Completeness.MISMATCH and codes == ("fee_mismatch",)
    assert fees.fee_mismatch_block_count == 1
    assert base(writer, flow, half=1)[:2] == (Completeness.COMPLETE, ())
    for accumulator in (ACC_BLOCK, ACC_DIFFICULTY, ACC_TRANSACTION):
        assert base(writer, flow, accumulator)[:2] == (Completeness.COMPLETE, ())
    # 照合に依存しない指標には波及させない。
    assert states(writer, flow, *MULTIPLIER_IDS, "block.count", "transaction.total_count") == {
        Completeness.COMPLETE
    }


def test_fee_mismatch_is_reported_together_with_missing_fee(writer, chain):
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    chain.blocks[12]["meta"].pop("totalFee")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    total = metric(writer, flow, "fee.total")
    assert total.completeness is Completeness.MISMATCH
    assert set(total.codes) == {"field_missing", "fee_mismatch"}


def test_unverifiable_fee_does_not_invalidate_block_fee(writer, chain):
    """照合できないだけならブロック原値は有効。未照合の件数は記録する（統計設計3.5）。"""
    chain.blocks[10]["block"].pop("feeMultiplier")
    top_level(chain, 12)["meta"].pop("index")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    total = metric(writer, flow, "fee.total")
    assert (total.completeness, total.codes) == (Completeness.COMPLETE, ())
    assert (total.population["detail_blocks"], total.population["fee_unverified_blocks"]) == (43, 1)
    assert base(writer, flow)[0] is Completeness.COMPLETE


@pytest.mark.parametrize("changed", ["total_fee", "size", "multiplier"])
def test_refetched_fee_mismatch_is_detected_and_released(writer, chain, changed):
    """再取得で照合の不一致を確認したら、どの入力が変わっても総和と実支払をともに不一致にする。"""
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    before = {metric_id: metric(writer, flow, metric_id).value for metric_id in FEE_IDS}
    document, key = {
        "total_fee": (chain.blocks[10]["meta"], "totalFee"),
        "size": (top_level(chain, 10)["transaction"], "size"),
        "multiplier": (chain.blocks[10]["block"], "feeMultiplier"),
    }[changed]
    original = document[key]
    document[key] = type(original)(int(original) + 1)
    adoption = start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert adoption.conflict_heights == (10,)
    for metric_id in FEE_IDS:
        fee = metric(writer, flow, metric_id)
        assert fee.value == before[metric_id]
        assert fee.completeness is Completeness.MISMATCH and CONFLICT in fee.codes
    state, codes, _ = base(writer, flow)
    assert state is Completeness.MISMATCH and CONFLICT in codes
    assert base(writer, flow, half=1)[0] is Completeness.COMPLETE
    revisions = counts(writer)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert counts(writer) == revisions
    # 照合できない部分取得では解除しない。
    removed = document.pop(key)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert states(writer, flow, *FEE_IDS) == {Completeness.MISMATCH}
    assert base(writer, flow)[0] is Completeness.MISMATCH
    # 保存済みの値と一致し、照合も成立した再取得で両方の窓を解除する。
    document[key] = type(removed)(int(original))
    assert start(writer, chain).adopt(HeightRange(1, 60), FINALIZED).conflict_heights == ()
    assert states(writer, flow, *FEE_IDS) == {Completeness.COMPLETE}
    assert {metric_id: metric(writer, flow, metric_id).value for metric_id in FEE_IDS} == before
    assert base(writer, flow)[:2] == (Completeness.COMPLETE, ())


def test_supplement_that_enables_reconciliation_detects_mismatch(writer, chain):
    """初回は照合できず、不足項目の補完で初めて不一致が分かる場合。"""
    chain.blocks[10]["meta"].pop("totalFee")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert metric(writer, flow, "fee.total").completeness is Completeness.PARTIAL
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    assert start(writer, chain).adopt(HeightRange(1, 60), FINALIZED).conflict_heights == ()
    for metric_id in FEE_IDS:
        fee = metric(writer, flow, metric_id)
        assert fee.completeness is Completeness.MISMATCH and fee.codes == ("fee_mismatch",)
    assert base(writer, flow)[0] is Completeness.MISMATCH


def test_finalized_initial_fee_mismatch_is_not_released_without_approval(writer, chain):
    """確定済みの不一致は、取得元が照合の成立する値に変わっても自動で訂正・解除しない。"""
    original = chain.blocks[10]["meta"]["totalFee"]
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    before, revisions = metric(writer, flow, "fee.total"), counts(writer)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert metric(writer, flow, "fee.total") == before and counts(writer) == revisions

    chain.blocks[10]["meta"]["totalFee"] = original
    assert start(writer, chain).adopt(HeightRange(1, 60), FINALIZED).conflict_heights == (10,)
    total = metric(writer, flow, "fee.total")
    assert total.value == before.value and int(stored_fee(writer, 10)) == 7
    assert total.completeness is Completeness.MISMATCH
    assert set(total.codes) == {"fee_mismatch", CONFLICT}
    assert set(base(writer, flow)[1]) == {"fee_mismatch", CONFLICT}

    # 元の値の再取得では矛盾の記録だけが消え、照合の不一致は残る。
    chain.blocks[10]["meta"]["totalFee"] = Int64(7)
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    total = metric(writer, flow, "fee.total")
    assert (total.completeness, total.codes) == (Completeness.MISMATCH, ("fee_mismatch",))


def test_provisional_fee_mismatch_is_released_by_reconciled_refetch(writer):
    """暫定は最新の見え方なので、照合の成立する再取得で解除する。部分取得では解除しない。"""
    chain = FakeChain()
    original = chain.blocks[22]["meta"]["totalFee"]
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    expected = metric(writer, flow, "fee.total", PROVISIONAL)
    assert "fee_mismatch" not in expected.codes

    chain.blocks[22]["meta"]["totalFee"] = Int64(7)
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    total = metric(writer, flow, "fee.total", PROVISIONAL)
    assert total.completeness is Completeness.MISMATCH and "fee_mismatch" in total.codes
    assert total.value == expected.value - int(original) + 7
    # 高22は後半の15分窓に入る。確定系列には影響しない。
    assert base(writer, flow, half=1, finality=PROVISIONAL)[0] is Completeness.MISMATCH
    assert "fee_mismatch" not in metric(writer, flow, "fee.total").codes

    chain.blocks[22]["meta"].pop("totalFee")
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    assert "fee_mismatch" in metric(writer, flow, "fee.total", PROVISIONAL).codes

    chain.blocks[22]["meta"]["totalFee"] = original
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    total = metric(writer, flow, "fee.total", PROVISIONAL)
    assert (total.value, total.completeness, total.codes) == (
        expected.value,
        expected.completeness,
        expected.codes,
    )
    assert "fee_mismatch" not in base(writer, flow, half=1, finality=PROVISIONAL)[1]


def test_provisional_fee_mismatch_is_released_by_reconciled_finalization(writer):
    chain = FakeChain()
    chain.blocks[22]["meta"]["totalFee"] = Int64(7)
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    assert "fee_mismatch" in metric(writer, flow, "fee.total", PROVISIONAL).codes
    later = FakeChain(finalized=25)
    adoption = start(writer, later).adopt(HeightRange(21, 25), FINALIZED)
    assert adoption.conflict_heights == ()
    for finality in (FINALIZED, PROVISIONAL):
        assert "fee_mismatch" not in metric(writer, flow, "fee.total", finality).codes
        assert "fee_mismatch" not in base(writer, flow, half=1, finality=finality)[1]


# ---- 暫定の部分取得・再取得でのcoverageと明細の整合 -----------------------------------------


def assert_details_match_coverage(writer, flow, finality):
    marks = coverage(writer, flow, "transactions", finality)
    complete = {height for height, state in marks.items() if state == "complete"}
    assert set(stored_details(writer, finality)) == complete


def test_provisional_partial_refetch_keeps_same_block_details(writer):
    chain = FakeChain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    before = metric(writer, flow, "transaction.transfer_count", PROVISIONAL)
    top_level(chain, 24)["meta"].pop("index")
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    # 同じhashのブロックなので、一時的に欠けた取得で既存の有効範囲を縮めない。
    after = metric(writer, flow, "transaction.transfer_count", PROVISIONAL)
    assert (after.value, after.codes) == (before.value, before.codes)
    assert_details_match_coverage(writer, flow, PROVISIONAL)
    assert coverage(writer, flow, "transactions", PROVISIONAL)[24] == "complete"


def test_provisional_reorganization_with_partial_details(writer):
    chain = FakeChain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    reorganize(chain, 22)
    row = top_level(chain, 22)
    index = row["meta"].pop("index")
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    # 別hashへ置換した高22は明細がない。旧ブロックの完全なcoverageを残さない。
    assert coverage(writer, flow, "transactions", PROVISIONAL)[22] == "unverified"
    assert_details_match_coverage(writer, flow, PROVISIONAL)
    # 正常な再取得で回復する。
    row["meta"]["index"] = index
    start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    assert set(coverage(writer, flow, "transactions", PROVISIONAL).values()) == {"complete"}
    assert_details_match_coverage(writer, flow, PROVISIONAL)


def test_provisional_contradiction_uses_latest_view(writer):
    chain = FakeChain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    chain.transactions.remove(top_level(chain, 22))
    adoption = start(writer, chain).adopt(HeightRange(21, 25), PROVISIONAL)
    assert adoption.conflict_heights == ()  # 暫定は承認を要する訂正ではない
    assert coverage(writer, flow, "transactions", PROVISIONAL)[22] == "mismatch"
    assert_details_match_coverage(writer, flow, PROVISIONAL)


@pytest.mark.parametrize("finality", [FINALIZED, PROVISIONAL])
def test_kept_revision_does_not_gain_coverage_of_discarded_candidate(writer, finality):
    """候補を採用しなかった高では、候補だけが満たす種別のcoverageも採用しない。"""
    chain = FakeChain()
    chunk = HeightRange(1, 20) if finality is FINALIZED else HeightRange(21, 25)
    height = chunk.end - 1 if chunk.end % 2 else chunk.end - 2
    statements = chain.blocks[height]["meta"].pop("statementsCount")
    flow = begin(writer, chain)
    flow.adopt(chunk, finality)
    assert coverage(writer, flow, "statements", finality)[height] != "complete"
    chain.blocks[height]["meta"]["statementsCount"] = statements
    row = top_level(chain, height)
    index = row["meta"].pop("index")
    start(writer, chain).adopt(chunk, finality)
    assert coverage(writer, flow, "statements", finality)[height] != "complete"
    assert_details_match_coverage(writer, flow, finality)
    row["meta"]["index"] = index
    start(writer, chain).adopt(chunk, finality)
    assert coverage(writer, flow, "statements", finality)[height] == "complete"


# ---- 設定版の追加と改訂の同一性 -----------------------------------------------------------


def settings_evidence(writer, height):
    return writer.execute(
        "SELECT json_extract(r.evidence_json, '$.settings.version'), "
        "json_extract(r.evidence_json, '$.settings.epoch_version'), r.settings_version "
        "FROM block_heads h JOIN block_revisions r USING (block_revision_id) WHERE h.height = ?",
        (height,),
    ).fetchone()


def test_unrelated_settings_version_does_not_add_revisions(writer):
    chain = FakeChain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 20), FINALIZED)
    flow.adopt(HeightRange(21, 25), PROVISIONAL)
    before = counts(writer)
    with write_transaction(writer):
        version = save_settings_candidate(
            writer, settings_candidate(chain, max_transactions_per_block=7_000)
        )
    assert version == 2
    rerun = start(writer, chain)
    rerun.adopt(HeightRange(1, 20), FINALIZED)
    rerun.adopt(HeightRange(21, 25), PROVISIONAL)
    assert counts(writer) == before
    # 実際に適用した設定の根拠は残る。
    assert settings_evidence(writer, 10) == ("1", "1", 1)


def test_newly_applied_settings_are_recorded_as_evidence(writer, chain):
    """適用範囲が確認された設定は意味のある根拠の変化なので、新しい改訂になる。"""
    flow = begin(writer, chain, range_start=None)
    flow.adopt(HeightRange(1, 60), FINALIZED)
    assert settings_evidence(writer, 10) == (None, "1", None)
    assert metric(writer, flow, "transaction.capacity_used").value is None
    with write_transaction(writer):
        version = save_settings_candidate(
            writer, settings_candidate(chain, max_transactions_per_block=7_000)
        )
        adopt_settings_range(
            writer,
            flow.generation_id,
            version,
            1,
            None,
            {"open_end_evidence": "fixture", "items": {"max_transactions_per_block": "fixture"}},
            1,
            run_id=flow.context.run_id,
        )
    start(writer, chain).adopt(HeightRange(1, 60), FINALIZED)
    assert settings_evidence(writer, 10) == ("2", "1", 2)
    assert states(writer, flow, "transaction.capacity_used") == {Completeness.COMPLETE}


def test_epoch_version_is_recorded_only_when_applied(writer):
    chain = FakeChain()
    flow = begin(writer, chain)
    flow.adopt(HeightRange(1, 5), FINALIZED, epoch=None)
    assert settings_evidence(writer, 3) == ("1", None, 1)


# ---- 時刻未帰属の待ち --------------------------------------------------------------------


def assignments(writer, flow):
    return [
        (int(p.target["start_height"]), int(p.target["end_height"]))
        for p in list_pending(writer, flow.generation_id, "window_assignment")
    ]


def test_time_assignment_pending_is_resolved_by_partial_refetches(writer):
    chain = FakeChain()
    flow = begin(writer, chain, settings=settings_candidate(chain, epoch_adjustment_seconds=None))
    flow.adopt(HeightRange(1, 10), FINALIZED, epoch=None)
    flow.adopt(HeightRange(1, 10), FINALIZED, epoch=None)  # 再取得で重複しない
    assert assignments(writer, flow) == [(1, 10)]
    with write_transaction(writer):
        save_settings_candidate(writer, settings_candidate(chain))
    rerun = start(writer, chain)
    rerun.adopt(HeightRange(4, 6), FINALIZED)
    assert sorted(assignments(writer, flow)) == [(1, 3), (7, 10)]
    rerun.adopt(HeightRange(5, 8), FINALIZED)
    assert sorted(assignments(writer, flow)) == [(1, 3), (9, 10)]
    rerun.adopt(HeightRange(1, 10), FINALIZED)
    assert assignments(writer, flow) == []
    assert metric(writer, flow, "block.count").value == 10


# ---- 途中開始のカーソル ------------------------------------------------------------------


def cursor(writer, flow, data_kind="blocks"):
    found = load_cursor(writer, flow.generation_id, data_kind)
    return None if found is None else (found.origin_height, found.contiguous_height)


def test_cursor_origin_is_first_collected_height(writer, chain):
    flow = begin(writer, chain)
    flow.adopt(HeightRange(5, 10), FINALIZED)
    # 開始高より前との接続は対象範囲外なので、開始高から進める。
    assert cursor(writer, flow) == (5, 10)
    assert coverage(writer, flow, "blocks")[5] == "unverified"
    flow.adopt(HeightRange(11, 20), FINALIZED)
    assert cursor(writer, flow) == (5, 20)
    assert cursor(writer, flow, "transactions") == cursor(writer, flow, "statements") == (5, 20)
    flow.adopt(HeightRange(1, 4), FINALIZED)  # 後方補完は連続性の確認後に開始高を広げる
    assert cursor(writer, flow) == (1, 20)
    assert set(coverage(writer, flow, "blocks").values()) == {"complete"}


def test_cursor_does_not_skip_missing_origin(writer, chain):
    begin(writer, chain)
    missing = chain.blocks.pop(5)
    flow = start(writer, chain)
    flow.adopt(HeightRange(5, 10), FINALIZED)
    assert cursor(writer, flow) == (5, None)
    flow.adopt(HeightRange(11, 20), FINALIZED)
    assert cursor(writer, flow) == (5, None)  # 先頭の欠損を越えて開始高をずらさない
    chain.blocks[5] = missing
    rerun = start(writer, chain)
    rerun.adopt(HeightRange(5, 5), FINALIZED)
    assert cursor(writer, rerun) == (5, 20)


def test_cursor_of_partial_transactions_waits_at_origin(writer, chain):
    row = top_level(chain, 6)
    index = row["meta"].pop("index")
    flow = begin(writer, chain)
    flow.adopt(HeightRange(6, 10), FINALIZED)
    flow.adopt(HeightRange(11, 20), FINALIZED)
    assert cursor(writer, flow) == (6, 20)
    assert cursor(writer, flow, "transactions") == (6, None)
    row["meta"]["index"] = index
    start(writer, chain).adopt(HeightRange(6, 8), FINALIZED)
    assert cursor(writer, flow, "transactions") == (6, 20)
