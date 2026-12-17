"""coverage区間・連続カーソル・縮小チャンク継続状態・再計算待ち（P03-02/09、保存設計6.1/6.3）。

coverage_intervalsは世代・データ種別・確定区分・scope_key別の現行の非重複区間（高さは両端含む）。
更新は旧区間を分割して置換し、隣接区間は状態・実行・根拠が同じ場合だけ結合する。既存の完全な区間を
未確認・欠損の新しい結果で劣化させない（矛盾の確認だけは反映する）。取引・Statementの区間は採用した
ブロック改訂の内容に合わせ、採用しなかった候補の状態を反映しない。カーソルは確定系の連続処理済み
範囲で、欠損・未確認の連結を越えて進めない。
"""

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace

from ..acquisition.acquire import Coverage
from ..acquisition.boundary import ChunkProgress
from ..core.canonical import domain_digest
from ..core.numeric import HEIGHT_MAX, HEIGHT_MIN, require_int
from ..core.quality import Acquisition, Completeness, Finality
from ..core.ranges import HeightRange, normalize_ranges
from .codec import dump_json, load_json

CHAIN_SCOPE_KEY = domain_digest("scope_key", ["chain", "all", 1])
"""オンチェーン明細（条件なし）のscope_key。条件付き取得は別の正準キーにする。"""

_ALL_HEIGHTS = HeightRange(HEIGHT_MIN, HEIGHT_MAX)
DATA_KINDS = ("blocks", "transactions", "statements")
_PROTECTED = Completeness.COMPLETE.value
_OVERRIDING = frozenset({Completeness.COMPLETE.value, Completeness.MISMATCH.value})


@dataclass(frozen=True, slots=True)
class Segment:
    start: int
    end: int
    acquisition: str
    completeness: str
    run_id: str
    evidence: str

    def same_state(self, other: Segment) -> bool:
        return (self.acquisition, self.completeness, self.run_id, self.evidence) == (
            other.acquisition,
            other.completeness,
            other.run_id,
            other.evidence,
        )


def _clip(segment: Segment, start: int, end: int) -> Segment | None:
    low, high = max(segment.start, start), min(segment.end, end)
    if low > high:
        return None
    return Segment(
        low, high, segment.acquisition, segment.completeness, segment.run_id, segment.evidence
    )


def _cut(segments: Iterable[Segment], start: int, end: int) -> tuple[list[Segment], list[Segment]]:
    outside: list[Segment] = []
    inside: list[Segment] = []
    for segment in segments:
        for part in (
            _clip(segment, segment.start, start - 1),
            _clip(segment, end + 1, segment.end),
        ):
            if part is not None:
                outside.append(part)
        middle = _clip(segment, start, end)
        if middle is not None:
            inside.append(middle)
    return outside, inside


def _without(segments: Iterable[Segment], heights: Iterable[int]) -> list[Segment]:
    result = list(segments)
    for height in heights:
        result, _ = _cut(result, height, height)
    return result


def _complement(start: int, end: int, taken: Iterable[Segment]) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    cursor = start
    for segment in sorted(taken, key=lambda s: s.start):
        if segment.start > cursor:
            result.append((cursor, segment.start - 1))
        cursor = max(cursor, segment.end + 1)
    if cursor <= end:
        result.append((cursor, end))
    return result


def overlay(existing: Iterable[Segment], new: Iterable[Segment]) -> list[Segment]:
    """新しい区間を重ねる。完全・不一致は置換し、それ以外は既存の完全な部分を残す。"""
    result = list(existing)
    for segment in new:
        outside, inside = _cut(result, segment.start, segment.end)
        if segment.completeness in _OVERRIDING:
            result = [*outside, segment]
            continue
        protected = [part for part in inside if part.completeness == _PROTECTED]
        filled = [
            Segment(
                low,
                high,
                segment.acquisition,
                segment.completeness,
                segment.run_id,
                segment.evidence,
            )
            for low, high in _complement(segment.start, segment.end, protected)
        ]
        result = [*outside, *protected, *filled]
    return merge_adjacent(result)


