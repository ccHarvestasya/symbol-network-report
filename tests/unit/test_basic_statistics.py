"""基礎窓中間値と基本統計の計算（P03-03〜07、統計設計2.2〜2.4/3）。"""

from dataclasses import replace
from fractions import Fraction

import pytest

from symbol_network_report.acquisition.blocks import BLOCK_IMPORTANCE, BLOCK_NEMESIS, BLOCK_NORMAL
from symbol_network_report.core.quality import Completeness, Finality
from symbol_network_report.statistics.basic import (
    CAPACITY_MISMATCH,
    CAPACITY_NOT_APPLICABLE,
    CAPACITY_UNVERIFIED,
    CAPACITY_VALID,
    EMBEDDED,
    TOP_LEVEL,
    BlockFact,
    TxFact,
    WindowInput,
    accumulate_window,
    window_quality,
)
from symbol_network_report.statistics.metrics import (
    METRICS,
    METRICS_BY_ID,
    compute_metric,
    exact_median,
    interval_classes,
)
from symbol_network_report.statistics.payload import (
    decode_accumulator,
    decode_metric_value,
    encode_accumulator,
)
from symbol_network_report.statistics.windows import (
    BASE_WINDOW_MS,
    base_window_start,
    base_windows_between,
    halves,
    standard_window_start,
)

W = BASE_WINDOW_MS


def block(height: int, ts: int | None, **overrides: object) -> BlockFact:
    values: dict[str, object] = {
        "height": height,
        "block_hash": height.to_bytes(32, "big"),
        "finality": Finality.FINALIZED,
        "block_revision_id": height,
        "revision": 1,
        "timestamp_utc_ms": ts,
        "previous_block_hash": (height - 1).to_bytes(32, "big"),
        "block_type": BLOCK_NEMESIS if height == 1 else BLOCK_NORMAL,
        "size": 400,
        "difficulty": 100,
        "fee_multiplier": 100,
        "total_fee": 20_000,
        "top_level_count": 1,
        "total_transaction_count": 1,
        "tx_counts_verified": True,
        "tx_stored": True,
        "tx_fee_verified": True,
        "capacity_status": CAPACITY_NOT_APPLICABLE if height == 1 else CAPACITY_VALID,
        "capacity_used": None if height == 1 else 1,
        "capacity_limit": None if height == 1 else 10,
    }
    values.update(overrides)
    return BlockFact(**values)  # type: ignore[arg-type]


def chain(first: int, last: int, start_ts: int, step: int = 30_000) -> list[BlockFact]:
    return [block(h, start_ts + (h - first) * step) for h in range(first, last + 1)]


def window(blocks, start=0, previous=None, following=None, transactions=None, unassigned=0):
    return WindowInput(
        start_ms=start,
        end_ms=start + W,
        blocks=tuple(blocks),
        previous=previous,
        following=following,
        span_unassigned=unassigned,
        transactions=transactions or {},
    )


def value(metric_id: str, *windows):
    merged = windows[0]
    for other in windows[1:]:
        merged = merged.merge(other)
    return METRICS_BY_ID[metric_id].compute(merged)


# ---- 窓の境界 ---------------------------------------------------------------------------------


def test_window_alignment_and_boundaries():
    assert base_window_start(W) == W  # 境界と一致する時刻は次の窓
    assert base_window_start(W - 1) == 0
    assert standard_window_start(2 * W + 5) == 2 * W
    assert halves(2 * W) == (2 * W, 3 * W)
    with pytest.raises(ValueError):
        halves(W)
    assert list(base_windows_between(10, 2 * W)) == [0, W, 2 * W]


def test_complete_window_requires_both_brackets():
    blocks = chain(10, 12, 1_000)
    quality = window_quality(window(blocks, previous=block(9, -5_000), following=block(13, W)))
    assert quality.completeness is Completeness.COMPLETE
    assert (quality.first_height, quality.last_height) == (10, 12)
    # 直後のブロックが未取得なら、さらに窓へ入るブロックがあり得る（部分）。
    awaiting = window_quality(window(blocks, previous=block(9, -5_000)))
    assert awaiting.completeness is Completeness.PARTIAL
    assert "awaiting_finalization" in awaiting.codes


