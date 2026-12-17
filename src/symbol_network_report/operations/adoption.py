"""チャンク採用の原子更新（P03-01/02/08/09、保存設計6.2/6.3、統計設計2.6）。

取得元通信・正規化・検証（取得層）に続き、候補計算も書込みトランザクションの外で行う。採用は次の順に進む。

1. 読取りトランザクションの1つのスナップショットで、明細改訂・影響する基礎窓・30分統計の候補を計算する。
2. `write_transaction`（BEGIN IMMEDIATE）の開始後、世代・実行境界・採用head・設定・入力版が計画時と同じことを
   照合する。異なれば `AdoptionConflict` とし、何も変えない。
3. 明細改訂とhead → coverage・カーソル・縮小状態 → 基礎窓と30分統計 → 再計算待ち → data_revisionを更新する。

途中で失敗すれば全体をROLLBACKし、既存のhead・coverage・カーソル・統計を変えない。失敗の記録は別の短い
トランザクション。
"""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from ..acquisition.acquire import AcquisitionResult, RunContext
from ..acquisition.blocks import EmbeddedTransactionRecord, TransactionRecord
from ..acquisition.boundary import ChunkProgress
from ..core.numeric import HEIGHT_MAX, require_int
from ..core.quality import Finality, IdentityStatus
from ..core.ranges import HeightRange
from ..statistics.basic import BlockFact
from ..statistics.metrics import ACC_BLOCK
from ..statistics.windows import BASE_WINDOW_MS, base_window_start
from ..storage.aggregates import (
    AdoptOutcome,
    SeriesBoundary,
    load_series_boundary,
    mismatched_periods,
    period_starts,
    save_series_boundary,
)
from ..storage.blocks import (
    FIXED_FINALIZED_REVISION,
    BlockOutcome,
    BlockPlan,
    HeadChange,
    HeadReader,
    HeadView,
    apply_block,
    build_block_candidate,
    fixed_finalized_fact,
    head_hash,
    mark_verified,
    plan_block,
    provisional_heights_above,
    release_provisional,
    unassigned_heights,
    verify_heads,
)
from ..storage.chain import (
    GenerationEpoch,
    SettingsRange,
    active_generation,
    generation_epoch,
    settings_at,
    settings_ranges,
)
from ..storage.codec import dump_json
from ..storage.errors import AdoptionConflict
from ..storage.progress import (
    DATA_KINDS,
    apply_coverage,
    confirm_link_boundary,
    load_progress,
    refresh_assignments,
    remove_coverage,
    replace_progress,
    save_progress,
    update_cursor,
)
from ..storage.transaction import (
    bump_data_revision,
    current_data_revision,
    read_transaction,
    write_transaction,
)
from .aggregation import (
    RecomputationPlan,
    WindowKey,
    apply_recomputation,
    base_series,
    pending_windows,
    plan_recomputation,
    view_for,
)


@dataclass(frozen=True, slots=True)
class ChunkAdoption:
    """採用結果。`changes` が空なら明細は同一内容で改訂なし。"""

    chunk: HeightRange
    finality: Finality
    changes: tuple[HeadChange, ...]
    windows: dict[tuple[Finality, int], dict[str, AdoptOutcome]] = field(default_factory=dict)
    periods: dict[tuple[Finality, int], dict[str, AdoptOutcome]] = field(default_factory=dict)
    pending_windows: tuple[tuple[Finality, int], ...] = ()
    unassigned_heights: tuple[HeightRange, ...] = ()
    conflict_heights: tuple[int, ...] = ()
    """採用値と矛盾する取得結果を確認した高さ（値は維持し、訂正・再照合待ち）。"""
    released_heights: tuple[int, ...] = ()
    """固定境界の外になったため採用先から外した暫定の高さ（履歴は残り、再取得で復帰する）。"""


def _verify_context(
    connection: sqlite3.Connection, context: RunContext, result: AcquisitionResult
) -> tuple[bytes, HeightRange, Finality]:
    """実行・世代・固定境界と取得結果の照合。計画時と、BEGIN IMMEDIATE後（保存設計6.2手順3）に行う。"""
    if not result.adoptable or result.records is None:
        raise AdoptionConflict("result_not_adoptable")
    if result.run_id != context.run_id or result.network != context.network:
        raise AdoptionConflict("run_mismatch")
    generation_id = _verify_run(connection, context)
    if result.generation_id != generation_id:
        raise AdoptionConflict("generation_mismatch")
    chunk, finality = result.requested_range, result.requested_finality
    if chunk is None or finality not in (Finality.FINALIZED, Finality.PROVISIONAL):
        raise AdoptionConflict("invalid_chunk")
    allowed = _allowed_heights(context, finality)
    if chunk.start < allowed[0] or chunk.end > allowed[1]:
        raise AdoptionConflict("chunk_outside_boundary")
    return generation_id, chunk, finality