def merge_adjacent(segments: Iterable[Segment]) -> list[Segment]:
    ordered = sorted(segments, key=lambda s: s.start)
    merged: list[Segment] = []
    for segment in ordered:
        if merged and merged[-1].end + 1 == segment.start and merged[-1].same_state(segment):
            last = merged.pop()
            segment = Segment(
                last.start,
                segment.end,
                segment.acquisition,
                segment.completeness,
                segment.run_id,
                segment.evidence,
            )
        merged.append(segment)
    for earlier, later in zip(merged, merged[1:], strict=False):
        if later.start <= earlier.end:
            raise ValueError("overlapping coverage segments")
    return merged


def coverage_segments(coverage: Coverage, run_id: str) -> list[Segment]:
    """取得結果のcoverageを高さ区間の状態へ変換する（要求範囲内だけ）。"""
    acquisition = Acquisition.ACQUIRED.value
    states: list[Segment] = []
    for rng in coverage.requested_height_ranges:
        states = overlay_all(
            states,
            [Segment(rng.start, rng.end, acquisition, Completeness.UNVERIFIED.value, run_id, "{}")],
        )
    layers = (
        (coverage.missing_height_ranges, Completeness.GAP.value),
        (coverage.validated_height_ranges, Completeness.COMPLETE.value),
        (coverage.mismatched_height_ranges, Completeness.MISMATCH.value),
    )
    for ranges, state in layers:
        states = overlay_all(
            states, [Segment(r.start, r.end, acquisition, state, run_id, "{}") for r in ranges]
        )
    return states


def overlay_all(existing: Iterable[Segment], new: Iterable[Segment]) -> list[Segment]:
    """無条件に置換する重ね合わせ（取得結果内の層の合成用）。"""
    result = list(existing)
    for segment in new:
        outside, _ = _cut(result, segment.start, segment.end)
        result = [*outside, segment]
    return merge_adjacent(result)


def _load(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    finality: Finality,
    scope_key: bytes,
    start: int,
    end: int,
) -> list[tuple[int, Segment]]:
    rows = connection.execute(
        "SELECT coverage_id, start_height, end_height, acquisition, completeness, run_id, "
        "evidence_json FROM coverage_intervals WHERE generation_id = ? AND data_kind = ? "
        "AND finality = ? AND scope_key = ? AND end_height >= ? AND start_height <= ?",
        (generation_id, data_kind, finality.value, scope_key, start, end),
    ).fetchall()
    return [(row[0], Segment(row[1], row[2], row[3], row[4], row[5], row[6])) for row in rows]


def _replace(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    finality: Finality,
    scope_key: bytes,
    old: Iterable[tuple[int, Segment]],
    segments: Iterable[Segment],
) -> None:
    for coverage_id, _ in old:
        connection.execute("DELETE FROM coverage_intervals WHERE coverage_id = ?", (coverage_id,))
    for segment in segments:
        connection.execute(
            "INSERT INTO coverage_intervals (generation_id, data_kind, finality, scope_key, "
            "start_height, end_height, acquisition, completeness, evidence_json, run_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                generation_id,
                data_kind,
                finality.value,
                scope_key,
                segment.start,
                segment.end,
                segment.acquisition,
                segment.completeness,
                segment.evidence,
                segment.run_id,
            ),
        )


def apply_coverage(
    connection: sqlite3.Connection,
    generation_id: bytes,
    finality: Finality,
    coverage: Coverage,
    run_id: str,
    scope_key: bytes = CHAIN_SCOPE_KEY,
    *,
    replaced: Iterable[int] = (),
    kept: Iterable[int] = (),
    conflicting: Iterable[int] = (),
) -> None:
    """採用したチャンクのcoverageを現行区間へ反映する（同一トランザクション内）。

    `replaced` は採用改訂を置換した高さで、以前の完全な区間も新しい状態にする。`kept` は候補を採用
    しなかった高さで、現行区間を変えない。`conflicting` は採用値との矛盾を確認した高さで、不一致にする。
    """
    if coverage.data_kind not in DATA_KINDS:
        raise ValueError("unknown data kind")
    if not coverage.requested_height_ranges:
        return
    new = coverage_segments(coverage, run_id)
    low = min(r.start for r in coverage.requested_height_ranges)
    high = max(r.end for r in coverage.requested_height_ranges)
    old = _load(
        connection, generation_id, coverage.data_kind, finality, scope_key, low - 1, high + 1
    )
    replaced_heights, kept_heights = set(replaced), set(kept)
    conflict_heights = set(conflicting)
    ordinary = _without(new, replaced_heights | kept_heights | conflict_heights)
    merged = overlay([segment for _, segment in old], ordinary)
    for height in sorted(replaced_heights):
        merged = overlay_all(merged, _cut(new, height, height)[1])
    merged = overlay_all(
        merged,
        [
            Segment(
                height,
                height,
                Acquisition.ACQUIRED.value,
                Completeness.MISMATCH.value,
                run_id,
                dump_json({"conflict": "adopted_value_conflict"}),
            )
            for height in sorted(conflict_heights)
        ],
    )
    _replace(connection, generation_id, coverage.data_kind, finality, scope_key, old, merged)


