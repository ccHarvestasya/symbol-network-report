"""基礎窓・30分標準統計の再計算と採用（P03-03/08/09、統計設計2.3/2.6、保存設計4/6.2/6.3）。

統計計算（`statistics`）は純粋関数で、ここで保存済みの採用headを読み、同じ書込みトランザクション内で
中間値・統計の候補を採用する。確定系列は確定headだけ、暫定系列は実行境界のF以下の確定headと
F+1..Pの暫定headを重複なく合成する。暫定値を確定へ昇格させない。
"""

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction

from ..core.canonical import domain_digest
from ..core.quality import Acquisition, Completeness, Finality
from ..statistics.basic import BaseWindow, BlockFact, WindowInput, accumulate_window
from ..statistics.metrics import (
    ACC_BLOCK,
    ACC_DIFFICULTY,
    ACC_FEE,
    ACC_TRANSACTION,
    ACCUMULATOR_CODEC_VERSION,
    ACCUMULATORS,
    DEFINITION_VERSION,
    METRICS,
    METRICS_BY_ID,
    MetricDefinition,
    accumulator_quality,
    compute_metric,
)
from ..statistics.payload import decode_accumulator, decode_metric_value, encode_accumulator
from ..statistics.windows import BASE_WINDOW_MS, STANDARD_WINDOW_MS, halves
from ..storage.aggregates import (
    AdoptOutcome,
    AggregateCandidate,
    AggregateInput,
    SeriesKey,
    adopt_aggregate,
    ensure_accumulator_definition,
    ensure_metric_definition,
    ensure_period,
    ensure_series,
    find_period,
    read_head,
)
from ..storage.blocks import (
    HeadView,
    fact_at,
    fact_at_or_after_time,
    fact_before_time,
    facts_in_time,
    transaction_facts,
    unassigned_heads,
)
from ..storage.progress import is_pending, register_pending, resolve_pending

PERIOD_BASE = "base15m"
PERIOD_STANDARD = "fixed30m"


def ensure_definitions(connection: sqlite3.Connection) -> None:
    """中間値・指標の定義表を登録する（定義が版なしで変わっていれば拒否）。"""
    for accumulator in ACCUMULATORS:
        ensure_accumulator_definition(
            connection,
            accumulator,
            DEFINITION_VERSION,
            ACCUMULATOR_CODEC_VERSION,
            {"accumulator_id": accumulator, "window_ms": BASE_WINDOW_MS},
        )
    for metric in METRICS:
        ensure_metric_definition(
            connection,
            metric.metric_id,
            metric.version,
            metric.digest,
            metric.unit_kind,
            metric.value_kind,
            metric.composition_kind,
            metric.contract(),
        )


def base_series(generation_id: bytes, accumulator: str, finality: Finality) -> SeriesKey:
    return SeriesKey(generation_id, "base", accumulator, DEFINITION_VERSION, finality)


def metric_series(generation_id: bytes, metric: MetricDefinition, finality: Finality) -> SeriesKey:
    return SeriesKey(generation_id, "metric", metric.metric_id, metric.version, finality)


def view_for(finality: Finality, boundary: tuple[int, int] | None) -> HeadView:
    """確定系列は確定headだけ、暫定系列は固定境界 (F, P) の合成。"""
    if finality is Finality.FINALIZED:
        return HeadView()
    if boundary is None:
        raise ValueError("provisional series requires the run boundary")
    return HeadView(boundary[0], boundary[1])


def window_input(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, start_ms: int
) -> WindowInput | None:
    end_ms = start_ms + BASE_WINDOW_MS
    blocks = facts_in_time(connection, generation_id, view, start_ms, end_ms)
    previous: BlockFact | None
    following: BlockFact | None
    if blocks:
        first, last = blocks[0].height, blocks[-1].height
        previous = fact_at(connection, generation_id, view, first - 1) if first > 1 else None
        following = fact_at(connection, generation_id, view, last + 1)
        unassigned = unassigned_heads(connection, generation_id, view, first, last + 1)
    else:
        previous = fact_before_time(connection, generation_id, view, start_ms)
        following = fact_at_or_after_time(connection, generation_id, view, end_ms)
        if previous is None and following is None:
            return None  # この窓について述べられる入力がない（未取得）
        low = 1 if previous is None else previous.height
        high = following.height if following is not None else low
        unassigned = unassigned_heads(connection, generation_id, view, low, high)
    return WindowInput(
        start_ms=start_ms,
        end_ms=end_ms,
        blocks=tuple(blocks),
        previous=previous,
        following=following,
        span_unassigned=unassigned,
        transactions=transaction_facts(connection, blocks),
    )


def _manifest(window: WindowInput) -> list[list[object]]:
    return [[b.height, b.block_hash, b.revision, b.finality.value] for b in window.blocks]


def _ref(block: BlockFact | None) -> list[object] | None:
    if block is None:
        return None
    return [block.height, block.block_hash, block.revision, block.finality.value]


