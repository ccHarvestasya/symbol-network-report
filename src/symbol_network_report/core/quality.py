"""品質状態5軸・理由コード・Issue・終了コード（取得設計7.2/7.3、参照設計5.1/5.3）。

状態名と理由コードは固定語彙であり、未知の値を正常として扱わない。コードの追加は互換性を保って
本モジュールへ行い、既存コードの意味を変える場合は契約版を更新する。
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from .identifiers import NetworkIdentifier, require_hash
from .numeric import require_int
from .ranges import HeightRange


class Acquisition(StrEnum):
    ACQUIRED = "acquired"
    NOT_ACQUIRED = "not_acquired"
    FAILED = "failed"
    OUT_OF_RETENTION = "out_of_retention"


class Completeness(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    GAP = "gap"
    MISMATCH = "mismatch"
    NOT_COMPUTABLE = "not_computable"
    UNVERIFIED = "unverified"


class Finality(StrEnum):
    """確定区分。まだ結果がない内部状態は `None` で表し、この語彙に含めない（取得設計7.2）。"""

    FINALIZED = "finalized"
    PROVISIONAL = "provisional"
    REVOKED = "revoked"
    NOT_APPLICABLE = "not_applicable"


class Freshness(StrEnum):
    NORMAL = "normal"
    DELAYED = "delayed"
    UNKNOWN = "unknown"


class Outcome(StrEnum):
    """参照層・管理CLIの問い合わせ結果。取得関数が決めない。"""

    SUCCESS = "success"
    PARTIAL_RESULT = "partial_result"
    NO_MATCHES = "no_matches"
    UNKNOWN_METRIC = "unknown_metric"
    UNSUPPORTED_CONDITION = "unsupported_condition"
    OUT_OF_RETENTION = "out_of_retention"
    NOT_ACQUIRED = "not_acquired"
    INVALID_INPUT = "invalid_input"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    FAILED = "failed"


class Source(StrEnum):
    MONGO = "mongo"
    REST = "rest"
    NODEWATCH = "nodewatch"


class Severity(StrEnum):
    DIAGNOSTIC = "diagnostic"
    WARNING = "warning"
    ERROR = "error"


class Disposition(StrEnum):
    CONTINUE = "continue"
    DEFER = "defer"
    DISCARD = "discard"
    STOP_NETWORK = "stop_network"


# 取得設計7.3の初期コード。
ACQUISITION_REASON_CODES: frozenset[str] = frozenset(
    {
        # 接続・取得失敗
        "connection_failed",
        "authentication_failed",
        "timeout",
        "http_error",
        "rate_limited",
        "invalid_response",
        "source_missing",
        "unsupported_operation",
        # 取得制約
        "index_unavailable",
        "index_incompatible",
        "row_limit_exceeded",
        "byte_limit_exceeded",
        "element_limit_exceeded",
        "budget_exhausted",
        "deferred",
        # 型・構造
        "field_missing",
        "field_null",
        "invalid_type",
        "invalid_range",
        "invalid_binary",
        "invalid_address",
        "invalid_structure",
        "duplicate_record",
        "duplicate_index",
        "unsupported_version",
        "unknown_type",
        "unknown_role_bits",
        # チェーン整合性
        "identity_evidence_missing",
        "network_mismatch",
        "generation_mismatch",
        "seed_mismatch",
        "finalized_evidence_missing",
        "finalized_hash_mismatch",
        "finalization_regressed",
        "anchor_evidence_missing",
        "block_missing",
        "block_link_mismatch",
        "block_hash_changed",
        "timestamp_order_mismatch",
        # 依存データ
        "transaction_count_mismatch",
        "aggregate_parent_mismatch",
        "fee_mismatch",
        "statement_count_missing",
        "statement_count_mismatch",
        "receipt_mismatch",
        "resolution_missing",
        "resolution_ambiguous",
        "settings_unverified",
        "settings_mismatch",
        # 観測品質
        "coverage_unverified",
        "source_observation_time_unknown",
        "source_freshness_unknown",
        "chain_identity_unverified",
        "scope_missing",
        "invalid_node_height",
        # 鮮度
        "collection_delay",
        "source_delay",
        "awaiting_finalization",
    }
)

# 参照設計5.3で追加したコード。取得理由と名前を衝突させない。
REFERENCE_REASON_CODES: frozenset[str] = frozenset(
    {
        "request_limit_exceeded",
        "query_budget_exceeded",
        "response_limit_exceeded",
        "reader_busy",
        "maintenance_active",
        "database_unavailable",
        "cursor_stale",
        "cursor_reset_required",
        "reference_unavailable",
        "input_revision_unavailable",
        "contract_version_unsupported",
    }
)

# 統計・保存で追加したコード（統計設計3.7/2.3、保存設計6.3）。取得・参照のコードと名前を衝突させない。
STATISTICS_REASON_CODES: frozenset[str] = frozenset(
    {
        "capacity_limit_mismatch",
        "capacity_unverified",
        "time_unassigned",
        "recomputation_pending",
        "interval_invalid",
        "empty_judgement_unknown",
        "fee_unverified",
        "adopted_value_conflict",
    }
)

REASON_CODES: frozenset[str] = (
    ACQUISITION_REASON_CODES | REFERENCE_REASON_CODES | STATISTICS_REASON_CODES
)

# Issueのラベル欄の固定語彙（取得設計7.3）。Issueは生値・接続情報・応答由来の文字列を持たないため、
# 語彙に登録済みの値だけを受け付ける。操作名・固定フィールドパスは、その取得・検証を実装する担当Phaseが
# 本モジュールへ追加する（理由コードと同じ規則）。未登録の値を形式だけで許可しない。
ISSUE_SCOPES: frozenset[str] = frozenset({"api", "peer", "combined"})
"""Nodewatchの観測範囲（取得設計6.5、参照設計の `scope`）。"""
ISSUE_OPERATIONS: frozenset[str] = frozenset(
    {
        # 固定取得操作（取得設計4.5/5.2/6.2/6.5）
        "mongo_index_metadata",
        "mongo_block_identity",
        "mongo_blocks",
        "mongo_transactions",
        "mongo_finalized_round",
        "mongo_time_boundary",
        "mongo_transaction_statements",
        "mongo_address_resolution_statements",
        "mongo_mosaic_resolution_statements",
        "rest_chain_info",
        "rest_node_info",
        "rest_network_properties",
        "rest_block",
        "rest_mosaic",
        "rest_node_health",
        "rest_node_server",
        "nodewatch_api_nodes",
        "nodewatch_peer_nodes",
        # データ種別・照合段階（取得設計7.3/7.5）
        "identity",
        "boundary",
        "finalization",
        "anchor",
        "settings",
        "blocks",
        "transactions",
        "statements",
        "transfers",
        "receipts",
        "resolutions",
        "operations",
        "period_boundary",
        "chain_observation",
        "node_observation",
    }
)
"""取得・検証の固定操作名（`operation`/`data_kind`）。"""
ISSUE_FIELD_PATHS: frozenset[str] = frozenset(
    {
        # MongoDB blocks / finalizedBlocks（取得設計4.2/4.4/5.2）
        "block.height",
        "block.timestamp",
        "block.previousBlockHash",
        "block.network",
        "block.type",
        "block.version",
        "block.size",
        "block.difficulty",
        "block.signerPublicKey",
        "block.beneficiaryAddress",
        "block.feeMultiplier",
        "block.finalizationEpoch",
        "block.finalizationPoint",
        "block.hash",
        "meta.hash",
        "meta.totalFee",
        "meta.transactionsCount",
        "meta.totalTransactionsCount",
        "meta.statementsCount",
        # MongoDB transactions（取得設計4.3/5.3/5.6）
        "meta.height",
        "meta.index",
        "meta.addresses",
        "meta.aggregateId",
        "meta.aggregateHash",
        "transaction.type",
        "transaction.version",
        "transaction.network",
        "transaction.signerPublicKey",
        "transaction.size",
        "transaction.maxFee",
        "transaction.recipientAddress",
        "transaction.mosaics",
        "transaction.mosaics[].id",
        "transaction.mosaics[].amount",
        "transaction.message",
        "transaction.id",
        "transaction.nonce",
        "transaction.flags",
        "transaction.divisibility",
        "transaction.duration",
        "transaction.mosaicId",
        "transaction.action",
        "transaction.delta",
        "transaction.registrationType",
        "transaction.name",
        "transaction.parentId",
        "transaction.namespaceId",
        "transaction.aliasAction",
        "transaction.address",
        # MongoDB statements（取得設計5.2/5.5）
        "statement.height",
        "statement.source",
        "statement.source.primaryId",
        "statement.source.secondaryId",
        "statement.receipts",
        "statement.receipts[].version",
        "statement.receipts[].type",
        "statement.receipts[].mosaicId",
        "statement.receipts[].amount",
        "statement.receipts[].targetAddress",
        "statement.unresolved",
        "statement.resolutionEntries",
        "statement.resolutionEntries[].source",
        "statement.resolutionEntries[].resolved",
        # Symbol REST（取得設計6.2/6.3）
        "height",
        "latestFinalizedBlock.height",
        "latestFinalizedBlock.hash",
        "latestFinalizedBlock.finalizationEpoch",
        "latestFinalizedBlock.finalizationPoint",
        "networkIdentifier",
        "networkGenerationHashSeed",
        "version",
        "network.identifier",
        "network.generationHashSeed",
        "network.epochAdjustment",
        "chain.currencyMosaicId",
        "chain.enableVerifiableReceipts",
        "chain.blockGenerationTargetTime",
        "chain.maxTransactionsPerBlock",
        "mosaic.id",
        "mosaic.divisibility",
        "mosaic.startHeight",
        "mosaic.duration",
        "status.apiNode",
        "status.db",
        "serverInfo.restVersion",
        # Nodewatch（取得設計6.6）
        "mainPublicKey",
        "nodePublicKey",
        "endpoint",
        "roles",
        "finalizedHeight",
        "restVersion",
        "isHealthy",
        "isSslEnabled",
    }
)
"""検証対象の固定フィールドパス（`field`）。"""


class IdentityStatus(StrEnum):
    """取得結果・観測と登録世代との対応（取得設計3.2/3.6/6.8、保存設計の `identity_status`）。

    `verified` は登録世代と識別・照合が一致、`unverified` は根拠不足で対応を確認できない、
    `mismatch` は登録世代と矛盾、`unregistered` は当該networkに登録世代がない。
    """

    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    MISMATCH = "mismatch"
    UNREGISTERED = "unregistered"


# 語彙へ追加する値自体の形式。資格情報やURL等を語彙に紛れ込ませないための防御。
ISSUE_LABEL_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
ISSUE_FIELD_PATH_PATTERN = re.compile(
    r"[A-Za-z][A-Za-z0-9_]{0,63}(?:\[\]|\.[A-Za-z][A-Za-z0-9_]{0,63}){0,15}"
)


class QualityError(ValueError):
    """未知の状態名・理由コード、または不正なIssue。"""


def require_reason_code(code: object) -> str:
    if type(code) is not str or code not in REASON_CODES:
        raise QualityError("unknown_reason_code")
    return code


def parse_state[E: StrEnum](enum: type[E], value: object) -> E:
    """保存値・入力値を固定語彙の状態へ変換する。未知の値は拒否する。"""
    if type(value) is not str:
        raise QualityError("unknown_state")
    try:
        return enum(value)
    except ValueError:
        raise QualityError("unknown_state") from None


@dataclass(frozen=True, slots=True)
class Issue:
    """取得・検証の異常1件。生値・接続情報・メッセージ本文・秘密情報を持たない（取得設計7.3）。

    `target` は安全な正規化済み根拠がある場合の固定長識別子、`field` は固定フィールドパス。
    """

    code: str
    severity: Severity
    disposition: Disposition
    source: Source | None = None
    operation: str | None = None
    network: NetworkIdentifier | None = None
    generation_id: bytes | None = None
    height_range: HeightRange | None = None
    scope: str | None = None
    field: str | None = None
    target: bytes | None = None
    affected_count: int | None = None

    def __post_init__(self) -> None:
        require_reason_code(self.code)
        if type(self.severity) is not Severity or type(self.disposition) is not Disposition:
            raise QualityError("invalid_issue_state")
        if self.source is not None and type(self.source) is not Source:
            raise QualityError("invalid_issue_source")
        if self.network is not None and type(self.network) is not NetworkIdentifier:
            raise QualityError("invalid_issue_network")
        if self.generation_id is not None:
            require_hash(self.generation_id)
        if self.height_range is not None and type(self.height_range) is not HeightRange:
            raise QualityError("invalid_issue_range")
        for text, vocabulary in (
            (self.operation, ISSUE_OPERATIONS),
            (self.scope, ISSUE_SCOPES),
            (self.field, ISSUE_FIELD_PATHS),
        ):
            if text is not None and (type(text) is not str or text not in vocabulary):
                raise QualityError("invalid_issue_label")
        if self.target is not None and (type(self.target) is not bytes or len(self.target) > 32):
            raise QualityError("invalid_issue_target")
        if self.affected_count is not None:
            require_int(self.affected_count, 0)


# 参照設計5.1の終了コード。
_EXIT_CODES: dict[Outcome, int] = {
    Outcome.SUCCESS: 0,
    Outcome.PARTIAL_RESULT: 0,
    Outcome.NO_MATCHES: 0,
    Outcome.INVALID_INPUT: 2,
    Outcome.UNKNOWN_METRIC: 2,
    Outcome.UNSUPPORTED_CONDITION: 2,
    Outcome.OUT_OF_RETENTION: 3,
    Outcome.NOT_ACQUIRED: 3,
    Outcome.TEMPORARILY_UNAVAILABLE: 4,
    Outcome.FAILED: 5,
}

# 全行が利用不能な場合の代表outcomeの優先順（参照設計5.1）。
_UNAVAILABLE_PRECEDENCE = (
    Outcome.FAILED,
    Outcome.TEMPORARILY_UNAVAILABLE,
    Outcome.NOT_ACQUIRED,
    Outcome.OUT_OF_RETENTION,
)


def exit_code_for(outcome: Outcome) -> int:
    if type(outcome) is not Outcome:
        raise QualityError("unknown_outcome")
    return _EXIT_CODES[outcome]


def representative_unavailable_outcome(outcomes: Iterable[Outcome]) -> Outcome:
    """全行利用不能時の代表outcomeを `failed > temporarily_unavailable > not_acquired >
    out_of_retention` の順で選ぶ。"""
    present = set(outcomes)
    if not present.issubset(_UNAVAILABLE_PRECEDENCE):
        raise QualityError("not_unavailable_outcome")
    for outcome in _UNAVAILABLE_PRECEDENCE:
        if outcome in present:
            return outcome
    raise QualityError("no_unavailable_outcome")