def remove_coverage(
    connection: sqlite3.Connection,
    generation_id: bytes,
    finality: Finality,
    data_kind: str,
    rng: HeightRange,
    scope_key: bytes = CHAIN_SCOPE_KEY,
) -> None:
    """区間を現行coverageから外す（確定採用後の暫定区間など）。"""
    old = _load(connection, generation_id, data_kind, finality, scope_key, rng.start, rng.end)
    outside, _ = _cut([segment for _, segment in old], rng.start, rng.end)
    _replace(
        connection, generation_id, data_kind, finality, scope_key, old, merge_adjacent(outside)
    )


def current_coverage(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    finality: Finality,
    scope_key: bytes = CHAIN_SCOPE_KEY,
) -> list[Segment]:
    rows = connection.execute(
        "SELECT start_height, end_height, acquisition, completeness, run_id, evidence_json "
        "FROM coverage_intervals WHERE generation_id = ? AND data_kind = ? AND finality = ? "
        "AND scope_key = ? ORDER BY start_height",
        (generation_id, data_kind, finality.value, scope_key),
    ).fetchall()
    return [Segment(*row) for row in rows]


# ---- 連続カーソル -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Cursor:
    generation_id: bytes
    data_kind: str
    scope_key: bytes
    origin_height: int
    contiguous_height: int | None
    anchor_hash: bytes | None


def load_cursor(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    scope_key: bytes = CHAIN_SCOPE_KEY,
) -> Cursor | None:
    row = connection.execute(
        "SELECT origin_height, contiguous_height, anchor_hash FROM collection_cursors "
        "WHERE generation_id = ? AND data_kind = ? AND scope_key = ?",
        (generation_id, data_kind, scope_key),
    ).fetchone()
    if row is None:
        return None
    return Cursor(generation_id, data_kind, scope_key, row[0], row[1], row[2])


def _linked(connection: sqlite3.Connection, generation_id: bytes, lower: int) -> bool:
    """確定head lower と lower+1 がハッシュで連結しているか。"""
    rows = connection.execute(
        "SELECT h.height, b.block_hash, r.previous_block_hash FROM block_heads h "
        "JOIN blocks b ON b.block_id = h.block_id "
        "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
        "WHERE h.generation_id = ? AND h.finality = 'finalized' AND h.height IN (?, ?)",
        (generation_id, lower, lower + 1),
    ).fetchall()
    found = {row[0]: row for row in rows}
    if lower not in found or lower + 1 not in found:
        return False
    return found[lower + 1][2] == found[lower][1]


def _runs(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    segments: Iterable[Segment],
    origin: int,
) -> list[tuple[int, int]]:
    """完全な確定区間を、確定headの連結が確認できる境界でだけつないだ連続範囲。

    開始高のブロックは、前の高（収集対象外）との接続だけが未確認でも範囲の先頭として扱う。coverageは
    未確認のまま残し、次の高との接続は通常どおり確認する。
    """
    runs: list[tuple[int, int]] = []
    usable: list[Segment] = []
    for segment in segments:
        if segment.completeness == _PROTECTED:
            usable.append(segment)
        elif data_kind == "blocks" and segment.completeness == Completeness.UNVERIFIED.value:
            head = _clip(segment, origin, origin)
            if head is not None:
                usable.append(head)
    for segment in usable:
        if (
            runs
            and runs[-1][1] + 1 == segment.start
            and _linked(connection, generation_id, runs[-1][1])
        ):
            runs[-1] = (runs[-1][0], segment.end)
        else:
            runs.append((segment.start, segment.end))
    return runs