def _boundary(context: RunContext) -> tuple[int, int]:
    """実行開始時に固定した (F, P)。"""
    if context.boundary is None:
        raise AdoptionConflict("identity_unverified")
    return context.boundary.finalized_height, context.boundary.provisional_ceiling


def _allowed_heights(context: RunContext, finality: Finality) -> tuple[int, int]:
    """固定境界で採用できる高さ（両端を含む）。確定は1..F、暫定はF+1..P。"""
    finalized, ceiling = _boundary(context)
    return (1, finalized) if finality is Finality.FINALIZED else (finalized + 1, ceiling)


def _verify_run(connection: sqlite3.Connection, context: RunContext) -> bytes:
    """実行の照合。オンチェーン処理を保留・停止した実行では、境界・head・統計を変えない（取得設計3.2）。"""
    if context.identity_status is not IdentityStatus.VERIFIED or context.boundary is None:
        raise AdoptionConflict("identity_unverified")
    if not context.onchain_allowed:
        raise AdoptionConflict("onchain_not_allowed")
    generation_id = context.generation_id
    if generation_id is None:
        raise AdoptionConflict("generation_mismatch")
    active = active_generation(connection, context.network)
    if active is None or active.generation_id != generation_id:
        raise AdoptionConflict("generation_not_active")
    boundary_row = connection.execute(
        "SELECT generation_id, finalized_height, provisional_ceiling, finalized_hash "
        "FROM run_network_boundaries WHERE run_id = ? AND network_identifier = ?",
        (context.run_id, context.network.value),
    ).fetchone()
    boundary = context.boundary
    if boundary_row != (
        generation_id,
        boundary.finalized_height,
        boundary.provisional_ceiling,
        boundary.finalized_hash,
    ):
        raise AdoptionConflict("run_boundary_mismatch")
    state = connection.execute(
        "SELECT state FROM collection_runs WHERE run_id = ?", (context.run_id,)
    ).fetchone()
    if state != ("running",):
        raise AdoptionConflict("run_not_running")
    return generation_id


def _check_epoch(connection: sqlite3.Connection, generation_id: bytes, result: AcquisitionResult):
    """取得時のUTC変換が保存済みの世代epochと一致するか（異なる設定版の暗黙混在を防ぐ）。"""
    epoch = generation_epoch(connection, generation_id)
    assert result.records is not None
    for block in result.records.blocks:
        if block.timestamp_utc_ms is None:
            continue
        if (
            epoch.epoch_adjustment_seconds is None
            or block.timestamp_ms is None
            or block.timestamp_utc_ms != epoch.epoch_adjustment_seconds * 1000 + block.timestamp_ms
        ):
            raise AdoptionConflict("settings_mismatch")
    return epoch


# ---- 書込み前後で一致を確認する入力 --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Inputs:
    """候補計算に使った保存済み入力の版（保存設計6.2手順3の照合対象）。"""

    data_revision: int
    settings: tuple[SettingsRange, ...]
    epoch: GenerationEpoch
    series_boundary: SeriesBoundary | None
    heads: Mapping[tuple[int, Finality], int]


def _read_inputs(
    connection: sqlite3.Connection,
    generation_id: bytes,
    heads: Mapping[tuple[int, Finality], int],
) -> _Inputs:
    return _Inputs(
        data_revision=current_data_revision(connection),
        settings=tuple(settings_ranges(connection, generation_id)),
        epoch=generation_epoch(connection, generation_id),
        series_boundary=load_series_boundary(connection, generation_id),
        heads=heads,
    )


def _verify_inputs(connection: sqlite3.Connection, generation_id: bytes, planned: _Inputs) -> None:
    if _read_inputs(connection, generation_id, planned.heads) != planned:
        raise AdoptionConflict("input_changed")
    verify_heads(connection, generation_id, planned.heads)


# ---- 影響範囲 --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _BoundaryChange:
    """暫定系列の固定境界と実行の変化。

    `ranges` は、暫定系列に含まれるかどうか、またはこの実行で照合済みかどうかが変わる高さ。
    """

    boundary: tuple[int, int]
    changed: bool
    released: tuple[int, ...]
    ranges: tuple[HeightRange, ...]


