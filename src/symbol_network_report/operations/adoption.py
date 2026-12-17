"""チャンク採用の原子更新（P03-01/02/08/09、保存設計6.2/6.3、統計設計2.6）。

取得元通信・正規化・検証は書込みトランザクションの外（取得層）で済ませ、ここでは1つの
`write_transaction` 内で、世代・境界・保存済みheadの照合 → 明細改訂とhead → coverage・カーソル・
縮小状態 → 影響する基礎窓と30分統計 → 必要な再計算待ち → data_revision を更新する。途中で失敗すれば
全体をROLLBACKし、既存のhead・coverage・カーソル・統計を変えない。失敗の記録は別の短いトランザクション。
"""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from ..acquisition.acquire import AcquisitionResult, RunContext
from ..acquisition.blocks import EmbeddedTransactionRecord, TransactionRecord
from ..acquisition.boundary import ChunkProgress
from ..core.numeric import require_int
from ..core.quality import Finality, IdentityStatus
from ..core.ranges import HeightRange
from ..statistics.windows import BASE_WINDOW_MS, base_window_start
from ..storage.aggregates import AdoptOutcome
from ..storage.blocks import (
    BlockAdoption,
    BlockOutcome,
    HeadChange,
    HeadView,
    adopt_block,
    build_block_candidate,
    facts_in_heights,
    unassigned_heights,
)
from ..storage.chain import active_generation, generation_epoch, settings_at
from ..storage.codec import dump_json
from ..storage.errors import AdoptionConflict
from ..storage.progress import (
    DATA_KINDS,
    apply_coverage,
    clear_progress,
    confirm_link_boundary,
    list_pending,
    refresh_assignments,
    register_pending,
    remove_coverage,
    save_progress,
    update_cursor,
)
from ..storage.transaction import bump_data_revision, write_transaction
from .aggregation import (
    ensure_definitions,
    recompute_base_window,
    recompute_standard_period,
    standard_periods,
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
    """確定済みの採用値と矛盾する取得結果を確認した高さ（値は維持し、訂正待ち）。"""


def _verify_context(
    connection: sqlite3.Connection, context: RunContext, result: AcquisitionResult
) -> tuple[bytes, HeightRange, Finality]:
    """BEGIN IMMEDIATE後の照合（保存設計6.2手順3）。"""
    if not result.adoptable or result.records is None:
        raise AdoptionConflict("result_not_adoptable")
    if result.run_id != context.run_id or result.network != context.network:
        raise AdoptionConflict("run_mismatch")
    if context.identity_status is not IdentityStatus.VERIFIED or context.boundary is None:
        raise AdoptionConflict("identity_unverified")
    generation_id = context.generation_id
    if generation_id is None or result.generation_id != generation_id:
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
    chunk, finality = result.requested_range, result.requested_finality
    if chunk is None or finality not in (Finality.FINALIZED, Finality.PROVISIONAL):
        raise AdoptionConflict("invalid_chunk")
    return generation_id, chunk, finality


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


def _affected_windows(
    connection: sqlite3.Connection,
    generation_id: bytes,
    view: HeadView,
    changes: Iterable[HeadChange],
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
    for fact in facts_in_heights(connection, generation_id, view, max(1, low - 1), high + 1):
        if fact.timestamp_utc_ms is None:
            if low <= fact.height <= high:
                unassigned.add(fact.height)
            continue
        times.append(fact.timestamp_utc_ms)
    if not times:
        return set(), unassigned
    first, last = base_window_start(min(times)), base_window_start(max(times))
    return set(range(first, last + BASE_WINDOW_MS, BASE_WINDOW_MS)), unassigned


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

    `progress` は (採用前の継続状態, 成功後の状態または完了時None)。成功採用と同時に保存・解除する。
    `window_limit` を超える影響窓は無効化して再計算待ちに登録する（旧headを現行正常値にしない）。
    """
    require_int(now_ms, 0)
    if window_limit is not None:
        require_int(window_limit, 0)
    with write_transaction(connection):
        generation_id, chunk, finality = _verify_context(connection, context, result)
        epoch = _check_epoch(connection, generation_id, result)
        ensure_definitions(connection)
        records = result.records
        assert records is not None and context.boundary is not None
        top: dict[int, list[TransactionRecord]] = defaultdict(list)
        embedded: dict[int, list[EmbeddedTransactionRecord]] = defaultdict(list)
        for tx in records.transactions.top_level:
            top[tx.height].append(tx)
        for child in records.transactions.embedded:
            embedded[child.height].append(child)
        changes: list[HeadChange] = []
        adoptions: dict[int, BlockAdoption] = {}
        for block in records.blocks:
            if not chunk.start <= block.height <= chunk.end:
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
            adoption = adopt_block(connection, candidate, finality, context.run_id, now_ms)
            adoptions[block.height] = adoption
            changes.extend(adoption.changes)
        for coverage in result.coverage:
            apply_coverage(
                connection,
                generation_id,
                finality,
                coverage,
                context.run_id,
                **_coverage_heights(coverage.data_kind, adoptions),
            )
        refresh_assignments(
            connection,
            generation_id,
            chunk,
            lambda start, end: unassigned_heights(connection, generation_id, start, end),
            context.run_id,
            now_ms,
        )
        if finality is Finality.FINALIZED:
            confirm_link_boundary(connection, generation_id, chunk.end, context.run_id)
            for data_kind in DATA_KINDS:
                remove_coverage(connection, generation_id, Finality.PROVISIONAL, data_kind, chunk)
                update_cursor(connection, generation_id, data_kind, context.run_id, chunk.start)
        if progress is not None:
            current, after = progress
            if after is None:
                clear_progress(
                    connection,
                    current.generation_id,
                    current.data_kind,
                    current.finality,
                    current.scope_key,
                )
            else:
                save_progress(connection, after)
        adopted = _recompute(
            connection, context, generation_id, chunk, finality, changes, now_ms, window_limit
        )
        bump_data_revision(connection)
    conflicts = (h for h, a in adoptions.items() if a.outcome is BlockOutcome.CONFLICT)
    return replace(adopted, conflict_heights=tuple(sorted(conflicts)))


def _coverage_heights(
    data_kind: str, adoptions: Mapping[int, BlockAdoption]
) -> dict[str, list[int]]:
    """採用改訂の内容とcoverageを一致させるための高さの区分。

    ブロックの区間は存在とhash連結を示すので、hashが置き換わった高さだけ以前の状態を破棄する（項目の
    矛盾は改訂の根拠と指標の品質で示す）。取引・Statementの区間は採用改訂が持つ内容を示す。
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
        if adoption.outcome is BlockOutcome.ADOPTED:
            result["replaced"].append(height)
        elif adoption.outcome is BlockOutcome.CONFLICT and data_kind in adoption.conflicts:
            result["conflicting"].append(height)
        elif adoption.outcome is not BlockOutcome.UNCHANGED:
            result["kept"].append(height)
    return result


def _recompute(
    connection: sqlite3.Connection,
    context: RunContext,
    generation_id: bytes,
    chunk: HeightRange,
    finality: Finality,
    changes: list[HeadChange],
    now_ms: int,
    window_limit: int | None,
) -> ChunkAdoption:
    boundary = context.boundary
    assert boundary is not None
    mixed = (boundary.finalized_height, boundary.provisional_ceiling)
    evidence = {
        "run_id": context.run_id,
        "height": boundary.height,
        "finalized_height": boundary.finalized_height,
        "provisional_ceiling": boundary.provisional_ceiling,
        "observed_at_ms": boundary.observed_at_ms,
    }
    # 確定headの変化は確定系列と暫定（合成）系列の両方、暫定headの変化は暫定系列だけに影響する。
    targets: list[tuple[Finality, list[HeadChange]]] = [
        (
            Finality.FINALIZED,
            [c for c in changes if c.finality is Finality.FINALIZED],
        ),
        (Finality.PROVISIONAL, list(changes)),
    ]
    windows: dict[tuple[Finality, int], dict[str, AdoptOutcome]] = {}
    periods: dict[tuple[Finality, int], dict[str, AdoptOutcome]] = {}
    pending_windows: list[tuple[Finality, int]] = []
    unassigned_all: set[int] = set()
    budget = window_limit
    for series_finality, series_changes in targets:
        view = HeadView() if series_finality is Finality.FINALIZED else HeadView(*mixed)
        starts, unassigned = _affected_windows(connection, generation_id, view, series_changes)
        unassigned_all |= unassigned
        done: list[int] = []
        for start in sorted(starts):
            if budget is not None and budget <= 0:
                register_pending(
                    connection,
                    generation_id,
                    "base_window",
                    {"start_ms": start, "finality": series_finality.value},
                    context.run_id,
                    "budget_exhausted",
                    now_ms,
                )
                pending_windows.append((series_finality, start))
                continue
            outcome = recompute_base_window(
                connection,
                generation_id,
                series_finality,
                mixed,
                start,
                context.run_id,
                now_ms,
                evidence,
            )
            windows[(series_finality, start)] = dict(outcome.outcomes)
            done.append(start)
            if budget is not None:
                budget -= 1
        for period in standard_periods(
            [*done, *(s for f, s in pending_windows if f is series_finality)]
        ):
            periods[(series_finality, period)] = recompute_standard_period(
                connection, generation_id, series_finality, period, context.run_id, now_ms, evidence
            )
    # epoch未確認等でUTC時刻がなく窓へ帰属できない高さ。待ちの登録・解除は `refresh_assignments` で行う。
    unassigned_ranges = _ranges(unassigned_all)
    return ChunkAdoption(
        chunk=chunk,
        finality=finality,
        changes=tuple(changes),
        windows=windows,
        periods=periods,
        pending_windows=tuple(pending_windows),
        unassigned_heights=unassigned_ranges,
    )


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


def recompute_pending(
    connection: sqlite3.Connection,
    context: RunContext,
    now_ms: int,
    limit: int,
) -> int:
    """再計算待ちの基礎窓・指標期間を現行入力から再計算し、採用と解除を同一トランザクションで行う。"""
    require_int(limit, 1)
    boundary = context.boundary
    generation_id = context.generation_id
    if boundary is None or generation_id is None:
        raise AdoptionConflict("identity_unverified")
    mixed = (boundary.finalized_height, boundary.provisional_ceiling)
    evidence = {"run_id": context.run_id, "recomputed": True}
    processed = 0
    with write_transaction(connection):
        ensure_definitions(connection)
        touched: dict[Finality, list[int]] = defaultdict(list)
        for target in list_pending(connection, generation_id, "base_window")[:limit]:
            finality = Finality(str(target.target["finality"]))
            start = int(str(target.target["start_ms"]))
            recompute_base_window(
                connection, generation_id, finality, mixed, start, context.run_id, now_ms, evidence
            )
            touched[finality].append(start)
            processed += 1
        for finality, starts in touched.items():
            for period in standard_periods(starts):
                recompute_standard_period(
                    connection, generation_id, finality, period, context.run_id, now_ms, evidence
                )
        for target in list_pending(connection, generation_id, "metric_period"):
            finality = Finality(str(target.target["finality"]))
            start = int(str(target.target["start_ms"]))
            recompute_standard_period(
                connection, generation_id, finality, start, context.run_id, now_ms, evidence
            )
        if processed:
            bump_data_revision(connection)
    return processed