def update_cursor(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    run_id: str,
    origin_hint: int,
    scope_key: bytes = CHAIN_SCOPE_KEY,
) -> Cursor | None:
    """確定coverageからカーソルを更新する。originを含む連続範囲の終端まで進め、欠損を越えない。

    カーソルがなければ `origin_hint`（初期収集の開始高）で作る。開始高がまだ欠損・未確認なら連続範囲なし
    （None）で作り、後続の範囲へ開始高をずらさない。後方補完でoriginの直前まで連続が確認できた場合だけ
    originを下げる。
    """
    require_int(origin_hint, 1)
    cursor = load_cursor(connection, generation_id, data_kind, scope_key)
    origin = origin_hint if cursor is None else cursor.origin_height
    segments = current_coverage(connection, generation_id, data_kind, Finality.FINALIZED, scope_key)
    runs = _runs(connection, generation_id, data_kind, segments, origin)
    run = next((r for r in runs if r[0] <= origin <= r[1]), None)
    if run is None:
        if cursor is not None:
            return cursor
        connection.execute(
            "INSERT INTO collection_cursors (generation_id, data_kind, scope_key, origin_height, "
            "contiguous_height, anchor_hash, updated_run_id) VALUES (?, ?, ?, ?, NULL, NULL, ?)",
            (generation_id, data_kind, scope_key, origin, run_id),
        )
        return Cursor(generation_id, data_kind, scope_key, origin, None, None)
    hash_row = connection.execute(
        "SELECT b.block_hash FROM block_heads h JOIN blocks b ON b.block_id = h.block_id "
        "WHERE h.generation_id = ? AND h.finality = 'finalized' AND h.height = ?",
        (generation_id, run[1]),
    ).fetchone()
    if hash_row is None:
        return cursor
    new = Cursor(generation_id, data_kind, scope_key, run[0], run[1], hash_row[0])
    if cursor is not None and cursor.contiguous_height is not None:
        if new.contiguous_height is not None and new.contiguous_height < cursor.contiguous_height:
            return cursor  # 進めるだけ。後退は管理操作で扱う。
    connection.execute(
        "INSERT INTO collection_cursors (generation_id, data_kind, scope_key, origin_height, "
        "contiguous_height, anchor_hash, updated_run_id) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (generation_id, data_kind, scope_key) DO UPDATE SET "
        "origin_height = excluded.origin_height, contiguous_height = excluded.contiguous_height, "
        "anchor_hash = excluded.anchor_hash, updated_run_id = excluded.updated_run_id",
        (generation_id, data_kind, scope_key, run[0], run[1], hash_row[0], run_id),
    )
    return new


# ---- 縮小チャンク継続状態 ---------------------------------------------------------------------


def _insert_progress(connection: sqlite3.Connection, progress: ChunkProgress) -> None:
    connection.execute(
        "INSERT INTO chunk_progress (generation_id, data_kind, scope_key, finality, pending_start, "
        "pending_end, width, reason, min_width_failed, updated_run_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            progress.generation_id,
            progress.data_kind,
            progress.scope_key,
            progress.finality.value,
            progress.pending.start,
            progress.pending.end,
            progress.width,
            progress.reason,
            int(progress.min_width_failed),
            progress.updated_run_id,
        ),
    )


def _outside(
    progress: ChunkProgress, processed: HeightRange, allowed: HeightRange
) -> Iterator[ChunkProgress]:
    """未処理範囲のうち、`processed` の外で `allowed` に含まれる部分。"""
    pending = progress.pending
    for start, end in (
        (pending.start, min(pending.end, processed.start - 1)),
        (max(pending.start, processed.end + 1), pending.end),
    ):
        start, end = max(start, allowed.start), min(end, allowed.end)
        if start <= end:
            yield replace(progress, pending=HeightRange(start, end))