def _head_reader(
    connection: sqlite3.Connection, generation_id: bytes, context: RunContext
) -> HeadReader:
    """保存済みheadの読取り。実行開始時に照合した固定Fの時刻を、高Fの採用前でも順序の照合に使う。"""
    boundary, check = context.boundary, context.finalization
    epoch = generation_epoch(connection, generation_id).epoch_adjustment_seconds
    fixed = None
    if (
        boundary is not None
        and check is not None
        and check.verified
        and check.finalized_timestamp_ms is not None
        and epoch is not None
    ):
        fixed = fixed_finalized_fact(
            boundary.finalized_height,
            boundary.finalized_hash,
            epoch * 1000 + check.finalized_timestamp_ms,
        )
    return HeadReader(connection, generation_id, context.run_id, fixed)


def _plan_boundary(reader: HeadReader, context: RunContext) -> _BoundaryChange:
    """今回の固定境界の外になった暫定headを外し、前回の境界との差から影響する高さを求める。

    以前の暫定高が今回のPを超えた場合は対象外とし、Pが戻っても再取得で確認するまで採用先に戻さない
    （取得設計3.5）。F以下へ移った暫定headは、確定系で採用するまで残す。実行が替われば、残る暫定headも
    この実行で照合するまで暫定系列に使えない（統計設計2.3）。
    """
    boundary = _boundary(context)
    previous = load_series_boundary(reader.connection, reader.generation_id)
    released = provisional_heights_above(reader.connection, reader.generation_id, max(boundary))
    for height in released:
        reader.release(height)
    ranges = [HeightRange(released[0], released[-1])] if released else []
    if previous is not None:
        ranges.extend(
            HeightRange(min(old, new) + 1, max(old, new))
            for old, new in zip(previous.heights, boundary, strict=True)
            if old != new
        )
    current = SeriesBoundary(boundary, context.run_id)
    if previous != current:
        view = view_for(Finality.PROVISIONAL, boundary)
        ranges.extend(_span(reader.unverified_in(view, 1, HEIGHT_MAX)))
    return _BoundaryChange(boundary, previous != current, released, tuple(ranges))


def _span(heights: Iterable[int]) -> tuple[HeightRange, ...]:
    """高さ全体を覆う1つの範囲（空なら空）。"""
    ordered = sorted(heights)
    return (HeightRange(ordered[0], ordered[-1]),) if ordered else ()


def _apply_boundary(
    connection: sqlite3.Connection,
    generation_id: bytes,
    change: _BoundaryChange,
    run_id: str,
    now_ms: int,
) -> None:
    if change.changed:
        save_series_boundary(connection, generation_id, change.boundary, run_id, now_ms)
    if change.released:
        release_provisional(connection, generation_id, change.released)
        outside = HeightRange(max(change.boundary) + 1, HEIGHT_MAX)
        for data_kind in DATA_KINDS:
            remove_coverage(connection, generation_id, Finality.PROVISIONAL, data_kind, outside)
        _refresh_assignments(connection, generation_id, outside, run_id, now_ms)


def _refresh_assignments(
    connection: sqlite3.Connection, generation_id: bytes, rng: HeightRange, run_id: str, now_ms: int
) -> None:
    refresh_assignments(
        connection,
        generation_id,
        rng,
        lambda start, end: unassigned_heights(connection, generation_id, start, end),
        run_id,
        now_ms,
    )


def _windows_between(first_ms: int, last_ms: int) -> range:
    return range(base_window_start(first_ms), last_ms + 1, BASE_WINDOW_MS)


def _changed_head_windows(
    reader: HeadReader, view: HeadView, changes: Iterable[HeadChange]
) -> tuple[set[int], set[int]]:
    """変化したheadの旧窓・新窓と、隣接高（生成間隔・時刻境界）の窓。時刻不明の高さも返す。"""
    times: list[int] = []
    unassigned: set[int] = set()
    heights: set[int] = set()
    for change in changes:
        heights.add(change.height)
        for value in (change.old_timestamp_utc_ms, change.new_timestamp_utc_ms):
            if value is not None:
                times.append(value)
    if not heights:
        return set(), set()
    low, high = min(heights), max(heights)
    for fact in reader.in_heights(view, max(1, low - 1), high + 1):
        if fact.timestamp_utc_ms is None:
            if low <= fact.height <= high:
                unassigned.add(fact.height)
            continue
        times.append(fact.timestamp_utc_ms)
    if not times:
        return set(), unassigned
    return set(_windows_between(min(times), max(times))), unassigned


def _boundary_windows(reader: HeadReader, rng: HeightRange) -> set[int]:
    """境界の変化で系列への出入りがあり得る高さと、その隣接高の窓。"""
    result: set[int] = set()
    previous: tuple[int, int, int] | None = None
    for height, times in sorted(reader.head_times(max(1, rng.start - 1), rng.end + 1).items()):
        for time in times:
            result.add(base_window_start(time))
        first, last = min(times), max(times)
        if previous is not None and previous[0] + 1 == height:
            # 時刻順と高さ順が逆転していても、2つの高の間の窓をすべて含める。
            result.update(_windows_between(min(previous[1], first), max(previous[2], last)))
        previous = (height, first, last)
    return result


