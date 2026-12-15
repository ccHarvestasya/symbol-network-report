"""確定・暫定取得境界（P02-05、取得設計3.2〜3.5/4.5/4.6、保存設計6.1、運用設計2.2）。

REST `/chain/info` の1応答から最新高H・確定高F・Epoch/Point・確定ハッシュを固定し、P=max(0,H-5)
とする。実行中のH/F上昇で境界を拡張しない。固定FをREST/MongoDB/finalizedBlocksで照合し、保存済み
確定アンカーと再照合する。根拠欠損は保留（defer）、保存済み確定ハッシュの不一致は停止
（stop_network）、Fの後退は保留として区別する。

縮小チャンクの継続状態 `ChunkProgress` は、世代・データ種別・scope・確定区分・未処理範囲ごとに
次回幅・理由・最小幅失敗を持つ永続化可能な値であり、保存はPhase 03/07が行う。
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..core.identifiers import ChainIdentity, NetworkIdentifier, require_hash, require_uuid
from ..core.numeric import require_int
from ..core.quality import Completeness, Disposition, Finality, Issue, Severity, Source
from ..core.ranges import HeightRange, normalize_ranges
from . import bson_values as bv
from .blocks import normalize_identity
from .errors import SourceError
from .fields import Fields
from .mongo import MongoReader
from .rest import ChainInfo, Fetched, RestBlock
from .runtime import AcquisitionLimits

TIP_MARGIN = 5
SHRINKABLE_CODES = frozenset(
    {"timeout", "row_limit_exceeded", "byte_limit_exceeded", "element_limit_exceeded"}
)

type Evidence[T] = T | SourceError | None


class BoundaryError(ValueError):
    """境界を固定できない応答。`issue` に理由を持つ。"""

    def __init__(self, issue: Issue) -> None:
        super().__init__(issue.code)
        self.issue = issue


@dataclass(frozen=True, slots=True)
class RunBoundary:
    """実行単位で固定した境界。高さは両端を含む。"""

    network: NetworkIdentifier
    generation_id: bytes | None
    observed_at_ms: int
    height: int
    finalized_height: int
    finalized_hash: bytes
    finalization_epoch: int
    finalization_point: int

    @property
    def provisional_ceiling(self) -> int:
        """P = max(0, H - 5)。暫定統計の上限。"""
        return max(0, self.height - TIP_MARGIN)


def fix_boundary(
    network: NetworkIdentifier, generation_id: bytes | None, chain_info: Fetched[ChainInfo]
) -> RunBoundary:
    """`/chain/info` の1応答から境界を固定する。観測時刻はその取得完了時刻。1 <= F <= H を要求。"""
    info = chain_info.value
    if not 1 <= info.finalized_height <= info.height:
        raise BoundaryError(
            Issue(
                "invalid_range",
                Severity.WARNING,
                Disposition.DEFER,
                source=Source.REST,
                operation="boundary",
                network=network,
                generation_id=generation_id,
                field="latestFinalizedBlock.height",
            )
        )
    return RunBoundary(
        network=network,
        generation_id=generation_id,
        observed_at_ms=chain_info.finished_at_ms,
        height=info.height,
        finalized_height=info.finalized_height,
        finalized_hash=info.finalized_hash,
        finalization_epoch=info.finalization_epoch,
        finalization_point=info.finalization_point,
    )


def _issue(
    code: str,
    boundary: RunBoundary,
    disposition: Disposition,
    *,
    operation: str,
    source: Source | None = None,
    height: int | None = None,
    field: str | None = None,
) -> Issue:
    severity = Severity.ERROR if disposition is Disposition.STOP_NETWORK else Severity.WARNING
    return Issue(
        code,
        severity,
        disposition,
        source=source,
        operation=operation,
        network=boundary.network,
        generation_id=boundary.generation_id,
        height_range=None if height is None else HeightRange(height, height),
        field=field,
    )


def mongo_identity_at(
    rows: Evidence[list[dict[str, Any]]], network: NetworkIdentifier, height: int
) -> Evidence[bytes]:
    """MongoDBの識別projectionから指定高のハッシュを1件に確定する。"""
    if rows is None or isinstance(rows, SourceError):
        return rows
    if not rows:
        return SourceError("block_missing", Source.MONGO, "mongo_block_identity")
    if len(rows) != 1:
        return SourceError("duplicate_record", Source.MONGO, "mongo_block_identity")
    identity, issues = normalize_identity(rows[0], network)
    if identity is None:
        code = next((i.code for i in issues), "invalid_structure")
        return SourceError(code, Source.MONGO, "mongo_block_identity")
    if identity.height != height:
        return SourceError("invalid_response", Source.MONGO, "mongo_block_identity")
    return identity.block_hash


@dataclass(frozen=True, slots=True)
class FinalizedRound:
    height: int
    epoch: int
    point: int
    block_hash: bytes


def finalized_round(rows: Evidence[list[dict[str, Any]]]) -> Evidence[FinalizedRound]:
    if rows is None or isinstance(rows, SourceError):
        return rows
    if not rows:
        return SourceError("finalized_evidence_missing", Source.MONGO, "mongo_finalized_round")
    if len(rows) != 1:
        return SourceError("duplicate_record", Source.MONGO, "mongo_finalized_round")
    fields = Fields(rows[0])
    values = (
        fields.get("block.height", bv.height),
        fields.get("block.finalizationEpoch", bv.u32),
        fields.get("block.finalizationPoint", bv.u32),
        fields.get("block.hash", bv.hash32),
    )
    if fields.issues:
        issue = fields.issues[0]
        return SourceError(issue.code, Source.MONGO, "mongo_finalized_round", field=issue.field)
    return FinalizedRound(*values)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class FinalizationCheck:
    """固定Fの照合（取得設計3.2の手順3）。`verified` は全根拠が揃い一致した場合だけTrue。"""

    verified: bool
    disposition: Disposition
    finalized_timestamp_ms: int | None
    issues: tuple[Issue, ...]


def check_finalized(
    boundary: RunBoundary,
    identity: ChainIdentity,
    rest_block: Evidence[Fetched[RestBlock]],
    mongo_rows: Evidence[list[dict[str, Any]]],
    round_rows: Evidence[list[dict[str, Any]]],
) -> FinalizationCheck:
    """REST /blocks/F・MongoDB blocks(F)・finalizedBlocks(Epoch/Point)を固定F・ハッシュと照合する。"""
    f = boundary.finalized_height
    issues: list[Issue] = []
    mismatch = False
    missing = False
    timestamp = None

    def mismatched(code: str, source: Source, field: str | None = None) -> None:
        nonlocal mismatch
        mismatch = True
        # 未保存の新しいFの矛盾は当該実行を止める（保存済みアンカーの不一致はcheck_anchorで停止）。
        issues.append(
            _issue(
                code,
                boundary,
                Disposition.DEFER,
                operation="finalization",
                source=source,
                height=f,
                field=field,
            )
        )

    def lacking(source: Source, error: SourceError | None) -> None:
        nonlocal missing
        if error is not None and error.code == "network_mismatch":
            mismatched("network_mismatch", source, error.field)
            return
        missing = True
        issues.append(
            _issue(
                "finalized_evidence_missing",
                boundary,
                Disposition.DEFER,
                operation="finalization",
                source=source,
                height=f,
            )
        )

    if isinstance(rest_block, Fetched):
        block = rest_block.value
        if block.height != f or block.network is not boundary.network:
            mismatched("network_mismatch", Source.REST, "block.network")
        elif block.block_hash != boundary.finalized_hash:
            mismatched("finalized_hash_mismatch", Source.REST, "meta.hash")
        else:
            timestamp = block.timestamp_ms
    else:
        lacking(Source.REST, rest_block)
    mongo_hash = mongo_identity_at(mongo_rows, boundary.network, f)
    if isinstance(mongo_hash, bytes):
        if mongo_hash != boundary.finalized_hash:
            mismatched("finalized_hash_mismatch", Source.MONGO, "meta.hash")
    else:
        lacking(Source.MONGO, mongo_hash)
    record = finalized_round(round_rows)
    if isinstance(record, FinalizedRound):
        if (
            record.height != f
            or record.epoch != boundary.finalization_epoch
            or record.point != boundary.finalization_point
        ):
            mismatched("finalized_hash_mismatch", Source.MONGO, "block.height")
        elif record.block_hash != boundary.finalized_hash:
            mismatched("finalized_hash_mismatch", Source.MONGO, "block.hash")
    else:
        lacking(Source.MONGO, record)
    if f == 1 and boundary.finalized_hash != identity.nemesis_hash:
        mismatched("generation_mismatch", Source.REST, "latestFinalizedBlock.hash")
    verified = not mismatch and not missing
    return FinalizationCheck(
        verified=verified,
        disposition=Disposition.CONTINUE if verified else Disposition.DEFER,
        finalized_timestamp_ms=timestamp,
        issues=tuple(issues),
    )


@dataclass(frozen=True, slots=True)
class VerifiedAnchor:
    """保存済みの最新確認済み確定アンカー（高さ・ハッシュ）。"""

    generation_id: bytes
    height: int
    block_hash: bytes

    def __post_init__(self) -> None:
        require_hash(self.generation_id)
        require_int(self.height, 1)
        require_hash(self.block_hash)


@dataclass(frozen=True, slots=True)
class AnchorCheck:
    """保存済みアンカーの再照合（取得設計3.2の手順4）。アンカーがなければ `verified=None`。"""

    verified: bool | None
    disposition: Disposition
    issues: tuple[Issue, ...]


def check_anchor(
    anchor: VerifiedAnchor | None,
    boundary: RunBoundary,
    rest_block: Evidence[Fetched[RestBlock]],
    mongo_rows: Evidence[list[dict[str, Any]]],
) -> AnchorCheck:
    """アンカー高のREST/MongoDBハッシュを照合する。不一致の確認は停止、F後退・根拠欠損は保留。"""
    if anchor is None:
        return AnchorCheck(None, Disposition.CONTINUE, ())
    if anchor.generation_id != boundary.generation_id:
        raise ValueError("anchor belongs to another generation")
    issues: list[Issue] = []
    stop = defer = False
    if boundary.finalized_height < anchor.height:
        defer = True
        issues.append(
            _issue(
                "finalization_regressed",
                boundary,
                Disposition.DEFER,
                operation="anchor",
                source=Source.REST,
                height=anchor.height,
            )
        )
    evidence: list[tuple[Source, Evidence[bytes]]] = []
    if isinstance(rest_block, Fetched):
        block = rest_block.value
        evidence.append((Source.REST, block.block_hash if block.height == anchor.height else None))
    else:
        evidence.append((Source.REST, rest_block))
    evidence.append((Source.MONGO, mongo_identity_at(mongo_rows, boundary.network, anchor.height)))
    for source, value in evidence:
        if isinstance(value, bytes):
            if value != anchor.block_hash:
                stop = True
                issues.append(
                    _issue(
                        "finalized_hash_mismatch",
                        boundary,
                        Disposition.STOP_NETWORK,
                        operation="anchor",
                        source=source,
                        height=anchor.height,
                        field="meta.hash",
                    )
                )
        else:
            defer = True
            issues.append(
                _issue(
                    "anchor_evidence_missing",
                    boundary,
                    Disposition.DEFER,
                    operation="anchor",
                    source=source,
                    height=anchor.height,
                )
            )
    if stop:
        disposition = Disposition.STOP_NETWORK
    elif defer:
        disposition = Disposition.DEFER
    else:
        disposition = Disposition.CONTINUE
    return AnchorCheck(not stop and not defer, disposition, tuple(issues))


# ---- 取得対象範囲 -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProvisionalTarget:
    """暫定対象（新しい側から上限まで）と、上限超過で部分となる範囲。"""

    target: HeightRange | None
    overflow: HeightRange | None


def provisional_target(boundary: RunBoundary, limit: int) -> ProvisionalTarget:
    """暫定部分 F+1..P のうち新しい側から `limit` ブロック。P <= F なら空。"""
    require_int(limit, 1)
    first = boundary.finalized_height + 1
    ceiling = boundary.provisional_ceiling
    if ceiling < first:
        return ProvisionalTarget(None, None)
    start = max(first, ceiling - limit + 1)
    overflow = HeightRange(first, start - 1) if start > first else None
    return ProvisionalTarget(HeightRange(start, ceiling), overflow)


def finalized_target(boundary: RunBoundary, next_height: int, limit: int) -> HeightRange | None:
    """確定系の新規範囲（古い順、`next_height` からFまで最大 `limit`）。"""
    require_int(next_height, 1)
    require_int(limit, 1)
    if next_height > boundary.finalized_height:
        return None
    return HeightRange(next_height, min(boundary.finalized_height, next_height + limit - 1))


def require_within(boundary: RunBoundary, chunk: HeightRange, finality: Finality) -> None:
    """確定系はF以下、暫定系はF+1..Pに限る（確定系・暫定系の高を重複させない）。"""
    if finality is Finality.FINALIZED:
        if chunk.end > boundary.finalized_height:
            raise ValueError("finalized chunk exceeds F")
    elif finality is Finality.PROVISIONAL:
        if chunk.start <= boundary.finalized_height or chunk.end > boundary.provisional_ceiling:
            raise ValueError("provisional chunk outside F+1..P")
    else:
        raise ValueError("finality must be finalized or provisional")


# ---- 縮小チャンクの継続状態 -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChunkProgress:
    """未処理範囲と次回幅（保存設計6.1の縮小チャンク継続状態）。

    `min_width_failed` は最小幅（端数は実幅）でも完了しなかったことを示し、範囲は繰越（deferred）。
    """

    generation_id: bytes
    data_kind: str
    scope_key: bytes
    finality: Finality
    pending: HeightRange
    width: int
    reason: str | None
    updated_run_id: str
    min_width_failed: bool = False

    def __post_init__(self) -> None:
        require_hash(self.generation_id)
        require_uuid(self.updated_run_id)
        require_int(self.width, 1)
        if self.finality not in (Finality.FINALIZED, Finality.PROVISIONAL):
            raise ValueError("finality must be finalized or provisional")

    def same_target(self, other: ChunkProgress) -> bool:
        return (self.generation_id, self.data_kind, self.scope_key, self.finality) == (
            other.generation_id,
            other.data_kind,
            other.scope_key,
            other.finality,
        )


def start_progress(
    generation_id: bytes,
    data_kind: str,
    scope_key: bytes,
    finality: Finality,
    pending: HeightRange,
    run_id: str,
    limits: AcquisitionLimits,
    saved: ChunkProgress | None = None,
) -> ChunkProgress:
    """新しい未処理範囲の進捗を作る。同じ対象の保存状態があれば保存幅以下から再開する。

    別世代・別対象の保存状態は流用しない。設定変更で既存の縮小状態を無断解除しない。
    """
    width = limits.chunk_size
    reason = None
    failed = False
    if saved is not None:
        if (saved.generation_id, saved.data_kind, saved.scope_key, saved.finality) != (
            generation_id,
            data_kind,
            scope_key,
            finality,
        ):
            raise ValueError("saved progress belongs to another target")
        width = min(saved.width, limits.chunk_size)
        reason = saved.reason
        failed = saved.min_width_failed
    return ChunkProgress(
        generation_id, data_kind, scope_key, finality, pending, width, reason, run_id, failed
    )


def next_chunk(progress: ChunkProgress) -> HeightRange:
    pending = progress.pending
    return HeightRange(pending.start, min(pending.end, pending.start + progress.width - 1))


def after_failure(
    progress: ChunkProgress,
    chunk: HeightRange,
    reason: str,
    run_id: str,
    limits: AcquisitionLimits,
) -> ChunkProgress:
    """失敗時の継続状態。時間切れ・件数/容量超過は幅を半減し、最小50（端数は実幅）を下回らない。

    最小幅で失敗した場合は `min_width_failed`。その他の失敗は幅を変えず理由だけ記録する。
    カーソル・coverageは進めない（呼出側）。
    """
    if chunk.start != progress.pending.start or chunk.end > progress.pending.end:
        raise ValueError("chunk is not the next pending chunk")
    if reason not in SHRINKABLE_CODES:
        return replace(progress, reason=reason, updated_run_id=run_id)
    floor = min(limits.min_chunk_size, chunk.count)
    if chunk.count <= floor:
        return replace(
            progress,
            width=chunk.count,
            reason=reason,
            updated_run_id=run_id,
            min_width_failed=True,
        )
    return replace(
        progress,
        width=max(floor, chunk.count // 2),
        reason=reason,
        updated_run_id=run_id,
        min_width_failed=False,
    )


def after_success(
    progress: ChunkProgress, chunk: HeightRange, run_id: str, limits: AcquisitionLimits
) -> ChunkProgress | None:
    """採用コミット成功後の継続状態。処理済み範囲を除き、次チャンク幅を初期上限まで倍増する。"""
    if chunk.start != progress.pending.start or chunk.end > progress.pending.end:
        raise ValueError("chunk is not the next pending chunk")
    if chunk.end == progress.pending.end:
        return None
    return replace(
        progress,
        pending=HeightRange(chunk.end + 1, progress.pending.end),
        width=min(limits.chunk_size, progress.width * 2),
        reason=None,
        updated_run_id=run_id,
        min_width_failed=False,
    )


# ---- 期間→高さの時刻境界 ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BoundaryBlock:
    height: int
    block_hash: bytes
    timestamp_ms: int
    previous_block_hash: bytes | None


def boundary_block(rows: list[dict[str, Any]], network: NetworkIdentifier) -> BoundaryBlock | None:
    """時刻境界findの結果（0〜1件）を正規化する。高さ・ハッシュ・時刻が不正なら `SourceError`。"""
    if not rows:
        return None
    if len(rows) != 1:
        raise SourceError("duplicate_record", Source.MONGO, "mongo_time_boundary")
    identity, issues = normalize_identity(rows[0], network)
    fields = Fields(rows[0])
    timestamp = fields.get("block.timestamp", bv.timestamp)
    previous = fields.get("block.previousBlockHash", bv.hash32)
    if identity is None or timestamp is None:
        code = next((i.code for i in (*issues, *fields.issues)), "invalid_structure")
        raise SourceError(code, Source.MONGO, "mongo_time_boundary")
    return BoundaryBlock(identity.height, identity.block_hash, timestamp, previous)


@dataclass(frozen=True, slots=True)
class PeriodHeights:
    """期間[start,end)（Symbol原時刻）に属する高さ範囲と完全性。

    `heights=None` は空期間（完全性がcompleteなら正常な0件）。`generation_start` は開始が世代開始
    以前で高1を境界にしたこと。
    """

    start_ms: int
    end_ms: int
    heights: HeightRange | None
    completeness: Completeness
    generation_start: bool
    codes: tuple[str, ...]
    previous: BoundaryBlock | None = None


def evaluate_period(
    start_ms: int,
    end_ms: int,
    before_start: BoundaryBlock | None,
    at_or_after_start: BoundaryBlock | None,
    before_end: BoundaryBlock | None,
    at_or_after_end: BoundaryBlock | None,
    ceiling: int,
) -> PeriodHeights:
    """時刻境界の前後の隣接高・ハッシュ・時刻から期間の高さ範囲を決める（取得設計4.5）。

    終端以降の最初のブロックまで `ceiling`（確定系はF、暫定系はP）以下で確認できる場合だけ完全とし、
    隣接・時刻順・ハッシュ連結に矛盾があれば未確認・不一致とする。
    """
    if not 0 <= start_ms < end_ms:
        raise ValueError("invalid period")
    codes: list[str] = []
    generation_start = False
    if at_or_after_start is None or at_or_after_end is None:
        return PeriodHeights(
            start_ms,
            end_ms,
            None,
            Completeness.GAP,
            False,
            ("awaiting_finalization",),
            before_start,
        )
    if at_or_after_end.height > ceiling:
        codes.append("awaiting_finalization")
    if not (
        at_or_after_start.timestamp_ms >= start_ms
        and at_or_after_end.timestamp_ms >= end_ms
        and at_or_after_start.height <= at_or_after_end.height
        and (before_start is None or before_start.timestamp_ms < start_ms)
        and (before_end is None or before_end.timestamp_ms < end_ms)
    ):
        codes.append("timestamp_order_mismatch")
    for before, after in ((before_start, at_or_after_start), (before_end, at_or_after_end)):
        if before is None:
            if after.height == 1:
                if after is at_or_after_start:
                    generation_start = True
            else:
                codes.append("block_missing")
            continue
        if before.height + 1 != after.height:
            codes.append("timestamp_order_mismatch")
        elif after.previous_block_hash is None:
            codes.append("coverage_unverified")
        elif after.previous_block_hash != before.block_hash:
            codes.append("block_link_mismatch")
    first = at_or_after_start.height
    # 固定境界を超える高は集計対象に含めない（部分）。
    last = min(at_or_after_end.height - 1, ceiling)
    heights = HeightRange(first, last) if last >= first else None
    unique = tuple(dict.fromkeys(codes))
    if not unique:
        completeness = Completeness.COMPLETE
    elif {"timestamp_order_mismatch", "block_link_mismatch"} & set(unique):
        completeness = Completeness.MISMATCH
    elif "block_missing" in unique:
        completeness = Completeness.GAP
    elif "awaiting_finalization" in unique:
        completeness = Completeness.PARTIAL
    else:
        completeness = Completeness.UNVERIFIED
    return PeriodHeights(
        start_ms, end_ms, heights, completeness, generation_start, unique, before_start
    )


def read_period(mongo: MongoReader, start_ms: int, end_ms: int, ceiling: int) -> PeriodHeights:
    """期間[start,end)の時刻境界を固定索引で検索し、高さ範囲と完全性を返す。

    `previous` は生成間隔に必要な直前高のブロック（開始境界の直前）。取得失敗は `SourceError`。
    """
    network = mongo.network
    return evaluate_period(
        start_ms,
        end_ms,
        boundary_block(mongo.block_before(start_ms), network),
        boundary_block(mongo.block_at_or_after(start_ms), network),
        boundary_block(mongo.block_before(end_ms), network),
        boundary_block(mongo.block_at_or_after(end_ms), network),
        ceiling,
    )


# ---- 暫定差分（取得設計3.5） -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StoredProvisional:
    """保存済み暫定ブロックの高別根拠。`complete=False` は過去の取得が不完全・品質不良。"""

    block_hash: bytes
    complete: bool


@dataclass(frozen=True, slots=True)
class ProvisionalDiff:
    """保存済み暫定と取得元の高別ハッシュの照合結果。

    - `refetch`: 相違・未取得・過去に不完全だった高（必要明細を再取得する）
    - `changed`: 同一高で異なる有効なハッシュ（旧暫定の取消・置換候補）
    - `source_missing`: 取得元で欠損・重複した高（低いHや一時的な欠損だけでは取消を確定しない）
    - `beyond_ceiling`: 以前の暫定高が今回のPを超える（今回の統計対象外、再確認待ち）
    - `now_finalized`: F以下へ移った暫定高（確定系で独立に取得・照合する。昇格しない）
    """

    refetch: tuple[HeightRange, ...]
    changed: tuple[int, ...]
    source_missing: tuple[int, ...]
    unchanged: tuple[int, ...]
    beyond_ceiling: tuple[int, ...]
    now_finalized: tuple[int, ...]


def compare_provisional(
    boundary: RunBoundary,
    target: HeightRange,
    stored: Mapping[int, StoredProvisional],
    identity_rows: list[dict[str, Any]],
) -> ProvisionalDiff:
    """`target`（今回の暫定対象）の識別projectionと保存済み暫定を高別に照合する。"""
    if target.start <= boundary.finalized_height or target.end > boundary.provisional_ceiling:
        raise ValueError("target outside F+1..P")
    found: dict[int, list[bytes]] = {}
    for row in identity_rows:
        identity, _ = normalize_identity(row, boundary.network)
        if identity is not None and target.start <= identity.height <= target.end:
            found.setdefault(identity.height, []).append(identity.block_hash)
    refetch: list[int] = []
    changed: list[int] = []
    missing: list[int] = []
    unchanged: list[int] = []
    for height in range(target.start, target.end + 1):
        hashes = found.get(height, [])
        if len(hashes) != 1:
            missing.append(height)
            continue
        previous = stored.get(height)
        if previous is None:
            refetch.append(height)
        elif previous.block_hash != hashes[0]:
            changed.append(height)
            refetch.append(height)
        elif not previous.complete:
            refetch.append(height)
        else:
            unchanged.append(height)
    beyond = sorted(h for h in stored if h > boundary.provisional_ceiling)
    finalized = sorted(h for h in stored if h <= boundary.finalized_height)
    return ProvisionalDiff(
        refetch=normalize_ranges(HeightRange(h, h) for h in refetch),
        changed=tuple(changed),
        source_missing=tuple(missing),
        unchanged=tuple(unchanged),
        beyond_ceiling=tuple(beyond),
        now_finalized=tuple(finalized),
    )