def replace_progress(
    connection: sqlite3.Connection,
    current: ChunkProgress,
    remaining: Iterable[ChunkProgress],
    allowed: HeightRange = _ALL_HEIGHTS,
) -> None:
    """`current` の未処理範囲の継続状態を `remaining` に置き換える。

    同じ対象の他の未処理範囲は残す。ただし `allowed`（今回の固定境界で取得できる高さ）の外は除く。
    """
    target = (current.generation_id, current.data_kind, current.finality, current.scope_key)
    stored = load_progress(connection, *target)
    connection.execute(
        "DELETE FROM chunk_progress WHERE generation_id = ? AND data_kind = ? AND finality = ? "
        "AND scope_key = ?",
        (target[0], target[1], target[2].value, target[3]),
    )
    for item in stored:
        for kept in _outside(item, current.pending, allowed):
            _insert_progress(connection, kept)
    for item in remaining:
        _insert_progress(connection, item)


def save_progress(connection: sqlite3.Connection, progress: ChunkProgress) -> None:
    """縮小を決めた時点の継続状態を保存する（短いトランザクション）。"""
    replace_progress(connection, progress, (progress,))


def load_progress(
    connection: sqlite3.Connection,
    generation_id: bytes,
    data_kind: str,
    finality: Finality,
    scope_key: bytes = CHAIN_SCOPE_KEY,
) -> tuple[ChunkProgress, ...]:
    """同じ対象の未処理範囲ごとの継続状態（高さの昇順）。"""
    return tuple(
        ChunkProgress(
            generation_id=generation_id,
            data_kind=data_kind,
            scope_key=scope_key,
            finality=finality,
            pending=HeightRange(row[0], row[1]),
            width=row[2],
            reason=row[3],
            updated_run_id=row[5],
            min_width_failed=bool(row[4]),
        )
        for row in connection.execute(
            "SELECT pending_start, pending_end, width, reason, min_width_failed, updated_run_id "
            "FROM chunk_progress WHERE generation_id = ? AND data_kind = ? AND scope_key = ? "
            "AND finality = ? ORDER BY pending_start",
            (generation_id, data_kind, scope_key, finality.value),
        )
    )


# ---- 再計算待ち -------------------------------------------------------------------------------

PENDING_KINDS = frozenset({"base_window", "metric_period", "window_assignment"})


@dataclass(frozen=True, slots=True)
class PendingTarget:
    generation_id: bytes
    target_kind: str
    target_key: bytes
    target: Mapping[str, object]
    reason: str


def pending_key(target_kind: str, target: Mapping[str, object]) -> bytes:
    return domain_digest("pending_target", {"kind": target_kind, "target": dict(target)})


def register_pending(
    connection: sqlite3.Connection,
    generation_id: bytes,
    target_kind: str,
    target: Mapping[str, object],
    run_id: str,
    reason: str,
    now_ms: int,
) -> bool:
    """再計算待ちを登録する。同じ対象は統合する（戻り値は新規登録か）。"""
    if target_kind not in PENDING_KINDS:
        raise ValueError("unknown pending kind")
    key = pending_key(target_kind, target)
    cursor = connection.execute(
        "INSERT INTO pending_recomputations (generation_id, target_kind, target_key, target_json, "
        "cause_run_id, reason, created_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (generation_id, target_kind, target_key) DO NOTHING",
        (generation_id, target_kind, key, dump_json(dict(target)), run_id, reason, now_ms),
    )
    return cursor.rowcount == 1


def refresh_assignments(
    connection: sqlite3.Connection,
    generation_id: bytes,
    chunk: HeightRange,
    unassigned: Callable[[int, int], set[int]],
    run_id: str,
    now_ms: int,
) -> None:
    """時刻未帰属の待ちを現行headに合わせる（採用と同じトランザクション内）。

    チャンクと重なる待ちは、まだUTC時刻が不明な高さだけを残し、最初の原因と登録時刻を引き継ぐ。
    `unassigned(start, end)` は範囲内で時刻が不明な高さを返す。
    """
    covered: set[int] = set()
    for pending_id, text, cause, reason, created in connection.execute(
        "SELECT pending_id, target_json, cause_run_id, reason, created_at_ms "
        "FROM pending_recomputations WHERE generation_id = ? "
        "AND target_kind = 'window_assignment' ORDER BY created_at_ms, pending_id",
        (generation_id,),
    ).fetchall():
        target = load_json(text)
        assert isinstance(target, dict)
        start, end = int(target["start_height"]), int(target["end_height"])
        if end < chunk.start or start > chunk.end:
            continue
        remaining = unassigned(start, end) - covered
        covered |= remaining
        if len(remaining) == end - start + 1:
            continue
        connection.execute("DELETE FROM pending_recomputations WHERE pending_id = ?", (pending_id,))
        _register_assignments(connection, generation_id, remaining, cause, reason, created)
    new = unassigned(chunk.start, chunk.end) - covered
    _register_assignments(connection, generation_id, new, run_id, "time_unassigned", now_ms)