def _existing_windows(
    reader: HeadReader,
    view: HeadView,
    finality: Finality,
    rng: HeightRange,
    changed_times: Iterable[int] = (),
    *,
    disordered: bool,
) -> list[int]:
    """範囲の前後で系列に含まれるheadまでの間にある、採用済みの窓。

    欠損・空の窓は離れた高のheadを境界の根拠にするため、隣接高の窓だけでは足りない。空の窓の境界は時刻で
    選ぶので、高さの前後に加えて、範囲内のheadと時刻で隣り合うheadまでを含める（時刻順が高さ順と逆転した
    場合にも、影響する窓を落とさない）。`changed_times` は変化したheadの新旧の時刻。
    `disordered` なら、範囲より高いのに早い高・低いのに遅い高まで広げる（離れた窓が、範囲のheadを時刻順の
    矛盾の根拠にし得るため）。
    """
    before, after = reader.surrounding_times(view, rng.start, rng.end)
    times = {t for found in reader.head_times(rng.start, rng.end).values() for t in found}
    times.update(changed_times)
    if disordered:
        times |= reader.reversed_times(view, rng.start, rng.end)
    if times:
        earlier = reader.before_time(view, min(times))
        later = reader.at_or_after_time(view, max(times) + 1)
        if before is not None:
            before = None if earlier is None else min(before, _time(earlier), *times)
        if after is not None:
            after = None if later is None else max(after, _time(later), *times)
    return period_starts(
        reader.connection,
        base_series(reader.generation_id, ACC_BLOCK, finality),
        None if before is None else base_window_start(before),
        after,
    )


def _crossing_windows(
    reader: HeadReader, view: HeadView, finality: Finality, ranges: Iterable[HeightRange]
) -> set[int]:
    """時刻不明の有無を調べる高さに `ranges` を含み得る、採用済みの窓。

    時刻順が高さ順と逆転していると、範囲のheadやその前後とは時刻が離れた窓も、その高さを挟む。
    """
    series = base_series(reader.generation_id, ACC_BLOCK, finality)
    return {
        start
        for first, last in reader.spans_crossing(view, ranges)
        for start in period_starts(
            reader.connection, series, None if first is None else base_window_start(first), last
        )
    }


def _disordered(
    reader: HeadReader, view: HeadView, finality: Finality, ranges: Iterable[HeightRange]
) -> bool:
    """時刻順の逆転があり得るか。なければ、影響する窓を探すために全headを読まない。

    逆転したheadを含む窓は、不一致か再計算待ちになっている。今回の採用で初めて生じる逆転は、範囲の前後の
    高との順序で分かる。
    """
    series = base_series(reader.generation_id, ACC_BLOCK, finality)
    return (
        next(mismatched_periods(reader.connection, series), None) is not None
        or bool(pending_windows(reader.connection, reader.generation_id, "base_window"))
        or not all(reader.ordered(view, rng.start, rng.end) for rng in ranges)
        or not reader.fixed_in_order(view)
    )


def _fixed_windows(reader: HeadReader, view: HeadView, finality: Finality) -> set[int]:
    """固定Fが替わった実行で計算し直す、採用済みの窓。

    前の固定Fを採用前のまま時刻順の矛盾の根拠にした窓と、今回の固定Fと時刻順が矛盾し得る窓。
    """
    series = base_series(reader.generation_id, ACC_BLOCK, finality)
    result: set[int] = set()
    for start, coverage in mismatched_periods(reader.connection, series):
        evidence = coverage.get("order_evidence", ())
        assert isinstance(evidence, list | tuple)
        if any(int(item[2]) == FIXED_FINALIZED_REVISION for item in evidence):
            result.add(start)
    fixed = reader.fixed(view)
    if fixed is not None and not reader.fixed_in_order(view):
        rng = HeightRange(fixed.height, fixed.height)
        result.update(
            _existing_windows(reader, view, finality, rng, (_time(fixed),), disordered=True)
        )
    return result


def _time(fact: BlockFact) -> int:
    assert fact.timestamp_utc_ms is not None
    return fact.timestamp_utc_ms


