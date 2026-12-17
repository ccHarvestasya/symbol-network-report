"""基礎窓・30分標準統計の再計算と採用（P03-03/08/09、統計設計2.3/2.6、保存設計4/6.2/6.3）。

`plan_recomputation` は、保存済みの採用head（採用を計画したheadを重ねる）から中間値・統計の候補を計算し、
採否を決める。読取りだけで、書込みトランザクションの外で行う。`apply_recomputation` は書込みトランザクション内で、
計画時の採用先が変わっていないことを照合し、候補の採用と再計算待ちの登録・解除をまとめて行う。確定系列は
確定headだけ、暫定系列は実行境界のmin(F,P)以下の確定headとF+1..Pの暫定headを重複なく合成する。
暫定値を確定へ昇格させない。別の実行で採用し、この実行で取得元と照合していない暫定headに依存する窓は計算せず、
照合が済むまで再計算待ちにする。
"""

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import islice
from typing import NamedTuple

from ..core.canonical import domain_digest
from ..core.numeric import HEIGHT_MAX
from ..core.quality import Acquisition, Completeness, Finality
from ..statistics.basic import (
    BaseWindow,
    BlockFact,
    WindowInput,
    WindowQuality,
    accumulate_window,
    halves_contradicted,
)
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
    AggregateHead,
    AggregateInput,
    AggregatePlan,
    SeriesKey,
    apply_aggregate,
    ensure_accumulator_definition,
    ensure_metric_definition,
    find_period,
    plan_aggregate,
    read_head,
)
from ..storage.blocks import HeadReader, HeadView
from ..storage.progress import is_pending, list_pending, register_pending, resolve_pending
from ..storage.transaction import consistent_read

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


def _empty_span(previous: BlockFact | None, following: BlockFact | None) -> tuple[int, int]:
    """空の窓の前後の境界が挟む高さ。時刻順と高さ順が逆転していても、低い方から高い方までとする。"""
    start = 1 if previous is None else previous.height
    end = start if following is None else following.height
    return min(start, end), max(start, end)


def window_input(reader: HeadReader, view: HeadView, start_ms: int) -> WindowInput:
    end_ms = start_ms + BASE_WINDOW_MS
    blocks = reader.in_time(view, start_ms, end_ms)
    previous: BlockFact | None
    following: BlockFact | None
    if blocks:
        first, last = blocks[0].height, blocks[-1].height
        previous = reader.at(view, first - 1) if first > 1 else None
        following = reader.at(view, last + 1)
        span = reader.in_heights(view, first, last + 1)
        confirmed = (
            last - first + 1 == len(blocks)
            and (first == 1 or (previous is not None and previous.timestamp_utc_ms is not None))
            and following is not None
            and following.timestamp_utc_ms is not None
        )
    else:
        previous = reader.before_time(view, start_ms)
        following = reader.at_or_after_time(view, end_ms)
        span = reader.in_heights(view, *_empty_span(previous, following))
        first = 0 if previous is None else previous.height
        last = HEIGHT_MAX if following is None else following.height
        confirmed = last <= first + 1
    edges = {block.height for block in (previous, *blocks, following) if block is not None}
    # 範囲内にあるのに時刻が窓の外の高。1件で矛盾を示せるので、最も低い高だけを根拠にする。
    outside = (f for f in span if f.timestamp_utc_ms is not None and f.height not in edges)
    order_evidence = tuple(islice(outside, 1))
    if not order_evidence and not confirmed:
        # 高さの隣接で境界を確認できない窓だけ、範囲外の高との順序も確かめる。
        order_evidence = reader.out_of_order(view, first, last, start_ms, end_ms)
    return WindowInput(
        start_ms=start_ms,
        end_ms=end_ms,
        blocks=tuple(blocks),
        previous=previous,
        following=following,
        span_unassigned=sum(fact.timestamp_utc_ms is None for fact in span),
        order_evidence=order_evidence,
        transactions=reader.transactions(blocks),
    )


def _depends_on_unverified(reader: HeadReader, view: HeadView, window: WindowInput) -> bool:
    """窓の入力（前後の境界と、時刻不明の有無を調べた高さを含む）に、未照合の暫定headがあるか。"""
    if any(
        block is not None
        and block.finality is Finality.PROVISIONAL
        and block.height in reader.unverified
        for block in (
            window.previous,
            *window.blocks,
            window.following,
            *window.order_evidence,
        )
    ):
        return True
    if window.blocks:
        low, high = window.blocks[0].height - 1, window.blocks[-1].height + 1
    else:
        low, high = _empty_span(window.previous, window.following)
    return bool(reader.unverified_in(view, low, high))


def _manifest(window: WindowInput) -> list[list[object]]:
    return [[b.height, b.block_hash, b.revision, b.finality.value] for b in window.blocks]


