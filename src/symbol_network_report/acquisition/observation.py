"""チェーン状態の観測（P02-08、取得設計6.4、保存設計 chain_observations）。

各実行の `/chain/info` 応答完了時刻を観測基準とし、H/F/Epoch/Point/確定ハッシュ、対応するH/Fの
時刻、各照合結果を別フィールドで保持する。欠測を補間しない。世代照合が確認できない観測には
`generation_id=None` と `identity_status` を付け、登録世代の確定アンカーや統計へ昇格しない。
M05のスナップショットであり確定区分は対象外（not_applicable）。
"""

from dataclasses import dataclass

from ..core.identifiers import NetworkIdentifier, require_uuid
from ..core.quality import (
    Acquisition,
    Disposition,
    Finality,
    IdentityStatus,
    Issue,
    Severity,
    Source,
)
from .boundary import AnchorCheck, FinalizationCheck, VerifiedAnchor
from .errors import SourceError
from .identity import IdentityCheck
from .rest import ChainInfo, Fetched, NodeHealth, RestBlock


@dataclass(frozen=True, slots=True)
class ChainObservation:
    run_id: str
    network: NetworkIdentifier
    generation_id: bytes | None
    identity_status: IdentityStatus
    attempted_at_ms: int
    observed_at_ms: int | None
    finished_at_ms: int
    acquisition: Acquisition
    height: int | None
    finalized_height: int | None
    finalization_epoch: int | None
    finalization_point: int | None
    reported_finalized_hash: bytes | None
    latest_hash: bytes | None
    latest_timestamp_ms: int | None
    finalized_timestamp_ms: int | None
    finalized_verified: bool | None
    verified_anchor_height: int | None
    verified_anchor_hash: bytes | None
    settings_version: int | None
    api_node_up: bool | None
    db_up: bool | None
    finality: Finality
    issues: tuple[Issue, ...]


def build_chain_observation(
    *,
    run_id: str,
    network: NetworkIdentifier,
    attempted_at_ms: int,
    finished_at_ms: int,
    identity: IdentityCheck | None,
    chain_info: Fetched[ChainInfo] | SourceError | None,
    latest_block: Fetched[RestBlock] | SourceError | None = None,
    finalization: FinalizationCheck | None = None,
    anchor: VerifiedAnchor | None = None,
    anchor_check: AnchorCheck | None = None,
    health: Fetched[NodeHealth] | SourceError | None = None,
    settings_version: int | None = None,
    boundary_issue: Issue | None = None,
) -> ChainObservation:
    """取得できた値だけで観測を組み立てる。確認できない値は補完せず、Noneの理由をIssueに残す。

    `boundary_issue` はH/Fを固定できなかった理由（F>H等）で、最新ブロックを取得しなかった根拠になる。
    """
    require_uuid(run_id)
    status = IdentityStatus.UNVERIFIED if identity is None else identity.status
    verified = status is IdentityStatus.VERIFIED and identity is not None
    generation_id = identity.generation_id if verified and identity is not None else None
    issues: list[Issue] = []
    if identity is not None:
        issues.extend(identity.issues)

    def source_issue(error: SourceError, disposition: Disposition) -> Issue:
        return Issue(
            error.code,
            Severity.WARNING,
            disposition,
            source=error.source,
            operation=error.operation,
            network=network,
            generation_id=generation_id,
            field=error.field,
        )

    def local_issue(code: str, operation: str, field: str | None = None) -> Issue:
        return Issue(
            code,
            Severity.WARNING,
            Disposition.CONTINUE,
            source=Source.REST,
            operation=operation,
            network=network,
            generation_id=generation_id,
            field=field,
        )

    info = chain_info.value if isinstance(chain_info, Fetched) else None
    if isinstance(chain_info, SourceError):
        issues.append(source_issue(chain_info, Disposition.DEFER))
    if boundary_issue is not None:
        issues.append(boundary_issue)
    latest_hash = latest_timestamp = None
    if isinstance(latest_block, SourceError):
        issues.append(source_issue(latest_block, Disposition.CONTINUE))
    elif info is not None and isinstance(latest_block, Fetched):
        block = latest_block.value
        if block.height == info.height:
            latest_hash, latest_timestamp = block.block_hash, block.timestamp_ms
        else:
            issues.append(local_issue("invalid_response", "rest_block", "height"))
    finalized_timestamp = None
    finalized_verified = None
    if finalization is not None:
        finalized_verified = finalization.verified
        finalized_timestamp = finalization.finalized_timestamp_ms
        issues.extend(finalization.issues)
    anchor_height = anchor_hash = None
    if anchor_check is not None:
        issues.extend(anchor_check.issues)
        if verified and anchor is not None and anchor_check.verified:
            anchor_height, anchor_hash = anchor.height, anchor.block_hash
    api_up = db_up = None
    if isinstance(health, Fetched):
        api_up, db_up = health.value.api_node, health.value.db
        issues.extend(
            local_issue(item.code, "rest_node_health", item.field)
            for item in health.value.field_issues
        )
    elif isinstance(health, SourceError):
        issues.append(source_issue(health, Disposition.CONTINUE))
    return ChainObservation(
        run_id=run_id,
        network=network,
        generation_id=generation_id,
        identity_status=status,
        attempted_at_ms=attempted_at_ms,
        observed_at_ms=chain_info.finished_at_ms if isinstance(chain_info, Fetched) else None,
        finished_at_ms=finished_at_ms,
        acquisition=Acquisition.ACQUIRED if info is not None else Acquisition.FAILED,
        height=None if info is None else info.height,
        finalized_height=None if info is None else info.finalized_height,
        finalization_epoch=None if info is None else info.finalization_epoch,
        finalization_point=None if info is None else info.finalization_point,
        reported_finalized_hash=None if info is None else info.finalized_hash,
        latest_hash=latest_hash,
        latest_timestamp_ms=latest_timestamp,
        finalized_timestamp_ms=finalized_timestamp,
        finalized_verified=finalized_verified,
        verified_anchor_height=anchor_height,
        verified_anchor_hash=anchor_hash,
        settings_version=settings_version if verified else None,
        api_node_up=api_up,
        db_up=db_up,
        finality=Finality.NOT_APPLICABLE,
        issues=tuple(issues),
    )