def _targets(
    reader: HeadReader, changes: Iterable[HeadChange], boundary: _BoundaryChange
) -> tuple[list[WindowKey], set[int]]:
    """再計算する基礎窓と、時刻不明で窓に帰属できない高さ。

    確定headの変化は確定系列と暫定（合成）系列の両方、暫定headと固定境界の変化は暫定系列だけに影響する。
    """
    everything = list(changes)
    targets: list[WindowKey] = []
    unassigned: set[int] = set()
    for finality in (Finality.FINALIZED, Finality.PROVISIONAL):
        provisional = finality is Finality.PROVISIONAL
        selected = [c for c in everything if provisional or c.finality is finality]
        view = view_for(finality, boundary.boundary)
        starts, unknown = _changed_head_windows(reader, view, selected)
        unassigned |= unknown
        ranges = list(boundary.ranges) if provisional else []
        changed = _span(change.height for change in selected)
        disordered = _disordered(reader, view, finality, (*ranges, *changed))
        if not disordered:
            reader.mark_ordered(view)
        elif boundary.changed:
            starts |= _fixed_windows(reader, view, finality)
        for rng in ranges:
            starts |= _boundary_windows(reader, rng)
            starts.update(_existing_windows(reader, view, finality, rng, disordered=disordered))
        for rng in changed:
            times = [
                time
                for change in selected
                for time in (change.old_timestamp_utc_ms, change.new_timestamp_utc_ms)
                if time is not None
            ]
            starts.update(
                _existing_windows(reader, view, finality, rng, times, disordered=disordered)
            )
        ranges.extend(_span(c.height for c in selected if c.assignment_changed))
        starts |= _crossing_windows(reader, view, finality, ranges)
        targets.extend((finality, start) for start in sorted(starts))
    return targets, unassigned


def _evidence(context: RunContext) -> dict[str, object]:
    boundary = context.boundary
    assert boundary is not None
    return {
        "run_id": context.run_id,
        "height": boundary.height,
        "finalized_height": boundary.finalized_height,
        "provisional_ceiling": boundary.provisional_ceiling,
        "observed_at_ms": boundary.observed_at_ms,
    }


# ---- チャンク採用 -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ChunkPlan:
    generation_id: bytes
    chunk: HeightRange
    finality: Finality
    blocks: Mapping[int, BlockPlan]
    boundary: _BoundaryChange
    recomputation: RecomputationPlan
    unassigned: frozenset[int]
    inputs: _Inputs

    @property
    def changes(self) -> tuple[HeadChange, ...]:
        return tuple(change for plan in self.blocks.values() for change in plan.changes)


def _plan_blocks(
    connection: sqlite3.Connection,
    generation_id: bytes,
    chunk: HeightRange,
    finality: Finality,
    result: AcquisitionResult,
) -> dict[int, BlockPlan]:
    epoch = _check_epoch(connection, generation_id, result)
    records = result.records
    assert records is not None
    top: dict[int, list[TransactionRecord]] = defaultdict(list)
    embedded: dict[int, list[EmbeddedTransactionRecord]] = defaultdict(list)
    for tx in records.transactions.top_level:
        top[tx.height].append(tx)
    for child in records.transactions.embedded:
        embedded[child.height].append(child)
    plans: dict[int, BlockPlan] = {}
    for block in records.blocks:
        if not chunk.start <= block.height <= chunk.end or block.height in plans:
            raise AdoptionConflict("block_outside_chunk")
        candidate = build_block_candidate(
            block,
            records.transactions.checks.get(block.height),
            top.get(block.height, ()),
            embedded.get(block.height, ()),
            records.statements.get(block.height),
            records.rewards.get(block.height),
            settings_at(connection, generation_id, block.height),
            epoch.settings_version,
        )
        plans[block.height] = plan_block(connection, candidate, finality)
    return plans


def _plan_chunk(
    connection: sqlite3.Connection,
    context: RunContext,
    result: AcquisitionResult,
    window_limit: int | None,
) -> _ChunkPlan:
    """保存済みの入力と取得結果から、明細改訂と統計の候補を計算する（読取りだけ）。"""
    with read_transaction(connection):
        generation_id, chunk, finality = _verify_context(connection, context, result)
        blocks = _plan_blocks(connection, generation_id, chunk, finality, result)
        reader = _head_reader(connection, generation_id, context)
        boundary = _plan_boundary(reader, context)
        if finality is Finality.PROVISIONAL:
            # 内容が同じでも、この実行で照合したことで使えるようになる高さ。
            confirmed = _span(reader.unverified & blocks.keys())
            boundary = replace(boundary, ranges=(*boundary.ranges, *confirmed))
        for plan in blocks.values():
            reader.plan(plan)
        changes = [change for plan in blocks.values() for change in plan.changes]
        targets, unassigned = _targets(reader, changes, boundary)
        recomputation = plan_recomputation(
            reader, boundary.boundary, _evidence(context), targets, window_limit
        )
        return _ChunkPlan(
            generation_id=generation_id,
            chunk=chunk,
            finality=finality,
            blocks=blocks,
            boundary=boundary,
            recomputation=recomputation,
            unassigned=frozenset(unassigned),
            inputs=_read_inputs(connection, generation_id, reader.used),
        )