def _ref(block: BlockFact | None) -> list[object] | None:
    if block is None:
        return None
    return [block.height, block.block_hash, block.revision, block.finality.value]


def _order_evidence(window: WindowInput) -> dict[str, object]:
    """時刻順の矛盾を示す窓外の高（高・hash・改訂・確定区分）。矛盾がなければ項目を作らない。"""
    if not window.order_evidence:
        return {}
    return {"order_evidence": [_ref(block) for block in window.order_evidence]}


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
        **_order_evidence(window),
        # 時刻境界だけの品質。30分統計は、これと中間値から指標ごとの品質を求める。
        "boundary": {"completeness": quality.completeness.value, "codes": list(quality.codes)},
    }


type WindowKey = tuple[Finality, int]
"""(系列の確定区分, 開始時刻)。"""


@dataclass(frozen=True, slots=True)
class BaseWindowPlan:
    """基礎窓1個の再計算結果。入力も採用先もない窓は `aggregates` が空。"""

    start_ms: int
    finality: Finality
    quality: WindowQuality | None
    aggregates: Mapping[str, AggregatePlan]
    values: Mapping[str, object]


def _has_base_head(connection: sqlite3.Connection, key: SeriesKey, start_ms: int) -> bool:
    period_id = find_period(connection, key, start_ms, start_ms + BASE_WINDOW_MS, PERIOD_BASE)
    return period_id is not None and read_head(connection, period_id) is not None


