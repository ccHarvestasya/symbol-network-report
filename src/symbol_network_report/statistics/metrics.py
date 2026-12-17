"""基本統計の指標カタログと値の計算（P03-04〜07、統計設計3）。

指標値は合成済みの中間値から計算する。件数・総和は任意精度の整数、平均・比率・中央値は正確な
`Fraction`。分母0・有効値なしはNone（数学的未定義）で、取得失敗とは品質で区別する。部分的な値は
有効部分の値として母数と理由を併記し、完全な期間の値と混同しない。対象があるのに有効な入力が1件も
なければ、合計・件数・分布も0や空ではなくNoneにする（統計設計7.5）。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction

from ..core.canonical import domain_digest
from ..core.quality import Completeness
from .basic import (
    EMBEDDED,
    FEE_RECONCILIATION,
    MISSING_KEY,
    TOP_LEVEL,
    BlockWindow,
    DifficultyWindow,
    FeeWindow,
    TransactionWindow,
    worst,
)

DEFINITION_VERSION = 1
COMPOSITION_ENDPOINT = "endpoint"

# 基礎窓の中間値（accumulator）。値は統計設計の分類に対応する。
ACC_BLOCK = "block.base"
ACC_DIFFICULTY = "difficulty.base"
ACC_TRANSACTION = "transaction.base"
ACC_FEE = "fee.base"
ACCUMULATORS = (ACC_BLOCK, ACC_DIFFICULTY, ACC_TRANSACTION, ACC_FEE)
ACCUMULATOR_CODEC_VERSION = 1

# 生成間隔の初期表示階級（ms、半開区間、統計設計3.2）。
INTERVAL_CLASSES: tuple[tuple[int, int | None], ...] = (
    (0, 10_000),
    (10_000, 30_000),
    (30_000, 60_000),
    (60_000, 120_000),
    (120_000, 300_000),
    (300_000, None),
)
INTERVAL_CLASS_VERSION = 1

TX_AGGREGATE_COMPLETE = 0x4141
TX_AGGREGATE_BONDED = 0x4241
TX_TRANSFER = 0x4154


@dataclass(frozen=True, slots=True)
class MetricValue:
    """指標値1件。`value` はint・Fraction・dict・Noneのいずれか（`value_kind` で決まる）。"""

    metric_id: str
    value: object
    completeness: Completeness
    codes: tuple[str, ...]
    population: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class MetricDefinition:
    metric_id: str
    accumulator: str
    unit_kind: str
    value_kind: str
    composition_kind: str
    compute: Callable[[object], tuple[object, Completeness, tuple[str, ...], dict[str, int]]]
    depends: tuple[str, ...] = ()
    """採用値の矛盾が影響する入力項目（窓の境界に関わる時刻・連結は窓の品質で扱う）。"""
    version: int = DEFINITION_VERSION

    def contract(self) -> dict[str, object]:
        return {
            "metric_id": self.metric_id,
            "definition_version": self.version,
            "accumulator": self.accumulator,
            "unit_kind": self.unit_kind,
            "value_kind": self.value_kind,
            "composition_kind": self.composition_kind,
        }

    @property
    def digest(self) -> bytes:
        return domain_digest("metric_definition", self.contract())


type Computed = tuple[object, Completeness, tuple[str, ...], dict[str, int]]


def _mean(total: int, count: int) -> Fraction | None:
    return Fraction(total, count) if count else None


def _ratio(numerator: int, denominator: int) -> Fraction | None:
    return Fraction(numerator, denominator) if denominator else None


def _subset(valid: int, population: int, code: str) -> tuple[Completeness, tuple[str, ...]]:
    if valid < population:
        return Completeness.PARTIAL, (code,)
    return Completeness.COMPLETE, ()


def _known(value: object, valid: int, population: int) -> object:
    """対象があるのに有効な入力がなければNone。完全な空集合の0・空分布はそのまま返す。"""
    return None if population and not valid else value


def exact_median(bins: Mapping[str, int]) -> Fraction | None:
    """値別度数の累積順位から正確な中央値を求める（偶数個は中央2値の平均）。"""
    items = sorted((int(key), count) for key, count in bins.items() if count)
    total = sum(count for _, count in items)
    if total == 0:
        return None
    lower_rank = (total - 1) // 2
    upper_rank = total // 2
    lower = upper = None
    seen = 0
    for value, count in items:
        if lower is None and lower_rank < seen + count:
            lower = value
        if upper_rank < seen + count:
            upper = value
            break
        seen += count
    assert lower is not None and upper is not None
    return Fraction(lower + upper, 2)


def interval_classes(bins: Mapping[str, int]) -> dict[str, int]:
    result: dict[str, int] = {}
    for low, high in INTERVAL_CLASSES:
        label = f"{low}-{'' if high is None else high}"
        result[label] = sum(
            count
            for key, count in bins.items()
            if int(key) >= low and (high is None or int(key) < high)
        )
    return result


# ---- M01 --------------------------------------------------------------------------------------


def _block_count(w: BlockWindow) -> Computed:
    return w.block_count, Completeness.COMPLETE, (), {"blocks": w.block_count}


def _count_by_type(w: BlockWindow) -> Computed:
    state, codes = _subset(w.block_count - w.type_missing_count, w.block_count, "field_missing")
    valid = w.block_count - w.type_missing_count
    return (
        _known(dict(w.by_type), valid, w.block_count),
        state,
        codes,
        {"blocks": w.block_count, "valid": valid},
    )


def _empty_population(w: BlockWindow) -> tuple[Completeness, tuple[str, ...], dict[str, int]]:
    state, codes = _subset(w.empty_valid_count, w.block_count, "empty_judgement_unknown")
    return state, codes, {"blocks": w.block_count, "valid": w.empty_valid_count}


def _empty_count(w: BlockWindow) -> Computed:
    state, codes, population = _empty_population(w)
    return _known(w.empty_count, w.empty_valid_count, w.block_count), state, codes, population


def _empty_ratio(w: BlockWindow) -> Computed:
    # 空判定が欠けた場合は、判定できた対象に限定した部分値（母数を併記）。
    state, codes, population = _empty_population(w)
    return _ratio(w.empty_count, w.empty_valid_count), state, codes, population


def _size(kind: str) -> Callable[[BlockWindow], Computed]:
    def compute(w: BlockWindow) -> Computed:
        state, codes = _subset(w.size_valid_count, w.block_count, "field_missing")
        value: object = {
            "total": _known(w.size_sum, w.size_valid_count, w.block_count),
            "mean": _mean(w.size_sum, w.size_valid_count),
            "min": w.size_min,
            "max": w.size_max,
        }[kind]
        return value, state, codes, {"blocks": w.block_count, "valid": w.size_valid_count}

    return compute


def _interval(kind: str) -> Callable[[BlockWindow], Computed]:
    def compute(w: BlockWindow) -> Computed:
        applicable = w.block_count - w.interval_not_applicable_count
        state, codes = _subset(w.interval_valid_count, applicable, "interval_invalid")
        value: object = {
            "mean": _mean(w.interval_sum, w.interval_valid_count),
            "median": exact_median(w.intervals),
            "min": w.interval_min,
            "max": w.interval_max,
            "distribution": _known(
                interval_classes(w.intervals), w.interval_valid_count, applicable
            ),
        }[kind]
        return (
            value,
            state,
            codes,
            {
                "blocks": w.block_count,
                "valid": w.interval_valid_count,
                "invalid": w.interval_invalid_count,
                "not_applicable": w.interval_not_applicable_count,
            },
        )

    return compute


def _interval_within_period(w: BlockWindow) -> Computed:
    """既存日次互換。完全かつ連続な対象の(最後−最初)/(B−1)/1000秒（窓の完全性は呼出側で合成）。"""
    population = {"blocks": w.block_count}
    if w.block_count <= 1 or w.first is None or w.last is None:
        return None, Completeness.COMPLETE, (), population
    if w.last.height - w.first.height + 1 != w.block_count:
        return None, Completeness.GAP, ("block_missing",), population
    span = w.last.timestamp_ms - w.first.timestamp_ms
    return Fraction(span, (w.block_count - 1) * 1000), Completeness.COMPLETE, (), population


# ---- M02 --------------------------------------------------------------------------------------


def _difficulty(kind: str) -> Callable[[DifficultyWindow], Computed]:
    def compute(w: DifficultyWindow) -> Computed:
        population = {"blocks": w.block_count, "valid": w.valid_count}
        if kind == "latest":
            if w.last_height is None:
                return None, Completeness.COMPLETE, (), population
            if w.last_value is None:
                # 以前の有効値を最終高の値として返さない。
                return None, Completeness.PARTIAL, ("field_missing",), population
            return w.last_value, Completeness.COMPLETE, (), population
        state, codes = _subset(w.valid_count, w.block_count, "field_missing")
        value = {
            "mean": _mean(w.total, w.valid_count),
            "min": w.minimum,
            "max": w.maximum,
        }[kind]
        return value, state, codes, population

    return compute


# ---- M03 --------------------------------------------------------------------------------------


def _counts_population(
    w: TransactionWindow,
) -> tuple[Completeness, tuple[str, ...], dict[str, int]]:
    state = Completeness.COMPLETE
    codes: list[str] = []
    if w.counts_valid_count + w.counts_mismatch_count < w.block_count:
        state = Completeness.PARTIAL
        codes.append("field_missing")
    if w.counts_mismatch_count:
        state = Completeness.PARTIAL
        codes.append("transaction_count_mismatch")
    if w.counts_verified_count < w.counts_valid_count:
        # 取引との照合が成立していない高の件数を含む（値は保持し、完全とはしない）。
        state = worst((state, Completeness.UNVERIFIED))
        codes.append("coverage_unverified")
    return (
        state,
        tuple(codes),
        {
            "blocks": w.block_count,
            "valid": w.counts_valid_count,
            "verified": w.counts_verified_count,
        },
    )


def _tx_count(kind: str) -> Callable[[TransactionWindow], Computed]:
    def compute(w: TransactionWindow) -> Computed:
        state, codes, population = _counts_population(w)
        value = {
            "top_level": w.top_level_total,
            "embedded": w.total_total - w.top_level_total,
            "total": w.total_total,
        }[kind]
        return _known(value, w.counts_valid_count, w.block_count), state, codes, population

    return compute


def _detail_population(
    w: TransactionWindow, placements: tuple[str, ...] = (TOP_LEVEL, EMBEDDED)
) -> tuple[Completeness, tuple[str, ...], dict[str, int]]:
    """種別別件数の母数。`placements` の取引に種別を確認できないものがあれば部分とする。"""
    state, codes = _subset(w.detail_block_count, w.block_count, "coverage_unverified")
    transactions = sum(
        count for key, count in w.by_type.items() if key.split(":", 1)[0] in placements
    )
    unclassified = sum(w.by_type.get(f"{item}:{MISSING_KEY}", 0) for item in placements)
    if unclassified:
        state, codes = Completeness.PARTIAL, (*codes, "field_missing")
    population = {
        "blocks": w.block_count,
        "detail_blocks": w.detail_block_count,
        "transactions": transactions,
        "unclassified": unclassified,
    }
    return state, codes, population


def _type_counts(w: TransactionWindow) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for key, count in w.by_type.items():
        placement, type_key = key.split(":", 1)
        entry = result.setdefault(type_key, {TOP_LEVEL: 0, EMBEDDED: 0, "total": 0})
        entry[placement] += count
        entry["total"] += count
    return dict(sorted(result.items()))


def _count_by_tx_type(w: TransactionWindow) -> Computed:
    state, codes, population = _detail_population(w)
    value = _known(_type_counts(w), w.detail_block_count, w.block_count)
    return value, state, codes, population


def _top_level_type(transaction_type: int) -> Callable[[TransactionWindow], Computed]:
    def compute(w: TransactionWindow) -> Computed:
        state, codes, population = _detail_population(w, (TOP_LEVEL,))
        count = w.by_type.get(f"{TOP_LEVEL}:{transaction_type}", 0)
        return _known(count, w.detail_block_count, w.block_count), state, codes, population

    return compute


def _transfer_count(w: TransactionWindow) -> Computed:
    state, codes, population = _detail_population(w)
    entry = _type_counts(w).get(str(TX_TRANSFER), {TOP_LEVEL: 0, EMBEDDED: 0, "total": 0})
    return _known(entry, w.detail_block_count, w.block_count), state, codes, population


def _capacity(kind: str) -> Callable[[TransactionWindow], Computed]:
    def compute(w: TransactionWindow) -> Computed:
        population = {
            "blocks": w.block_count,
            "eligible": w.capacity_eligible_count,
            "valid": w.capacity_valid_count,
            "unverified": w.capacity_unverified_count,
            "mismatch": w.capacity_mismatch_count,
            "not_applicable": w.capacity_not_applicable_count,
        }
        codes: list[str] = []
        state = Completeness.COMPLETE
        if w.capacity_mismatch_count:
            state = Completeness.MISMATCH
            codes.append("capacity_limit_mismatch")
        elif w.capacity_valid_count < w.capacity_eligible_count:
            state = Completeness.PARTIAL
            codes.append("capacity_unverified")
        value = {
            "used": w.capacity_used_total,
            "available": w.capacity_limit_total,
            "utilization": _ratio(w.capacity_used_total, w.capacity_limit_total),
            "utilization_min": w.capacity_min_ratio,
            "utilization_max": w.capacity_max_ratio,
            "full_count": w.capacity_full_count,
            "full_ratio": _ratio(w.capacity_full_count, w.capacity_valid_count),
        }[kind]
        value = _known(value, w.capacity_valid_count, w.capacity_eligible_count)
        return value, state, tuple(codes), population

    return compute


# ---- M09 --------------------------------------------------------------------------------------


def _fee_total(w: FeeWindow) -> Computed:
    """ブロック手数料の総和。原値は取引別実支払で補正しない。

    照合の不一致は依存結果として明示する。照合できないだけなら原値は有効で、件数だけを記録する
    （統計設計3.5）。
    """
    state, codes = _subset(w.fee_valid_count, w.block_count, "field_missing")
    if w.fee_mismatch_block_count:
        state, codes = Completeness.MISMATCH, (*codes, "fee_mismatch")
    population = {
        "blocks": w.block_count,
        "valid": w.fee_valid_count,
        "detail_blocks": w.detail_block_count,
        "fee_mismatch_blocks": w.fee_mismatch_block_count,
        "fee_unverified_blocks": w.fee_unverified_block_count,
    }
    return _known(w.fee_total, w.fee_valid_count, w.block_count), state, codes, population


def _paid(kind: str) -> Callable[[FeeWindow], Computed]:
    def compute(w: FeeWindow) -> Computed:
        population = {
            "blocks": w.block_count,
            "detail_blocks": w.detail_block_count,
            "valid": w.paid_count,
            "missing": w.paid_missing_count,
            "fee_mismatch_blocks": w.fee_mismatch_block_count,
            "fee_unverified_blocks": w.fee_unverified_block_count,
        }
        codes: list[str] = []
        state = Completeness.COMPLETE
        if w.fee_mismatch_block_count:
            state = Completeness.MISMATCH
            codes.append("fee_mismatch")
        elif w.detail_block_count < w.block_count or w.paid_missing_count:
            state = Completeness.PARTIAL
            codes.append(
                "coverage_unverified" if w.detail_block_count < w.block_count else "field_missing"
            )
        if w.fee_unverified_block_count:
            # ブロック手数料との照合根拠を確認できない高を含む（統計設計3.5）。
            state = worst((state, Completeness.UNVERIFIED))
            codes.append("fee_unverified")
        value: object = _mean(w.paid_total, w.paid_count)
        if kind == "total":
            unknown = w.paid_missing_count or w.detail_block_count < w.block_count
            known = w.paid_count or (w.detail_block_count and not w.paid_missing_count)
            value = None if unknown and not known else w.paid_total
        return value, state, tuple(codes), population

    return compute


def _multipliers(kind: str) -> Callable[[FeeWindow], Computed]:
    def compute(w: FeeWindow) -> Computed:
        if kind == "all":
            state, codes = _subset(w.multiplier_valid_count, w.block_count, "field_missing")
            population = {"blocks": w.block_count, "valid": w.multiplier_valid_count}
            value = _known(dict(w.multipliers_all), w.multiplier_valid_count, w.block_count)
            return value, state, codes, population
        state, codes = _subset(w.nonempty_valid_count, w.nonempty_count, "field_missing")
        if w.nonempty_unknown_count:
            # 空判定不明な高は非空分布の確定件数に入れない（部分）。
            state, codes = Completeness.PARTIAL, (*codes, "empty_judgement_unknown")
        population = {
            "blocks": w.block_count,
            "nonempty": w.nonempty_count,
            "valid": w.nonempty_valid_count,
            "unknown": w.nonempty_unknown_count,
        }
        value = _known(
            dict(w.multipliers_nonempty),
            w.nonempty_valid_count,
            w.nonempty_count + w.nonempty_unknown_count,
        )
        return value, state, codes, population

    return compute


def _definition(
    metric_id: str,
    accumulator: str,
    unit: str,
    value_kind: str,
    composition: str,
    compute: Callable[..., Computed],
) -> MetricDefinition:
    return MetricDefinition(
        metric_id, accumulator, unit, value_kind, composition, compute, _DEPENDS[metric_id]
    )


_COUNT_FIELDS = ("top_level_count", "total_transaction_count", "transactions")
_PAID_FIELDS = ("total_fee", "fee_multiplier", FEE_RECONCILIATION, *_COUNT_FIELDS)
_DEPENDS: Mapping[str, tuple[str, ...]] = {
    "block.count": (),
    "block.count_by_type": ("block_type",),
    "block.empty_count": ("top_level_count", "transactions"),
    "block.empty_ratio": ("top_level_count", "transactions"),
    "block.size_total": ("size",),
    "block.size_mean": ("size",),
    "block.size_min": ("size",),
    "block.size_max": ("size",),
    "block.interval_mean": (),
    "block.interval_median": (),
    "block.interval_min": (),
    "block.interval_max": (),
    "block.interval_distribution": (),
    "block.interval_within_period_mean": (),
    "difficulty.latest": ("difficulty",),
    "difficulty.mean": ("difficulty",),
    "difficulty.min": ("difficulty",),
    "difficulty.max": ("difficulty",),
    "transaction.top_level_count": _COUNT_FIELDS,
    "transaction.embedded_count": _COUNT_FIELDS,
    "transaction.total_count": _COUNT_FIELDS,
    "transaction.count_by_type": _COUNT_FIELDS,
    "transaction.aggregate_complete_count": _COUNT_FIELDS,
    "transaction.aggregate_bonded_count": _COUNT_FIELDS,
    "transaction.transfer_count": _COUNT_FIELDS,
    "transaction.capacity_used": ("block_type", *_COUNT_FIELDS),
    "transaction.capacity_available": ("block_type", *_COUNT_FIELDS),
    "transaction.capacity_utilization": ("block_type", *_COUNT_FIELDS),
    "transaction.capacity_utilization_min": ("block_type", *_COUNT_FIELDS),
    "transaction.capacity_utilization_max": ("block_type", *_COUNT_FIELDS),
    "transaction.capacity_full_block_count": ("block_type", *_COUNT_FIELDS),
    "transaction.capacity_full_block_ratio": ("block_type", *_COUNT_FIELDS),
    "fee.total": ("total_fee", FEE_RECONCILIATION),
    "fee.transaction_paid_total": _PAID_FIELDS,
    "fee.transaction_mean": _PAID_FIELDS,
    "fee.multiplier_distribution_all": ("fee_multiplier",),
    "fee.multiplier_distribution_nonempty": ("fee_multiplier", "top_level_count", "transactions"),
}

B, D, T, F = ACC_BLOCK, ACC_DIFFICULTY, ACC_TRANSACTION, ACC_FEE

METRICS: tuple[MetricDefinition, ...] = (
    _definition("block.count", B, "count", "integer", "sum", _block_count),
    _definition("block.count_by_type", B, "count", "integer_map", "sum", _count_by_type),
    _definition("block.empty_count", B, "count", "integer", "sum", _empty_count),
    _definition("block.empty_ratio", B, "ratio", "rational", "ratio", _empty_ratio),
    _definition("block.size_total", B, "byte", "integer", "sum", _size("total")),
    _definition("block.size_mean", B, "byte", "rational", "mean", _size("mean")),
    _definition("block.size_min", B, "byte", "integer", "min", _size("min")),
    _definition("block.size_max", B, "byte", "integer", "max", _size("max")),
    _definition("block.interval_mean", B, "ms", "rational", "mean", _interval("mean")),
    _definition("block.interval_median", B, "ms", "rational", "distribution", _interval("median")),
    _definition("block.interval_min", B, "ms", "integer", "min", _interval("min")),
    _definition("block.interval_max", B, "ms", "integer", "max", _interval("max")),
    _definition(
        "block.interval_distribution",
        B,
        "count",
        "integer_map",
        "distribution",
        _interval("distribution"),
    ),
    _definition(
        "block.interval_within_period_mean",
        B,
        "s",
        "rational",
        COMPOSITION_ENDPOINT,
        _interval_within_period,
    ),
    _definition(
        "difficulty.latest", D, "difficulty_raw", "integer", "latest", _difficulty("latest")
    ),
    _definition("difficulty.mean", D, "difficulty_raw", "rational", "mean", _difficulty("mean")),
    _definition("difficulty.min", D, "difficulty_raw", "integer", "min", _difficulty("min")),
    _definition("difficulty.max", D, "difficulty_raw", "integer", "max", _difficulty("max")),
    _definition(
        "transaction.top_level_count", T, "count", "integer", "sum", _tx_count("top_level")
    ),
    _definition("transaction.embedded_count", T, "count", "integer", "sum", _tx_count("embedded")),
    _definition("transaction.total_count", T, "count", "integer", "sum", _tx_count("total")),
    _definition(
        "transaction.count_by_type", T, "count", "nested_integer_map", "sum", _count_by_tx_type
    ),
    _definition(
        "transaction.aggregate_complete_count",
        T,
        "count",
        "integer",
        "sum",
        _top_level_type(TX_AGGREGATE_COMPLETE),
    ),
    _definition(
        "transaction.aggregate_bonded_count",
        T,
        "count",
        "integer",
        "sum",
        _top_level_type(TX_AGGREGATE_BONDED),
    ),
    _definition("transaction.transfer_count", T, "count", "integer_map", "sum", _transfer_count),
    _definition("transaction.capacity_used", T, "count", "integer", "sum", _capacity("used")),
    _definition(
        "transaction.capacity_available", T, "count", "integer", "sum", _capacity("available")
    ),
    _definition(
        "transaction.capacity_utilization",
        T,
        "ratio",
        "rational",
        "ratio",
        _capacity("utilization"),
    ),
    _definition(
        "transaction.capacity_utilization_min",
        T,
        "ratio",
        "rational",
        "min",
        _capacity("utilization_min"),
    ),
    _definition(
        "transaction.capacity_utilization_max",
        T,
        "ratio",
        "rational",
        "max",
        _capacity("utilization_max"),
    ),
    _definition(
        "transaction.capacity_full_block_count",
        T,
        "count",
        "integer",
        "sum",
        _capacity("full_count"),
    ),
    _definition(
        "transaction.capacity_full_block_ratio",
        T,
        "ratio",
        "rational",
        "ratio",
        _capacity("full_ratio"),
    ),
    _definition("fee.total", F, "atomic_unit", "integer", "sum", _fee_total),
    _definition("fee.transaction_paid_total", F, "atomic_unit", "integer", "sum", _paid("total")),
    _definition("fee.transaction_mean", F, "atomic_unit", "rational", "mean", _paid("mean")),
    _definition(
        "fee.multiplier_distribution_all",
        F,
        "count",
        "integer_map",
        "distribution",
        _multipliers("all"),
    ),
    _definition(
        "fee.multiplier_distribution_nonempty",
        F,
        "count",
        "integer_map",
        "distribution",
        _multipliers("nonempty"),
    ),
)

METRICS_BY_ID: Mapping[str, MetricDefinition] = {m.metric_id: m for m in METRICS}
if len(METRICS_BY_ID) != len(METRICS):
    raise RuntimeError("duplicate metric id")


def compute_metric(
    definition: MetricDefinition,
    accumulated: object,
    window_states: tuple[Completeness, ...],
    window_codes: tuple[str, ...],
) -> MetricValue:
    """合成済み中間値と窓の品質から指標値を計算する。窓が不完全なら値は部分値として扱う。

    端点差から求める指標（`endpoint`）は部分値が成立しないため、期間の完全性・連続性・時刻順を
    確認できなければNoneにする（統計設計3.2）。窓が不完全でブロックが1件もなければ、完全な空集合の
    0と区別してNoneにする。採用値と矛盾する取得結果がある項目に依存する指標は、値を維持して不一致に
    する（統計設計7.5）。
    """
    value, state, codes, population = definition.compute(accumulated)
    conflicts: Mapping[str, int] = accumulated.conflicts  # type: ignore[attr-defined]
    if any(conflicts.get(name) for name in definition.depends):
        state = worst((state, Completeness.MISMATCH))
        codes = (*codes, "adopted_value_conflict")
    completeness = worst((state, *window_states))
    if worst(window_states) is not Completeness.COMPLETE and not population["blocks"]:
        value = None
    if definition.composition_kind == COMPOSITION_ENDPOINT and (
        completeness is not Completeness.COMPLETE
    ):
        value = None
    return MetricValue(
        metric_id=definition.metric_id,
        value=value,
        completeness=completeness,
        codes=tuple(dict.fromkeys((*window_codes, *codes))),
        population=population,
    )


def accumulator_quality(
    accumulator: str,
    accumulated: object,
    boundary: Completeness,
    boundary_codes: tuple[str, ...],
) -> tuple[Completeness, tuple[str, ...]]:
    """基礎窓の中間値の品質。時刻境界の品質に、中間値から求める指標の不一致を加える。

    項目の欠損・未照合は中間値の母数で示し、ここでは不一致だけを加える。指標の計算には、無関係な指標へ
    波及させないため、この結果ではなく時刻境界の品質を使う。
    """
    state, codes = boundary, boundary_codes
    for metric in METRICS:
        if metric.accumulator != accumulator:
            continue
        value = compute_metric(metric, accumulated, (), ())
        if value.completeness is Completeness.MISMATCH:
            state = worst((state, Completeness.MISMATCH))
            codes = (*codes, *value.codes)
    return state, tuple(dict.fromkeys(codes))