def _remaining(pending: HeightRange, chunk: HeightRange) -> HeightRange | None:
    """先頭のチャンクを処理した後に残る未処理範囲。"""
    if chunk.start != pending.start or chunk.end > pending.end:
        raise AdoptionConflict("progress_mismatch")
    return None if chunk.end == pending.end else HeightRange(chunk.end + 1, pending.end)


def _verify_progress(
    connection: sqlite3.Connection,
    context: RunContext,
    chunk: HeightRange,
    finality: Finality,
    current: ChunkProgress,
    after: ChunkProgress | None,
) -> None:
    """採用したチャンクだけが未処理範囲から除かれることを確認する（保存設計6.1）。

    `after` の未処理範囲は、`current` から今回のチャンクを除いた残りと一致しなければならない。保存済みの
    未処理範囲と重なる場合は、今回の固定境界で取得できる部分を `current` がすべて引き継ぐことも確認する。
    """
    if current.generation_id != context.generation_id or current.finality is not finality:
        raise AdoptionConflict("progress_mismatch")
    remaining = _remaining(current.pending, chunk)
    if (None if after is None else after.pending) != remaining or (
        after is not None and not current.same_target(after)
    ):
        raise AdoptionConflict("progress_mismatch")
    allowed = _allowed_heights(context, finality)
    for stored in load_progress(
        connection, current.generation_id, current.data_kind, finality, current.scope_key
    ):
        if stored.pending.end < current.pending.start or stored.pending.start > current.pending.end:
            continue
        low, high = max(allowed[0], stored.pending.start), min(allowed[1], stored.pending.end)
        if current.width > stored.width or (
            low <= high and not (current.pending.start <= low and high <= current.pending.end)
        ):
            raise AdoptionConflict("progress_mismatch")


def _adopted(plan: BlockPlan, data_kind: str) -> bool:
    """候補の対象データを採用した（同一内容を含む）か。採用値と矛盾した・項目が欠けた候補は採用していない。"""
    taken = plan.outcome in (BlockOutcome.ADOPTED, BlockOutcome.UNCHANGED)
    if data_kind == "blocks":
        return taken
    # 別の項目のために候補を採用しなくても、採用中の改訂が持つ明細と一致すれば処理済みとする。候補だけが
    # 明細を持つ場合は、その明細を保存していないので未処理とする。
    return plan.holds_details(data_kind) and (
        taken or (data_kind not in plan.conflicts and data_kind not in plan.incomplete)
    )


def _missed_heights(
    result: AcquisitionResult, chunk: HeightRange, data_kind: str, blocks: Mapping[int, BlockPlan]
) -> set[int]:
    """採用したチャンクのうち、対象データを実際には採用できなかった高さ。

    欠損した高さと、採用値との矛盾・項目の欠落のため候補を採用しなかった高さ。取引・Statementは、取得時の
    明細の照合が揃わなかった高さと、採用後の改訂が明細を持たない高さも含む。
    """
    requested = set(range(chunk.start, chunk.end + 1))
    done = {height for height, plan in blocks.items() if _adopted(plan, data_kind)}
    for coverage in result.coverage:
        if coverage.data_kind == data_kind and data_kind != "blocks":
            done &= {
                height
                for item in coverage.validated_height_ranges
                for height in range(item.start, item.end + 1)
            }
    return requested - done


def _apply_progress(
    connection: sqlite3.Connection,
    context: RunContext,
    current: ChunkProgress,
    after: ChunkProgress | None,
    missed: Iterable[int],
) -> None:
    """採用できた高さだけを未処理範囲から除く。採用できなかった高さは、次回読み直す範囲として残す。

    今回のPを超える未処理範囲は、取得せずに保持する（Pが戻れば再開する）。F以下へ移った暫定の範囲は、確定系で
    独立に取得するため除く（取得設計3.5）。
    """
    remaining = [
        replace(
            current,
            pending=item,
            reason="heights_not_adopted",
            updated_run_id=context.run_id,
            min_width_failed=False,
        )
        for item in _ranges(missed)
    ]
    if after is not None:
        remaining.append(after)
    low, _ = _allowed_heights(context, current.finality)
    replace_progress(connection, current, remaining, low)