def test_window_gap_link_and_order_mismatch():
    blocks = chain(10, 13, 1_000)
    del blocks[1]
    gap = window_quality(window(blocks, previous=block(9, -1), following=block(14, W)))
    assert gap.completeness is Completeness.GAP and "block_missing" in gap.codes
    blocks = chain(10, 12, 1_000)
    blocks[1] = replace(blocks[1], previous_block_hash=b"\x07" * 32)
    linked = window_quality(window(blocks, previous=block(9, -1), following=block(13, W)))
    assert linked.completeness is Completeness.MISMATCH
    late_previous = window_quality(
        window(chain(10, 12, 1_000), previous=block(9, 5), following=block(13, W))
    )
    assert "timestamp_order_mismatch" in late_previous.codes


def test_empty_window_between_adjacent_blocks_is_complete_zero():
    quality = window_quality(
        window([], start=W, previous=block(9, W - 1), following=block(10, 2 * W))
    )
    assert quality.completeness is Completeness.COMPLETE
    result = accumulate_window(
        window([], start=W, previous=block(9, W - 1), following=block(10, 2 * W))
    )
    assert value("block.count", result.blocks)[0] == 0
    assert value("block.size_mean", result.blocks)[0] is None  # 空集合の平均は未定義
    assert value("block.empty_ratio", result.blocks)[0] is None
    assert value("fee.total", result.fees)[0] == 0
    # 隣接しない前後（間に未取得の高）は完全な空とは言えない。
    gap = window_quality(window([], start=W, previous=block(8, W - 1), following=block(10, 2 * W)))
    assert gap.completeness is Completeness.GAP


def test_unassigned_time_is_gap():
    quality = window_quality(
        window(chain(10, 11, 1_000), previous=block(9, -1), following=block(12, W), unassigned=1)
    )
    assert quality.completeness is Completeness.GAP and "time_unassigned" in quality.codes


def test_genesis_window_needs_no_previous():
    blocks = chain(1, 3, 1_000)
    quality = window_quality(window(blocks, following=block(4, W)))
    assert quality.completeness is Completeness.COMPLETE


# ---- M01 --------------------------------------------------------------------------------------


def test_interval_rules():
    blocks = chain(1, 4, 1_000)
    blocks[3] = replace(blocks[3], timestamp_utc_ms=blocks[2].timestamp_utc_ms)  # 0間隔
    acc = accumulate_window(window(blocks, following=block(5, W))).blocks
    assert acc.interval_not_applicable_count == 1  # Nemesisは適用外で欠損ではない
    assert acc.interval_valid_count == 2 and acc.interval_invalid_count == 1
    assert acc.intervals == {"30000": 2}
    # 直前高は期間外でも根拠として使うが件数に入れない。
    previous = block(9, -10_000)
    acc = accumulate_window(
        window(chain(10, 11, 1_000), previous=previous, following=block(12, W))
    ).blocks
    assert acc.block_count == 2 and acc.intervals == {"11000": 1, "30000": 1}
    # 連結しない直前高とは間隔を作らない。
    acc = accumulate_window(
        window(chain(10, 11, 1_000), previous=replace(previous, block_hash=b"\x01" * 32))
    ).blocks
    assert acc.interval_valid_count == 1 and acc.interval_invalid_count == 1