def _window_coverage(window: WindowInput, result: BaseWindow) -> dict[str, object]:
    quality = result.quality
    return {
        "requested_ms": [window.start_ms, window.end_ms],
        "heights": None
        if quality.first_height is None
        else [quality.first_height, quality.last_height],
        "finalized_heights": None
        if quality.finalized_heights is None
        else list(quality.finalized_heights),
        "provisional_heights": None
        if quality.provisional_heights is None
        else list(quality.provisional_heights),
        "previous": _ref(window.previous),
        "following": _ref(window.following),
        # 時刻境界だけの品質。30分統計は、これと中間値から指標ごとの品質を求める。
        "boundary": {"completeness": quality.completeness.value, "codes": list(quality.codes)},
    }


@dataclass(frozen=True, slots=True)
class WindowOutcome:
    start_ms: int
    finality: Finality
    completeness: Completeness | None
    outcomes: Mapping[str, AdoptOutcome]


def recompute_base_window(
    connection: sqlite3.Connection,
    generation_id: bytes,
    finality: Finality,
    boundary: tuple[int, int] | None,
    start_ms: int,
    run_id: str,
    now_ms: int,
    evidence: Mapping[str, object],
) -> WindowOutcome:
    """基礎窓1個を現行headから再構成し、中間値ごとに採用する（同一内容なら改訂なし）。"""
    if start_ms % BASE_WINDOW_MS:
        raise ValueError("window start not aligned")
    view = view_for(finality, boundary)
    window = window_input(connection, generation_id, view, start_ms)
    if window is None:
        return WindowOutcome(start_ms, finality, None, {})
    result = accumulate_window(window)
    coverage = _window_coverage(window, result)
    manifest = _manifest(window)
    block_input = AggregateInput(
        input_kind="block_range",
        stable_key={"generation_id": generation_id, "view": "mixed" if view.mixed else "finalized"},
        input_revision=None,
        input_digest=domain_digest(
            "aggregate_input",
            {
                "blocks": manifest,
                "previous": _ref(window.previous),
                "following": _ref(window.following),
            },
        ),
        range={"blocks": manifest},
    )
    parts = {
        ACC_BLOCK: result.blocks,
        ACC_DIFFICULTY: result.difficulty,
        ACC_TRANSACTION: result.transactions,
        ACC_FEE: result.fees,
    }
    outcomes: dict[str, AdoptOutcome] = {}
    for accumulator, value in parts.items():
        payload, bins = encode_accumulator(value)
        completeness, codes = accumulator_quality(
            accumulator, value, result.quality.completeness, result.quality.codes
        )
        key = base_series(generation_id, accumulator, finality)
        series_id = ensure_series(connection, key)
        period_id = ensure_period(
            connection, series_id, key, start_ms, start_ms + BASE_WINDOW_MS, PERIOD_BASE
        )
        candidate = AggregateCandidate(
            acquisition=Acquisition.ACQUIRED,
            completeness=completeness,
            value=payload,
            coverage={**coverage, "codes": list(codes)},
            evidence=dict(evidence),
            inputs=(block_input,),
            bins=bins,
        )
        outcomes[accumulator] = adopt_aggregate(
            connection, period_id, finality, candidate, run_id, now_ms
        )
    resolve_pending(
        connection,
        generation_id,
        "base_window",
        {"start_ms": start_ms, "finality": finality.value},
    )
    return WindowOutcome(start_ms, finality, result.quality.completeness, outcomes)


# ---- 30分標準統計 -----------------------------------------------------------------------------


def _encode_value(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _encode_value(item) for key, item in value.items()}
    if value is None or type(value) in (int, Fraction):
        return value
    raise TypeError("unsupported metric value")


@dataclass(frozen=True, slots=True)
class _Half:
    """基礎窓1個の採用中間値。`completeness`/`codes` は時刻境界の品質。"""

    start_ms: int
    revision: int | None
    content_digest: bytes | None
    completeness: Completeness
    codes: tuple[str, ...]
    value: object | None


def _half(connection: sqlite3.Connection, key: SeriesKey, accumulator: str, start_ms: int) -> _Half:
    period_id = find_period(connection, key, start_ms, start_ms + BASE_WINDOW_MS, PERIOD_BASE)
    head = None if period_id is None else read_head(connection, period_id)
    if head is None:
        return _Half(start_ms, None, None, Completeness.GAP, ("block_missing",), None)
    boundary = head.coverage["boundary"]
    assert isinstance(boundary, dict)
    return _Half(
        start_ms,
        head.revision,
        head.content_digest,
        Completeness(boundary["completeness"]),
        tuple(str(code) for code in boundary["codes"]),
        decode_accumulator(accumulator, head.value, head.bins),
    )