def plan_base_window(
    reader: HeadReader,
    finality: Finality,
    boundary: tuple[int, int] | None,
    start_ms: int,
    evidence: Mapping[str, object],
) -> BaseWindowPlan | None:
    """基礎窓1個を現行headから再構成し、中間値ごとの候補を作る（同一内容なら改訂しない）。

    この実行で未照合の暫定headに依存する窓は計算できないため `None` を返す。
    """
    if start_ms % BASE_WINDOW_MS:
        raise ValueError("window start not aligned")
    generation_id = reader.generation_id
    view = view_for(finality, boundary)
    window = window_input(reader, view, start_ms)
    if _depends_on_unverified(reader, view, window):
        return None
    if (
        not window.blocks
        and window.previous is None
        and window.following is None
        and not _has_base_head(
            reader.connection, base_series(generation_id, ACC_BLOCK, finality), start_ms
        )
    ):
        # この窓について述べられる入力がない（未取得）。採用先があれば、欠損として置き換える。
        return BaseWindowPlan(start_ms, finality, None, {}, {})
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
                **_order_evidence(window),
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
    aggregates: dict[str, AggregatePlan] = {}
    for accumulator, value in parts.items():
        payload, bins = encode_accumulator(value)
        completeness, codes = accumulator_quality(
            accumulator, value, result.quality.completeness, result.quality.codes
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
        aggregates[accumulator] = plan_aggregate(
            reader.connection,
            base_series(generation_id, accumulator, finality),
            start_ms,
            start_ms + BASE_WINDOW_MS,
            PERIOD_BASE,
            candidate,
        )
    return BaseWindowPlan(start_ms, finality, result.quality, aggregates, parts)


# ---- 30分標準統計 -----------------------------------------------------------------------------


def _encode_value(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _encode_value(item) for key, item in value.items()}
    if value is None or type(value) in (int, Fraction):
        return value
    raise TypeError("unsupported metric value")


@dataclass(frozen=True, slots=True)
class _Half:
    """基礎窓1個の採用中間値。`completeness`/`codes` は時刻境界の品質、`heights` は最低・最高の高。"""

    start_ms: int
    revision: int | None
    content_digest: bytes | None
    completeness: Completeness
    codes: tuple[str, ...]
    heights: tuple[int, int] | None
    value: object | None


def _half(
    connection: sqlite3.Connection,
    key: SeriesKey,
    accumulator: str,
    start_ms: int,
    planned: BaseWindowPlan | None,
) -> _Half:
    """基礎窓の採用中間値。同じ計画で採用する候補があれば、それを採用後の値として使う。"""
    aggregate = None if planned is None else planned.aggregates.get(accumulator)
    if aggregate is not None and aggregate.outcome is AdoptOutcome.ADOPTED:
        assert planned is not None and planned.quality is not None
        return _Half(
            start_ms,
            aggregate.revision,
            aggregate.candidate.content_digest,
            planned.quality.completeness,
            planned.quality.codes,
            planned.quality.heights,
            planned.values[accumulator],
        )
    period_id = find_period(connection, key, start_ms, start_ms + BASE_WINDOW_MS, PERIOD_BASE)
    head = None if period_id is None else read_head(connection, period_id)
    if head is None:
        return _Half(start_ms, None, None, Completeness.GAP, ("block_missing",), None, None)
    boundary, heights = head.coverage["boundary"], head.coverage["heights"]
    assert isinstance(boundary, dict) and (heights is None or isinstance(heights, list))
    return _Half(
        start_ms,
        head.revision,
        head.content_digest,
        Completeness(boundary["completeness"]),
        tuple(str(code) for code in boundary["codes"]),
        None if heights is None else (int(heights[0]), int(heights[1])),
        decode_accumulator(accumulator, head.value, head.bins),
    )


@dataclass(frozen=True, slots=True)
class PeriodPlan:
    """30分固定窓1個の再計算結果。`deferred` は基礎窓の再計算待ちが残るため採用しないことを示す。"""

    start_ms: int
    finality: Finality
    deferred: bool
    aggregates: Mapping[str, AggregatePlan]


def plan_standard_period(
    connection: sqlite3.Connection,
    generation_id: bytes,
    finality: Finality,
    start_ms: int,
    evidence: Mapping[str, object],
    windows: Mapping[WindowKey, BaseWindowPlan],
) -> PeriodPlan:
    """30分固定窓の各指標を、2個の基礎窓の採用中間値から合成する。

    基礎窓がどちらもなければ何も作らない。
    """
    if start_ms % STANDARD_WINDOW_MS:
        raise ValueError("period start not aligned")
    aggregates: dict[str, AggregatePlan] = {}
    for accumulator in ACCUMULATORS:
        key = base_series(generation_id, accumulator, finality)
        parts = [
            _half(connection, key, accumulator, half, windows.get((finality, half)))
            for half in halves(start_ms)
        ]
        available = [part.value for part in parts if part.value is not None]
        if not available:
            continue
        merged = available[0]
        for other in available[1:]:
            merged = merged.merge(other)  # type: ignore[attr-defined]
        states = tuple(part.completeness for part in parts)
        codes = tuple(dict.fromkeys(code for part in parts for code in part.codes))
        if halves_contradicted((part.completeness, part.heights) for part in parts):
            states = (*states, Completeness.MISMATCH)
            codes = tuple(dict.fromkeys((*codes, "timestamp_order_mismatch")))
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
            aggregates[metric.metric_id] = plan_aggregate(
                connection,
                metric_series(generation_id, metric, finality),
                start_ms,
                start_ms + STANDARD_WINDOW_MS,
                PERIOD_STANDARD,
                candidate,
            )
    return PeriodPlan(start_ms, finality, False, aggregates)


def standard_periods(base_starts: Iterable[int]) -> list[int]:
    return sorted({start // STANDARD_WINDOW_MS * STANDARD_WINDOW_MS for start in base_starts})


# ---- 再計算の計画と反映 ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RecomputationPlan:
    """再計算1回分の候補。`deferred` は今回処理しない窓で、再計算待ちにする。

    `unverified` は `deferred` のうち、未照合の暫定headに依存するため計算できない窓。
    """

    windows: tuple[BaseWindowPlan, ...]
    deferred: tuple[WindowKey, ...]
    unverified: frozenset[WindowKey]
    periods: tuple[PeriodPlan, ...]


@dataclass(frozen=True, slots=True)
class RecomputationResult:
    windows: Mapping[WindowKey, dict[str, AdoptOutcome]] = field(default_factory=dict)
    periods: Mapping[WindowKey, dict[str, AdoptOutcome]] = field(default_factory=dict)


def _window_target(finality: Finality, start_ms: int) -> dict[str, object]:
    return {"start_ms": start_ms, "finality": finality.value}


def pending_windows(
    connection: sqlite3.Connection, generation_id: bytes, target_kind: str
) -> list[WindowKey]:
    """再計算待ちの窓・期間（登録順）。"""
    return [
        (Finality(str(item.target["finality"])), int(str(item.target["start_ms"])))
        for item in list_pending(connection, generation_id, target_kind)
    ]


def plan_recomputation(
    reader: HeadReader,
    boundary: tuple[int, int],
    evidence: Mapping[str, object],
    targets: Sequence[WindowKey],
    limit: int | None,
    periods: Iterable[WindowKey] = (),
) -> RecomputationPlan:
    """基礎窓 `targets` を順に再計算し、依存する30分統計の候補を作る（読取りだけ）。

    `limit` を超える窓は計算せず、再計算待ちにする。未照合の暫定headに依存する窓も待ちにし、`limit` には
    数えない（照合待ちの窓が、計算できる窓の処理を妨げない）。`periods` は追加で計算し直す30分統計。基礎窓の
    再計算待ちが残る30分統計は採用しない（未修復の値を現行の正常値にしない）。
    """
    connection, generation_id = reader.connection, reader.generation_id
    ordered = tuple(dict.fromkeys(targets))
    windows: dict[WindowKey, BaseWindowPlan] = {}
    deferred: list[WindowKey] = []
    unverified: set[WindowKey] = set()
    for target in ordered:
        if limit is not None and len(windows) >= limit:
            deferred.append(target)
            continue
        planned = plan_base_window(reader, target[0], boundary, target[1], evidence)
        if planned is None:
            deferred.append(target)
            unverified.add(target)
        else:
            windows[target] = planned
    waiting = (
        set(pending_windows(connection, generation_id, "base_window")) - windows.keys()
    ) | set(deferred)
    keys = [
        (finality, period)
        for finality in (Finality.FINALIZED, Finality.PROVISIONAL)
        for period in standard_periods(start for key, start in ordered if key is finality)
    ]
    plans: list[PeriodPlan] = []
    for finality, start in dict.fromkeys((*keys, *periods)):
        if any((finality, half) in waiting for half in halves(start)):
            plans.append(PeriodPlan(start, finality, True, {}))
        else:
            plans.append(
                plan_standard_period(connection, generation_id, finality, start, evidence, windows)
            )
    return RecomputationPlan(
        tuple(windows.values()), tuple(deferred), frozenset(unverified), tuple(plans)
    )


def apply_recomputation(
    connection: sqlite3.Connection,
    generation_id: bytes,
    plan: RecomputationPlan,
    run_id: str,
    now_ms: int,
) -> RecomputationResult:
    """候補の採用と再計算待ちの登録・解除を、呼出側の書込みトランザクション内で行う。"""
    ensure_definitions(connection)
    windows: dict[WindowKey, dict[str, AdoptOutcome]] = {}
    periods: dict[WindowKey, dict[str, AdoptOutcome]] = {}
    for finality, start in plan.deferred:
        register_pending(
            connection,
            generation_id,
            "base_window",
            _window_target(finality, start),
            run_id,
            "provisional_unverified"
            if (finality, start) in plan.unverified
            else "budget_exhausted",
            now_ms,
        )
    for window in plan.windows:
        windows[(window.finality, window.start_ms)] = {
            name: apply_aggregate(connection, aggregate, run_id, now_ms)
            for name, aggregate in window.aggregates.items()
        }
        target = _window_target(window.finality, window.start_ms)
        resolve_pending(connection, generation_id, "base_window", target)
    for period in plan.periods:
        target = _window_target(period.finality, period.start_ms)
        if period.deferred:
            register_pending(
                connection,
                generation_id,
                "metric_period",
                target,
                run_id,
                "recomputation_pending",
                now_ms,
            )
        else:
            resolve_pending(connection, generation_id, "metric_period", target)
        periods[(period.finality, period.start_ms)] = {
            name: apply_aggregate(connection, aggregate, run_id, now_ms)
            for name, aggregate in period.aggregates.items()
        }
    return RecomputationResult(windows, periods)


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
    """30分固定窓の採用済み指標を、再計算待ちと同じスナップショットで読む。"""
    metric = METRICS_BY_ID[metric_id]
    key = metric_series(generation_id, metric, finality)
    with consistent_read(connection):
        period_id = find_period(
            connection, key, start_ms, start_ms + STANDARD_WINDOW_MS, PERIOD_STANDARD
        )
        head = None if period_id is None else read_head(connection, period_id)
        pending = is_pending(
            connection, generation_id, "metric_period", _window_target(finality, start_ms)
        ) or any(
            is_pending(connection, generation_id, "base_window", _window_target(finality, half))
            for half in halves(start_ms)
        )
    if head is None:
        return None
    population = head.coverage.get("population", {})
    codes = head.coverage.get("codes", [])
    assert isinstance(population, dict) and isinstance(codes, list)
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


class StoredBaseWindow(NamedTuple):
    """採用済み基礎窓の中間値1件。`pending` が真なら再計算待ちで、現行正常値として使わない。"""

    head: AggregateHead
    value: object
    pending: bool


def read_base_window(
    connection: sqlite3.Connection,
    generation_id: bytes,
    accumulator: str,
    finality: Finality,
    start_ms: int,
) -> StoredBaseWindow | None:
    """採用済み基礎窓の中間値（復元済み）と品質を、再計算待ちと同じスナップショットで読む。"""
    key = base_series(generation_id, accumulator, finality)
    with consistent_read(connection):
        period_id = find_period(connection, key, start_ms, start_ms + BASE_WINDOW_MS, PERIOD_BASE)
        head = None if period_id is None else read_head(connection, period_id)
        pending = is_pending(
            connection, generation_id, "base_window", _window_target(finality, start_ms)
        )
    if head is None:
        return None
    return StoredBaseWindow(head, decode_accumulator(accumulator, head.value, head.bins), pending)