def _register_assignments(
    connection: sqlite3.Connection,
    generation_id: bytes,
    heights: Iterable[int],
    run_id: str,
    reason: str,
    created_at_ms: int,
) -> None:
    for rng in normalize_ranges(HeightRange(height, height) for height in heights):
        register_pending(
            connection,
            generation_id,
            "window_assignment",
            {"start_height": rng.start, "end_height": rng.end},
            run_id,
            reason,
            created_at_ms,
        )


def list_pending(
    connection: sqlite3.Connection, generation_id: bytes, target_kind: str | None = None
) -> list[PendingTarget]:
    query = (
        "SELECT target_kind, target_key, target_json, reason FROM pending_recomputations "
        "WHERE generation_id = ?"
    )
    params: tuple[object, ...] = (generation_id,)
    if target_kind is not None:
        query += " AND target_kind = ?"
        params += (target_kind,)
    rows = connection.execute(query + " ORDER BY created_at_ms, pending_id", params).fetchall()
    result: list[PendingTarget] = []
    for kind, key, text, reason in rows:
        target = load_json(text)
        assert isinstance(target, dict)
        result.append(PendingTarget(generation_id, kind, key, target, reason))
    return result


def is_pending(
    connection: sqlite3.Connection,
    generation_id: bytes,
    target_kind: str,
    target: Mapping[str, object],
) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM pending_recomputations WHERE generation_id = ? AND target_kind = ? "
            "AND target_key = ?",
            (generation_id, target_kind, pending_key(target_kind, target)),
        ).fetchone()
        is not None
    )


def resolve_pending(
    connection: sqlite3.Connection,
    generation_id: bytes,
    target_kind: str,
    target: Mapping[str, object],
) -> bool:
    """再計算結果の採用と同じトランザクションで待ちを解除する。"""
    cursor = connection.execute(
        "DELETE FROM pending_recomputations WHERE generation_id = ? AND target_kind = ? "
        "AND target_key = ?",
        (generation_id, target_kind, pending_key(target_kind, target)),
    )
    return cursor.rowcount == 1


def confirm_link_boundary(
    connection: sqlite3.Connection,
    generation_id: bytes,
    lower: int,
    run_id: str,
    scope_key: bytes = CHAIN_SCOPE_KEY,
) -> bool:
    """高 lower+1 の未確認接続を、保存済み確定headの連結で確認できれば完全にする。

    欠損を越えて保存した区間の先頭は前の高が未取得のため接続未確認になる（取得設計4.4）。後で欠損を
    補完して lower の確定headが採用されたとき、lower+1 の前ブロックhashと照合して境界を確定する。
    """
    upper = lower + 1
    segments = _load(
        connection, generation_id, "blocks", Finality.FINALIZED, scope_key, upper, upper
    )
    target = [segment for _, segment in segments if segment.start <= upper <= segment.end]
    if not target or target[0].completeness != Completeness.UNVERIFIED.value:
        return False
    if not _linked(connection, generation_id, lower):
        return False
    evidence = dump_json({"link_confirmed_by": "stored_finalized_heads", "lower": lower})
    merged = overlay_all(
        [segment for _, segment in segments],
        [
            Segment(
                upper,
                upper,
                target[0].acquisition,
                Completeness.COMPLETE.value,
                run_id,
                evidence,
            )
        ],
    )
    _replace(connection, generation_id, "blocks", Finality.FINALIZED, scope_key, segments, merged)
    return True