def adopt_chunk(
    connection: sqlite3.Connection,
    context: RunContext,
    result: AcquisitionResult,
    now_ms: int,
    *,
    progress: tuple[ChunkProgress, ChunkProgress | None] | None = None,
    window_limit: int | None = None,
) -> ChunkAdoption:
    """採用可能な取得結果を1トランザクションで採用する。

    `progress` は (採用前の継続状態, 成功後の状態または完了時None)。成功採用と同時に、実際に採用できた高さ
    だけを除いて保存・解除し、チャンク内の採用できなかった高は別の未処理範囲として残す。`window_limit` を
    超える影響窓は無効化して再計算待ちに登録する（旧headを現行正常値にしない）。候補の計算後に保存済みの
    入力が変わっていれば `AdoptionConflict("input_changed")` とし、何も変えない（呼出側は同じ取得結果から
    計算し直せる）。
    """
    require_int(now_ms, 0)
    if window_limit is not None:
        require_int(window_limit, 0)
    plan = _plan_chunk(connection, context, result, window_limit)
    generation_id, chunk, finality = plan.generation_id, plan.chunk, plan.finality
    run_id = context.run_id
    with write_transaction(connection):
        _verify_context(connection, context, result)
        _verify_inputs(connection, generation_id, plan.inputs)
        if progress is not None:
            _verify_progress(connection, context, chunk, finality, *progress)
        _apply_boundary(connection, generation_id, plan.boundary, run_id, now_ms)
        for block in plan.blocks.values():
            apply_block(connection, block, run_id, now_ms)
        for coverage in result.coverage:
            apply_coverage(
                connection,
                generation_id,
                finality,
                coverage,
                run_id,
                **_coverage_heights(coverage.data_kind, plan.blocks),
            )
        _refresh_assignments(connection, generation_id, chunk, run_id, now_ms)
        if finality is Finality.FINALIZED:
            confirm_link_boundary(connection, generation_id, chunk.end, run_id)
            for data_kind in DATA_KINDS:
                remove_coverage(connection, generation_id, Finality.PROVISIONAL, data_kind, chunk)
                update_cursor(connection, generation_id, data_kind, run_id, chunk.start)
        if progress is not None:
            missed = _missed_heights(result, chunk, progress[0].data_kind, plan.blocks)
            _apply_progress(connection, context, *progress, missed)
        recomputed = apply_recomputation(
            connection, generation_id, plan.recomputation, run_id, now_ms
        )
        bump_data_revision(connection)
    return ChunkAdoption(
        chunk=chunk,
        finality=finality,
        changes=plan.changes,
        windows=dict(recomputed.windows),
        periods=dict(recomputed.periods),
        pending_windows=plan.recomputation.deferred,
        # epoch未確認等でUTC時刻がなく窓へ帰属できない高さ。待ちの登録・解除は `refresh_assignments` で行う。
        unassigned_heights=_ranges(plan.unassigned),
        conflict_heights=tuple(
            sorted(h for h, b in plan.blocks.items() if b.outcome is BlockOutcome.CONFLICT)
        ),
        released_heights=plan.boundary.released,
    )


def _coverage_heights(data_kind: str, adoptions: Mapping[int, BlockPlan]) -> dict[str, list[int]]:
    """採用改訂の内容とcoverageを一致させるための高さの区分。

    ブロックの区間は存在とhash連結を示すので、hashが置き換わった高さだけ以前の状態を破棄する（項目の
    矛盾は改訂の根拠と指標の品質で示す）。取引・Statementの区間は採用改訂が持つ内容を示す。値を採用しない
    候補でも、読み直して以前の矛盾を解消した高さは、改訂と同じく新しい状態にする。
    """
    if data_kind == "blocks":
        return {
            "replaced": [
                height
                for height, adoption in adoptions.items()
                if any(
                    change.new_hash is not None and change.old_hash not in (None, change.new_hash)
                    for change in adoption.changes
                )
            ]
        }
    result: dict[str, list[int]] = {"replaced": [], "kept": [], "conflicting": []}
    for height, adoption in adoptions.items():
        if adoption.outcome is BlockOutcome.ADOPTED or data_kind in adoption.resolved:
            result["replaced"].append(height)
        elif adoption.outcome is BlockOutcome.CONFLICT and data_kind in adoption.conflicts:
            result["conflicting"].append(height)
        elif adoption.outcome is not BlockOutcome.UNCHANGED:
            result["kept"].append(height)
    return result


def _ranges(heights: Iterable[int]) -> tuple[HeightRange, ...]:
    ordered = sorted(set(heights))
    result: list[HeightRange] = []
    for height in ordered:
        if result and result[-1].end + 1 == height:
            result[-1] = HeightRange(result[-1].start, height)
        else:
            result.append(HeightRange(height, height))
    return tuple(result)