def test_two_window_composition_is_exact():
    """2窓の合成は窓値の平均ではない（統計設計2.4の例）。"""
    first = [block(h, h * 1_000, difficulty=100) for h in range(10, 20)]
    second = [block(h, W + h * 1_000, difficulty=200) for h in range(20, 40)]
    a = accumulate_window(window(first, previous=block(9, 9_000)))
    b = accumulate_window(window(second, start=W, previous=first[-1]))
    assert value("difficulty.mean", a.difficulty, b.difficulty)[0] == Fraction(5000, 30)
    assert value("difficulty.latest", a.difficulty, b.difficulty)[0] == 200
    assert value("difficulty.latest", b.difficulty, a.difficulty)[0] == 200  # 合成順に依存しない
    merged = a.blocks.merge(b.blocks)
    assert merged.block_count == 30 and merged.first.height == 10 and merged.last.height == 39
    median = exact_median(merged.intervals)
    assert median == Fraction(1000)


def test_exact_median_even_and_odd():
    assert exact_median({"10": 1, "20": 1}) == 15
    assert exact_median({"10": 2, "30": 1}) == 10
    assert exact_median({"5": 1, "7": 1, "100": 2}) == Fraction(107, 2)
    assert exact_median({}) is None


def test_interval_distribution_classes():
    classes = interval_classes({"9999": 1, "10000": 2, "30000": 3, "300000": 1, "400000": 1})
    assert classes == {
        "0-10000": 1,
        "10000-30000": 2,
        "30000-60000": 3,
        "60000-120000": 0,
        "120000-300000": 0,
        "300000-": 2,
    }


def test_empty_judgement_unknown_is_not_zero():
    blocks = chain(10, 13, 1_000)
    blocks[0] = replace(blocks[0], top_level_count=0, total_transaction_count=0)
    blocks[1] = replace(blocks[1], top_level_count=0, tx_counts_verified=False)  # 矛盾判明
    blocks[2] = replace(blocks[2], top_level_count=None)
    acc = accumulate_window(window(blocks, previous=block(9, -1), following=block(14, W))).blocks
    count, state, codes, population = value("block.empty_count", acc)
    assert count == 1 and state is Completeness.PARTIAL and "empty_judgement_unknown" in codes
    ratio, *_ = value("block.empty_ratio", acc)
    assert ratio == Fraction(1, 2) and population == {"blocks": 4, "valid": 2}


def test_interval_within_period_mean_requires_continuity():
    acc = accumulate_window(window(chain(10, 13, 1_000), previous=block(9, -1))).blocks
    assert value("block.interval_within_period_mean", acc)[0] == Fraction(30)
    single = accumulate_window(window(chain(10, 10, 1_000), previous=block(9, -1))).blocks
    assert value("block.interval_within_period_mean", single)[0] is None


def test_count_by_type_keeps_unknown_codes():
    blocks = chain(10, 12, 1_000)
    blocks[1] = replace(blocks[1], block_type=0x9999)
    blocks[2] = replace(blocks[2], block_type=None)
    acc = accumulate_window(window(blocks, previous=block(9, -1))).blocks
    counts, state, *_ = value("block.count_by_type", acc)
    assert counts == {str(BLOCK_NORMAL): 1, str(0x9999): 1}
    assert state is Completeness.PARTIAL


# ---- M02 --------------------------------------------------------------------------------------


def test_difficulty_beyond_64bit_sum_and_missing_latest():
    big = 2**64 - 5
    blocks = [block(h, 1_000 * h, difficulty=big) for h in range(10, 14)]
    acc = accumulate_window(window(blocks, previous=block(9, 0))).difficulty
    assert acc.total == 4 * big > 2**64
    payload, bins = encode_accumulator(acc)
    assert payload["total"] == 4 * big
    restored = decode_accumulator(
        "difficulty.base", {k: str(v) if type(v) is int else v for k, v in payload.items()}, bins
    )
    assert restored == acc
    blocks[-1] = replace(blocks[-1], difficulty=None)
    acc = accumulate_window(window(blocks, previous=block(9, 0))).difficulty
    latest, state, *_ = value("difficulty.latest", acc)
    assert latest is None and state is Completeness.PARTIAL  # 以前の値を最終高の値にしない
    mean, state, *_ = value("difficulty.mean", acc)
    assert mean == big and state is Completeness.PARTIAL