def recompute_standard_period(
    connection: sqlite3.Connection,
    generation_id: bytes,
    finality: Finality,
    start_ms: int,
    run_id: str,
    now_ms: int,
    evidence: Mapping[str, object],
) -> dict[str, AdoptOutcome]:
    """30分固定窓の各指標を、2個の基礎窓の採用中間値から合成して採用する。

    基礎窓の再計算待ちが残る場合は採用せず、指標期間を再計算待ちに登録する（未修復の値を現行の
    正常値にしない）。基礎窓がどちらもなければ何も作らない。
    """
    if start_ms % STANDARD_WINDOW_MS:
        raise ValueError("period start not aligned")
    first, second = halves(start_ms)
    outcomes: dict[str, AdoptOutcome] = {}
    pending = any(
        is_pending(
            connection,
            generation_id,
            "base_window",
            {"start_ms": half, "finality": finality.value},
        )
        for half in (first, second)
    )
    target = {"start_ms": start_ms, "finality": finality.value}
    if pending:
        register_pending(
            connection,
            generation_id,
            "metric_period",
            target,
            run_id,
            "recomputation_pending",
            now_ms,
        )
        return outcomes
    for accumulator in ACCUMULATORS:
        key = base_series(generation_id, accumulator, finality)
        parts = [_half(connection, key, accumulator, half) for half in (first, second)]
        available = [part.value for part in parts if part.value is not None]
        if not available:
            continue
        merged = available[0]
        for other in available[1:]:
            merged = merged.merge(other)  # type: ignore[attr-defined]
        states = tuple(part.completeness for part in parts)
        codes = tuple(dict.fromkeys(code for part in parts for code in part.codes))
        inputs = tuple(
            AggregateInput(
                input_kind="base_window",
                stable_key={"series_key": key.digest, "start_ms": part.start_ms},
                input_revision=part.revision,
                input_digest=part.content_digest,
                range={"start_ms": part.start_ms, "end_ms": part.start_ms + BASE_WINDOW_MS},
            )
            for part in parts
        )
        for metric in METRICS:
            if metric.accumulator != accumulator:
                continue
            value = compute_metric(metric, merged, states, codes)
            series = metric_series(generation_id, metric, finality)
            series_id = ensure_series(connection, series)
            period_id = ensure_period(
                connection,
                series_id,
                series,
                start_ms,
                start_ms + STANDARD_WINDOW_MS,
                PERIOD_STANDARD,
            )
            candidate = AggregateCandidate(
                acquisition=Acquisition.ACQUIRED,
                completeness=value.completeness,
                value=_encode_value(value.value),
                coverage={
                    "windows": [[part.start_ms, part.completeness.value] for part in parts],
                    "population": dict(value.population),
                    "codes": list(value.codes),
                },
                evidence=dict(evidence),
                inputs=inputs,
            )
            outcomes[metric.metric_id] = adopt_aggregate(
                connection, period_id, finality, candidate, run_id, now_ms
            )
    resolve_pending(connection, generation_id, "metric_period", target)
    return outcomes


def standard_periods(base_starts: Iterable[int]) -> list[int]:
    return sorted({start // STANDARD_WINDOW_MS * STANDARD_WINDOW_MS for start in base_starts})


# ---- 内部参照 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredMetric:
    """採用済み30分統計1件。`pending` が真なら未修復の再計算待ちがあり現行正常値として使わない。"""

    metric_id: str
    finality: Finality
    start_ms: int
    revision: int
    value: object
    completeness: Completeness
    codes: tuple[str, ...]
    population: Mapping[str, int]
    pending: bool


def read_standard_metric(
    connection: sqlite3.Connection,
    generation_id: bytes,
    metric_id: str,
    finality: Finality,
    start_ms: int,
) -> StoredMetric | None:
    """30分固定窓の採用済み指標を読む（読取りトランザクション内で使う。書込みはしない）。"""
    metric = METRICS_BY_ID[metric_id]
    key = metric_series(generation_id, metric, finality)
    period_id = find_period(
        connection, key, start_ms, start_ms + STANDARD_WINDOW_MS, PERIOD_STANDARD
    )
    head = None if period_id is None else read_head(connection, period_id)
    if head is None:
        return None
    population = head.coverage.get("population", {})
    codes = head.coverage.get("codes", [])
    assert isinstance(population, dict) and isinstance(codes, list)
    pending = is_pending(
        connection,
        generation_id,
        "metric_period",
        {"start_ms": start_ms, "finality": finality.value},
    ) or any(
        is_pending(
            connection, generation_id, "base_window", {"start_ms": half, "finality": finality.value}
        )
        for half in halves(start_ms)
    )
    return StoredMetric(
        metric_id=metric_id,
        finality=finality,
        start_ms=start_ms,
        revision=head.revision,
        value=decode_metric_value(metric.value_kind, head.value),
        completeness=head.completeness,
        codes=tuple(str(code) for code in codes),
        population={str(k): int(v) for k, v in population.items()},
        pending=pending,
    )


def read_base_window(
    connection: sqlite3.Connection,
    generation_id: bytes,
    accumulator: str,
    finality: Finality,
    start_ms: int,
):
    """採用済み基礎窓の中間値（復元済み）と品質。なければNone。"""
    key = base_series(generation_id, accumulator, finality)
    period_id = find_period(connection, key, start_ms, start_ms + BASE_WINDOW_MS, PERIOD_BASE)
    head = None if period_id is None else read_head(connection, period_id)
    if head is None:
        return None
    return head, decode_accumulator(accumulator, head.value, head.bins)