def record_attempt(connection: sqlite3.Connection, result: AcquisitionResult, now_ms: int) -> None:
    """採用しなかった取得結果を別の短いトランザクションで試行履歴へ記録する（保存設計6.2手順6）。"""
    with write_transaction(connection):
        chunk = result.requested_range
        generation_id = result.generation_id
        registered = (
            generation_id is not None
            and connection.execute(
                "SELECT 1 FROM chain_generations WHERE generation_id = ?", (generation_id,)
            ).fetchone()
            is not None
        )
        connection.execute(
            "INSERT INTO acquisition_attempts (run_id, network_identifier, generation_id, operation, "
            "scope, start_height, end_height, started_at_ms, finished_at_ms, acquisition, issue_json, "
            "evidence_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                result.run_id,
                result.network.value,
                generation_id if registered else None,
                result.operation,
                None if result.requested_finality is None else result.requested_finality.value,
                None if chunk is None else chunk.start,
                None if chunk is None else chunk.end,
                result.started_at_ms,
                max(result.finished_at_ms, result.started_at_ms, 0),
                result.acquisition.value,
                dump_json(
                    {
                        "codes": sorted({issue.code for issue in result.issues}),
                        "failure_code": result.failure_code,
                        "disposition": result.disposition.value,
                    }
                ),
                dump_json({"adoptable": result.adoptable, "recorded_at_ms": now_ms}),
            ),
        )


def save_shrunk_progress(connection: sqlite3.Connection, progress: ChunkProgress) -> None:
    """縮小を決めた時点で継続状態を短いトランザクションで記録する（保存設計6.1）。"""
    with write_transaction(connection):
        save_progress(connection, progress)


def _confirm_provisional(
    reader: HeadReader, context: RunContext, confirmed: Mapping[int, bytes]
) -> list[int]:
    """取得元のhashと一致した暫定headを照合済みとして読む。新たに照合した高さを返す。"""
    allowed = _allowed_heights(context, Finality.PROVISIONAL)
    matched: list[int] = []
    for height, block_hash in sorted(confirmed.items()):
        if not allowed[0] <= height <= allowed[1]:
            raise AdoptionConflict("height_outside_boundary")
        stored = head_hash(reader.connection, reader.generation_id, height, Finality.PROVISIONAL)
        if stored != block_hash:
            raise AdoptionConflict("provisional_hash_mismatch")
        if height in reader.unverified:
            matched.append(height)
    reader.unverified.difference_update(matched)
    return matched


def recompute_pending(
    connection: sqlite3.Connection,
    context: RunContext,
    now_ms: int,
    limit: int,
    *,
    confirmed: Mapping[int, bytes] | None = None,
) -> int:
    """再計算待ちの基礎窓・指標期間を現行入力から再計算し、採用と解除を同一トランザクションで行う。

    固定境界か実行が前回の暫定系列と異なれば、影響する窓も対象に加える（チャンクの採用がない実行でも、
    範囲外になった暫定値や未照合の暫定値を現行値として残さない）。`limit` を超える窓と、未照合の暫定headに
    依存する窓は再計算待ちにする。戻り値は処理した窓の数。

    `confirmed` は、この実行で取得元のhashと照合し、一致した暫定の高さとhash（取得設計3.5の差分照合）。
    明細を再取得しなくても照合済みとして扱う。保存済みの暫定headと異なれば `AdoptionConflict` とする。
    """
    require_int(limit, 1)
    run_id = context.run_id
    with read_transaction(connection):
        generation_id = _verify_run(connection, context)
        reader = _head_reader(connection, generation_id, context)
        boundary = _plan_boundary(reader, context)
        matched = _confirm_provisional(reader, context, confirmed or {})
        boundary = replace(boundary, ranges=(*boundary.ranges, *_span(matched)))
        affected, _ = _targets(reader, (), boundary)
        plan = plan_recomputation(
            reader,
            boundary.boundary,
            {**_evidence(context), "recomputed": True},
            [*pending_windows(connection, generation_id, "base_window"), *affected],
            limit,
            pending_windows(connection, generation_id, "metric_period"),
        )
        inputs = _read_inputs(connection, generation_id, reader.used)
    if not (
        plan.windows
        or any(not period.deferred for period in plan.periods)
        or boundary.changed
        or boundary.released
        or matched
    ):
        return 0
    with write_transaction(connection):
        _verify_run(connection, context)
        _verify_inputs(connection, generation_id, inputs)
        _apply_boundary(connection, generation_id, boundary, run_id, now_ms)
        mark_verified(connection, generation_id, Finality.PROVISIONAL, matched, run_id)
        apply_recomputation(connection, generation_id, plan, run_id, now_ms)
        bump_data_revision(connection)
    return len(plan.windows)