# ---- M03 --------------------------------------------------------------------------------------


def test_transaction_counts_and_types():
    blocks = chain(10, 12, 1_000)
    blocks[0] = replace(blocks[0], top_level_count=2, total_transaction_count=4)
    transactions = {
        10: (
            TxFact(10, TOP_LEVEL, 0x4154, 20_000),
            TxFact(10, TOP_LEVEL, 0x4141, 48_000),
            TxFact(10, EMBEDDED, 0x4154, None),
            TxFact(10, EMBEDDED, 0x424D, None),
        ),
        11: (TxFact(11, TOP_LEVEL, 0x4241, 1),),
        12: (TxFact(12, TOP_LEVEL, None, 2),),
    }
    acc = accumulate_window(
        window(blocks, previous=block(9, -1), transactions=transactions)
    ).transactions
    assert value("transaction.top_level_count", acc)[0] == 4
    assert value("transaction.total_count", acc)[0] == 6
    assert value("transaction.embedded_count", acc)[0] == 2
    assert value("transaction.aggregate_complete_count", acc)[0] == 1
    assert value("transaction.aggregate_bonded_count", acc)[0] == 1
    assert value("transaction.transfer_count", acc)[0] == {TOP_LEVEL: 1, EMBEDDED: 1, "total": 2}
    by_type = value("transaction.count_by_type", acc)[0]
    assert by_type["missing"] == {TOP_LEVEL: 1, EMBEDDED: 0, "total": 1}  # 未知を既知に丸めない
    blocks[2] = replace(blocks[2], tx_stored=False)
    acc = accumulate_window(
        window(blocks, previous=block(9, -1), transactions=transactions)
    ).transactions
    assert value("transaction.transfer_count", acc)[1] is Completeness.PARTIAL


def test_capacity_weighted_utilization_and_states():
    blocks = [
        block(10, 1_000, capacity_used=5, capacity_limit=10),
        block(11, 2_000, capacity_used=10, capacity_limit=10),
        block(12, 3_000, capacity_used=0, capacity_limit=20),
        block(13, 4_000, block_type=BLOCK_IMPORTANCE, capacity_used=1, capacity_limit=40),
    ]
    acc = accumulate_window(window(blocks, previous=block(9, 0))).transactions
    assert value("transaction.capacity_utilization", acc)[0] == Fraction(16, 80)
    assert value("transaction.capacity_utilization_min", acc)[0] == 0
    assert value("transaction.capacity_utilization_max", acc)[0] == 1
    assert acc.capacity_max_height == 11 and acc.capacity_min_height == 12
    assert value("transaction.capacity_full_block_count", acc)[0] == 1
    assert value("transaction.capacity_full_block_ratio", acc)[0] == Fraction(1, 4)
    unverified = list(blocks)
    unverified[0] = replace(blocks[0], capacity_status=CAPACITY_UNVERIFIED, capacity_limit=None)
    acc = accumulate_window(window(unverified, previous=block(9, 0))).transactions
    used, state, codes, population = value("transaction.capacity_used", acc)
    assert used == 11 and state is Completeness.PARTIAL and population["valid"] == 3
    mismatch = list(blocks)
    mismatch[0] = replace(blocks[0], capacity_status=CAPACITY_MISMATCH, capacity_used=11)
    acc = accumulate_window(window(mismatch, previous=block(9, 0))).transactions
    utilization, state, codes, _ = value("transaction.capacity_utilization", acc)
    assert state is Completeness.MISMATCH and "capacity_limit_mismatch" in codes
    assert utilization == Fraction(11, 70)  # 上限超過の高は分母にも分子にも混ぜない
    empty = accumulate_window(
        window([], start=W, previous=block(9, W - 1), following=block(10, 2 * W))
    )
    assert value("transaction.capacity_utilization", empty.transactions)[0] is None
    assert value("transaction.capacity_full_block_count", empty.transactions)[0] == 0


