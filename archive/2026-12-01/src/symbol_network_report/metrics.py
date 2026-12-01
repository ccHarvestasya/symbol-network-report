"""Phase 1 metric registry: definitions, dependencies, versions, and exact calculations."""

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from fractions import Fraction
from hashlib import sha256

from symbol_network_report.intermediate import STATE_VERSION, HourState, Moments
from symbol_network_report.profiles import MODEL_VERSION
from symbol_network_report.tx_types import CLASSIFICATION_VERSION, TRANSACTION_TYPES, classify

CATALOG_VERSION = "1"
type Value = int | Fraction | None
type Values = dict[str, Value]

_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
_VALUE_TYPES = {"integer", "ratio"}
_AGGREGATIONS = {"additive", "ratio", "basic", "extreme", "edge", "derived"}


class MetricError(ValueError):
    """Invalid registry definition or request."""


@dataclass(frozen=True, slots=True)
class Metric:
    metric_id: str
    name_ja: str
    formula: str
    unit: str
    value_type: str
    aggregation: str
    dependencies: tuple[str, ...] = ()
    definition_version: str = "1"
    granularities: tuple[str, ...] = ("hour", "day", "week", "month", "quarter", "year", "custom")
    limitations: str = ""


type Compute = Callable[[HourState, Values], Value]


def _ratio(numerator: Value, denominator: Value) -> Value:
    if numerator is None or not denominator:
        return None
    return Fraction(numerator, denominator)


def _variance(m: Moments) -> Value:
    return Fraction(m.count * m.squares - m.total * m.total, m.count * m.count) if m.count else None


def _build() -> tuple[tuple[Metric, Compute], ...]:
    rows: list[tuple[Metric, Compute]] = []

    def add(compute: Compute, *args: object, **kwargs: object) -> None:
        rows.append((Metric(*args, **kwargs), compute))

    def moments(prefix: str, name: str, unit: str, attribute: str) -> None:
        def pick(part: str) -> Compute:
            return lambda state, _values: getattr(getattr(state, attribute), part)

        add(
            pick("count"), f"{prefix}.count", f"{name}の観測数", "n", "count", "integer", "additive"
        )
        add(pick("total"), f"{prefix}.sum", f"{name}の合計", "S", unit, "integer", "additive")
        add(pick("minimum"), f"{prefix}.min", f"{name}の最小", "min", unit, "integer", "extreme")
        add(pick("maximum"), f"{prefix}.max", f"{name}の最大", "max", unit, "integer", "extreme")
        add(
            lambda _state, values: _ratio(values[f"{prefix}.sum"], values[f"{prefix}.count"]),
            f"{prefix}.mean",
            f"{name}の平均",
            "S/n",
            unit,
            "ratio",
            "basic",
            (f"{prefix}.sum", f"{prefix}.count"),
        )
        add(
            lambda state, _values: _variance(getattr(state, attribute)),
            f"{prefix}.variance",
            f"{name}の母分散",
            "(nQ-S^2)/n^2",
            f"{unit}^2",
            "ratio",
            "basic",
        )

    def count(metric_id: str, name: str, formula: str, compute: Compute, *deps: str) -> None:
        kind = "derived" if deps else "additive"
        add(compute, metric_id, name, formula, "count", "integer", kind, deps)

    def ratio(metric_id: str, name: str, top: str, bottom: str, unit: str = "ratio") -> None:
        add(
            lambda _state, values: _ratio(values[top], values[bottom]),
            metric_id,
            name,
            f"{top} / {bottom}",
            unit,
            "ratio",
            "ratio",
            (top, bottom),
        )

    count("block.count", "生成ブロック数", "B", lambda s, _v: s.blocks)
    count("block_usage.empty.count", "空ブロック数", "Z", lambda s, _v: s.empty_blocks)
    count(
        "block_usage.nonempty.count",
        "Tx含有ブロック数",
        "B - Z",
        lambda _s, v: v["block.count"] - v["block_usage.empty.count"],
        "block.count",
        "block_usage.empty.count",
    )
    ratio("block_usage.empty.ratio", "空ブロック率", "block_usage.empty.count", "block.count")
    ratio("block_usage.nonempty.ratio", "含有率", "block_usage.nonempty.count", "block.count")
    moments("block.interval", "生成間隔", "ms", "interval")
    moments("block.size", "ブロックサイズ", "byte", "block_size")
    moments("block_usage.top_level", "ブロック内トップレベルTx数", "count", "block_top_level")
    moments("difficulty", "Difficulty", "raw", "difficulty")
    for part in ("first", "last"):
        add(
            lambda s, _v, part=part: getattr(s, f"{part}_difficulty"),
            f"difficulty.{part}",
            f"期間内{'最初' if part == 'first' else '最後'}のDifficulty",
            part,
            "raw",
            "integer",
            "edge",
        )
    add(
        lambda s, _v: _ratio(s.weighted_difficulty, s.weighted_ms),
        "difficulty.time_weighted_mean",
        "時間加重Difficulty平均",
        "sum(difficulty * ms) / sum(ms)",
        "raw",
        "ratio",
        "ratio",
        limitations="各Difficultyが次ブロックまで継続する定義上の値。未終了の区間を含まない。",
    )
    count("transaction.standalone.count", "単独Tx数", "S", lambda s, _v: s.standalone)
    count("transaction.aggregate.count", "Aggregate数", "A", lambda s, _v: s.aggregates)
    count("transaction.embedded.count", "Embedded Tx数", "E", lambda s, _v: s.embedded)

    def total(metric_id: str, name: str, formula: str, *parts: str) -> None:
        count(metric_id, name, formula, lambda _s, v: sum(v[part] for part in parts), *parts)

    standalone, aggregate, embedded = (
        f"transaction.{part}.count" for part in ("standalone", "aggregate", "embedded")
    )
    total("transaction.top_level.count", "トップレベルTx数", "T = S + A", standalone, aggregate)
    total("transaction.operation.count", "実行操作数", "O = S + E", standalone, embedded)
    top = "transaction.top_level.count"
    total("transaction.entity.count", "全Txエンティティ数", "V = T + E", top, embedded)
    ratio("transaction.aggregate.ratio", "Aggregate利用率", aggregate, top)
    moments("transaction.aggregate.inner", "Aggregate内部Tx数", "count", "aggregate_inner")
    count(
        "transaction.unknown_type.count",
        "分類未知Tx数",
        "unknown codes in T and E",
        lambda s, _v: sum(
            number
            for types in (s.top_types, s.embedded_types)
            for code, number in types.items()
            if classify(code) == "unknown"
        ),
    )
    add(
        lambda s, _v: s.total_fee,
        "fee.total",
        "実支払手数料合計",
        "sum(size * fee multiplier)",
        "atomic",
        "integer",
        "additive",
    )
    return tuple(rows)