# ---- M09 --------------------------------------------------------------------------------------


def test_fees_and_multiplier_distributions():
    blocks = chain(10, 13, 1_000)
    blocks[0] = replace(
        blocks[0], top_level_count=0, total_transaction_count=0, total_fee=0, fee_multiplier=0
    )
    blocks[1] = replace(blocks[1], fee_multiplier=250)
    blocks[2] = replace(blocks[2], tx_counts_verified=False)
    blocks[3] = replace(blocks[3], total_fee=None)
    transactions = {
        11: (TxFact(11, TOP_LEVEL, 0x4154, 50_000),),
        12: (TxFact(12, TOP_LEVEL, 0x4154, 20_000), TxFact(12, TOP_LEVEL, 0x4141, None)),
        13: (TxFact(13, TOP_LEVEL, 0x4141, 48_000),),
    }
    acc = accumulate_window(window(blocks, previous=block(9, 0), transactions=transactions)).fees
    total, state, *_ = value("fee.total", acc)
    assert total == 40_000 and state is Completeness.PARTIAL
    assert value("fee.transaction_paid_total", acc)[0] == 118_000
    mean, state, codes, population = value("fee.transaction_mean", acc)
    assert mean == Fraction(118_000, 3) and population["missing"] == 1
    assert acc.paid_total_by_type == {str(0x4141): 48_000, str(0x4154): 70_000}
    assert value("fee.multiplier_distribution_all", acc)[0] == {"0": 1, "100": 2, "250": 1}
    nonempty, state, *_ = value("fee.multiplier_distribution_nonempty", acc)
    assert nonempty == {"100": 1, "250": 1}  # 空判定不明な高は非空分布に入れない
    assert state is Completeness.PARTIAL


def test_nonempty_multiplier_distribution_tracks_missing_multiplier():
    blocks = chain(10, 12, 1_000)
    blocks[0] = replace(blocks[0], fee_multiplier=None)  # 非空と判定できるがmultiplier不明
    blocks[1] = replace(
        blocks[1], top_level_count=0, total_transaction_count=0, fee_multiplier=None
    )  # 空ブロックの欠損は非空分布に影響しない
    acc = accumulate_window(window(blocks, previous=block(9, 0), following=block(13, W))).fees
    nonempty, state, codes, population = value("fee.multiplier_distribution_nonempty", acc)
    assert nonempty == {"100": 1}
    assert state is Completeness.PARTIAL and codes == ("field_missing",)
    assert population == {"blocks": 3, "nonempty": 2, "valid": 1, "unknown": 0}
    # 合成後も欠損を引き継ぐ。
    merged = value("fee.multiplier_distribution_nonempty", acc, acc)
    assert merged[1] is Completeness.PARTIAL and merged[3]["nonempty"] == 4
    # 空判定もmultiplierも不明な高は、非空の可能性があるため不明に数える。
    blocks[0] = replace(blocks[0], top_level_count=None)
    acc = accumulate_window(window(blocks, previous=block(9, 0), following=block(13, W))).fees
    _, state, codes, population = value("fee.multiplier_distribution_nonempty", acc)
    assert state is Completeness.PARTIAL and codes == ("empty_judgement_unknown",)
    assert population == {"blocks": 3, "nonempty": 1, "valid": 1, "unknown": 1}
    # 空ブロックだけが欠損なら非空分布は完全。
    blocks[0] = block(10, 1_000)
    acc = accumulate_window(window(blocks, previous=block(9, 0), following=block(13, W))).fees
    assert value("fee.multiplier_distribution_nonempty", acc)[1] is Completeness.COMPLETE
    assert value("fee.multiplier_distribution_all", acc)[1] is Completeness.PARTIAL


def test_fee_mismatch_is_reported():
    blocks = chain(10, 10, 1_000)
    blocks[0] = replace(blocks[0], tx_fee_verified=False)
    acc = accumulate_window(
        window(blocks, previous=block(9, 0), transactions={10: (TxFact(10, TOP_LEVEL, 0x4154, 5),)})
    ).fees
    assert value("fee.transaction_paid_total", acc)[1] is Completeness.MISMATCH


# ---- 保存形式と指標 ---------------------------------------------------------------------------


@pytest.mark.parametrize("part", ["blocks", "difficulty", "transactions", "fees"])
def test_accumulator_payload_roundtrip(part):
    from symbol_network_report.core.canonical import canonical_json
    from symbol_network_report.storage.codec import load_json

    blocks = chain(10, 14, 1_000)
    blocks[2] = replace(blocks[2], capacity_used=10)
    blocks[3] = replace(blocks[3], conflicts=frozenset({"size", "total_fee"}))
    transactions = {10: (TxFact(10, TOP_LEVEL, 0x4154, 5), TxFact(10, EMBEDDED, None, None))}
    result = accumulate_window(window(blocks, previous=block(9, 0), transactions=transactions))
    accumulator = {
        "blocks": "block.base",
        "difficulty": "difficulty.base",
        "transactions": "transaction.base",
        "fees": "fee.base",
    }[part]
    original = getattr(result, part)
    assert original.merge(original).conflicts == {"size": 2, "total_fee": 2}
    payload, bins = encode_accumulator(original)
    stored = load_json(canonical_json(payload).decode())  # DBと同じ正準JSONを通す
    assert decode_accumulator(accumulator, stored, bins) == original
    with pytest.raises(ValueError):
        decode_accumulator(accumulator, {**stored, "extra": "1"}, bins)


def test_metric_catalog_and_value_codec():
    ids = [m.metric_id for m in METRICS]
    assert len(ids) == len(set(ids))
    for metric in METRICS:
        assert metric.digest == METRICS_BY_ID[metric.metric_id].digest
    assert decode_metric_value("rational", {"numerator": "1", "denominator": "3"}) == Fraction(1, 3)
    assert decode_metric_value("integer", None) is None
    assert decode_metric_value("nested_integer_map", {"16724": {"total": "2"}}) == {
        "16724": {"total": 2}
    }


def test_window_quality_propagates_to_metric():
    acc = accumulate_window(window(chain(10, 11, 1_000), previous=block(9, -1))).blocks
    result = compute_metric(
        METRICS_BY_ID["block.count"],
        acc,
        (Completeness.COMPLETE, Completeness.PARTIAL),
        ("awaiting_finalization",),
    )
    assert result.value == 2 and result.completeness is Completeness.PARTIAL
    assert result.codes == ("awaiting_finalization",)


@pytest.mark.parametrize(
    "state",
    [
        Completeness.PARTIAL,
        Completeness.GAP,
        Completeness.UNVERIFIED,
        Completeness.MISMATCH,
        Completeness.NOT_COMPUTABLE,
    ],
)
def test_interval_within_period_mean_is_null_when_period_is_incomplete(state):
    definition = METRICS_BY_ID["block.interval_within_period_mean"]
    acc = accumulate_window(window(chain(10, 13, 1_000), previous=block(9, -29_000))).blocks
    complete = compute_metric(definition, acc, (Completeness.COMPLETE, Completeness.COMPLETE), ())
    assert complete.value == Fraction(30) and complete.completeness is Completeness.COMPLETE
    # 期間の完全性・連続性・時刻順を確認できなければ端点差を返さない（統計設計3.2）。
    result = compute_metric(definition, acc, (Completeness.COMPLETE, state), ("block_missing",))
    assert result.value is None and result.completeness is state
    assert result.codes == ("block_missing",) and result.population == {"blocks": 4}
    # 通常の生成間隔は有効部分の値を返す。
    mean = compute_metric(METRICS_BY_ID["block.interval_mean"], acc, (state,), ())
    assert mean.value == 30_000 and mean.completeness is state