_ROWS = _build()
METRICS = {metric.metric_id: metric for metric, _compute in _ROWS}
_COMPUTE = {metric.metric_id: compute for metric, compute in _ROWS}


def validate_registry(
    metrics: tuple[Metric, ...] | None = None, computes: set[str] | None = None
) -> tuple[str, ...]:
    """Check identifiers, dependencies, and calculations; return a dependency order."""
    rows = tuple(metric for metric, _c in _ROWS) if metrics is None else metrics
    known = {row.metric_id: row for row in rows}
    if len(known) != len(rows):
        raise MetricError("duplicate metric identifier")
    if (set(_COMPUTE) if computes is None else computes) != set(known):
        raise MetricError("metric calculation mismatch")
    for row in rows:
        if not _ID.fullmatch(row.metric_id) or not (row.name_ja and row.formula and row.unit):
            raise MetricError("invalid metric definition")
        if row.value_type not in _VALUE_TYPES or row.aggregation not in _AGGREGATIONS:
            raise MetricError("invalid metric definition")
        if not re.fullmatch(r"[1-9][0-9]*", row.definition_version) or not row.granularities:
            raise MetricError("invalid metric definition")
        if any(name not in known for name in row.dependencies):
            raise MetricError("unknown metric dependency")
    order: list[str] = []
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in order:
            return
        if name in visiting:
            raise MetricError("circular metric dependency")
        visiting.add(name)
        for dependency in known[name].dependencies:
            visit(dependency)
        order.append(name)

    for name in sorted(known):
        visit(name)
    return tuple(order)


_ORDER = validate_registry()


def compute_metrics(state: HourState) -> Values:
    """Finalize exact values from one merged state; undefined results stay None."""
    state.check()
    values: Values = {}
    for name in _ORDER:
        values[name] = _COMPUTE[name](state, values)
    return values


def definitions_digest() -> bytes:
    """Identity of everything that gives the stored states their meaning."""
    document = {
        "model": MODEL_VERSION,
        "state": STATE_VERSION,
        "classification": CLASSIFICATION_VERSION,
        "types": sorted([t.code, t.name, t.category] for t in TRANSACTION_TYPES.values()),
        "catalog": CATALOG_VERSION,
        "metrics": [
            # Display names are not part of the calculation definition.
            {k: v for k, v in asdict(METRICS[name]).items() if k != "name_ja"}
            for name in sorted(METRICS)
        ],
    }
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(text.encode("ascii")).digest()


def catalog() -> dict:
    return {
        "catalog_version": CATALOG_VERSION,
        "classification_version": CLASSIFICATION_VERSION,
        "metrics": [asdict(METRICS[name]) for name in sorted(METRICS)],
    }
