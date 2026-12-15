"""Statement・Alias解決・Receipt・Transfer/操作レコード（P02-07、取得設計5.2〜5.6）。

ブロックに帰属するStatementだけを根拠とし、現在のNamespaceリンク・他ブロックの解決・固定の通貨IDで
代用しない。3種Statementの文書総数を `meta.statementsCount` と照合できた場合に限り、存在しない
Statement/Receiptを不存在と判定する。対象外Receiptの内容や未使用Aliasの値は保持しない。
"""

from collections import defaultdict
from dataclasses import dataclass, replace

from ..core.identifiers import NetworkIdentifier
from . import bson_values as bv
from .addresses import alias_namespace_id, derive_address, is_mosaic_alias, is_valid_address
from .blocks import (
    BLOCK_IMPORTANCE,
    BLOCK_NEMESIS,
    BLOCK_NORMAL,
    TX_ADDRESS_ALIAS,
    TX_MOSAIC_ALIAS,
    TX_MOSAIC_DEFINITION,
    TX_MOSAIC_SUPPLY_CHANGE,
    TX_NAMESPACE_REGISTRATION,
    BlockRecord,
    EmbeddedTransactionRecord,
    OperationBody,
    TransactionRecord,
    TransactionSet,
)
from .fields import FieldError, FieldIssue, Fields
from .mongo import StatementRows

RECEIPT_HARVEST_FEE = 0x2143
RECEIPT_INFLATION = 0x5143
KNOWN_RECEIPT_VERSIONS = frozenset({1})
BLOCK_SOURCE = (0, 0)

type Source = tuple[int, int]


@dataclass(frozen=True, slots=True)
class ReceiptEntry:
    """Transaction Statement内のReceipt。Harvest_Fee/Inflation以外は種別・版だけを保持する。"""

    receipt_index: int
    version: int | None
    receipt_type: int | None
    mosaic_id: int | None = None
    amount: int | None = None
    target_address: bytes | None = None


@dataclass(frozen=True, slots=True)
class TransactionStatement:
    height: int
    source: Source
    receipts: tuple[ReceiptEntry, ...]


@dataclass(frozen=True, slots=True)
class ResolutionEntry:
    source: Source
    resolved: bytes | int


@dataclass(frozen=True, slots=True)
class ResolutionStatement:
    kind: str  # "address" / "mosaic"
    height: int
    unresolved: bytes | int
    entries: tuple[ResolutionEntry, ...]
    valid: bool
    conflicting: bool = False
    """同じ高さ・未解決値の重複文書が、異なる（または読めない）解決エントリーを持つ。"""


@dataclass(frozen=True, slots=True)
class BlockStatements:
    """1ブロックのStatement。`complete` はcount照合の結果（Noneは照合不能）。"""

    height: int
    block_hash: bytes
    transaction: dict[Source, TransactionStatement]
    address: dict[bytes, ResolutionStatement]
    mosaic: dict[int, ResolutionStatement]
    document_count: int
    expected_count: int | None
    complete: bool | None
    codes: tuple[str, ...]
    field_issues: tuple[FieldIssue, ...] = ()
    valid_document_count: int = 0
    """`document_count` のうち構造が正しく重複でない文書（重複は最初の1件だけ有効）。"""


@dataclass(frozen=True, slots=True)
class ResolutionRecord:
    """取引時点のAlias解決根拠（取得設計5.4）。`resolved=None` は未解決。

    status: direct（実値の直接指定）、resolved（Statementで解決）、missing（Statement・先行候補なし）、
    ambiguous（同じsourceに異なる解決値、または内容の食い違う重複文書）、invalid（値・解決値の型不正）。
    """

    kind: str
    unresolved: bytes | int
    resolved: bytes | int | None
    status: str
    height: int
    block_hash: bytes
    target_source: Source
    selected_source: Source | None = None
    code: str | None = None


@dataclass(frozen=True, slots=True)
class MosaicTransfer:
    unresolved_id: int | None
    resolution: ResolutionRecord | None
    amount: int | None


@dataclass(frozen=True, slots=True)
class TransferRecord:
    """解決済み送金。`embedded_index=None` はトップレベル。未解決は明示する。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    parent_hash: bytes
    parent_index: int
    embedded_index: int | None
    version: int | None
    signer_public_key: bytes | None
    sender_address: bytes | None
    recipient: ResolutionRecord | None
    mosaics: tuple[MosaicTransfer, ...] | None
    encrypted_format: bool | None
    field_issues: tuple[FieldIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class OperationRecord:
    """モザイク・Namespace操作（取得設計5.6、統計設計4.5の分類）。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    parent_hash: bytes
    parent_index: int
    embedded_index: int | None
    transaction_type: int
    version: int | None
    operation_kind: str | None
    body: OperationBody
    resolution: ResolutionRecord | None = None
    codes: tuple[str, ...] = ()
    field_issues: tuple[FieldIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class ReceiptRecord:
    """M04のHarvest_Fee/Inflation Receipt。識別は世代＋block_hash＋source＋receipt_index。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    source: Source
    receipt_index: int
    receipt_type: int
    version: int
    mosaic_id: int
    amount: int
    target_address: bytes | None


@dataclass(frozen=True, slots=True)
class BlockRewards:
    """ブロック報酬の入力（取得設計5.5）。F・I・実受取総額を別に保持し、按分しない。

    `inflation`/`payout_total` がNoneなら未確認。`verified` は R=F+I の照合（Nemesis・未知種別はNone）。
    """

    height: int
    block_hash: bytes
    fee: int | None
    inflation: int | None
    payout_total: int | None
    payouts: tuple[tuple[bytes, int], ...] | None
    receipts: tuple[ReceiptRecord, ...]
    verified: bool | None
    codes: tuple[str, ...] = ()


# ---- Statementの正規化 ------------------------------------------------------------------------


def _source(value: object) -> Source:
    fields = Fields(value)
    primary = fields.get("primaryId", bv.u32, label="statement.source.primaryId")
    secondary = fields.get("secondaryId", bv.u32, label="statement.source.secondaryId")
    if primary is None or secondary is None:
        raise FieldError("invalid_structure")
    return (primary, secondary)


def _receipts(fields: Fields) -> tuple[ReceiptEntry, ...] | None:
    raw = fields.raw("statement.receipts")
    if type(raw) is not list:
        fields.note("statement.receipts", "invalid_structure")
        return None
    entries: list[ReceiptEntry] = []
    for index, item in enumerate(raw):
        if type(item) is not dict:
            fields.note("statement.receipts", "invalid_structure")
            return None
        entry = Fields(item, "statement.receipts[].")
        version = entry.get("version", bv.u16_code)
        receipt_type = entry.get("type", bv.u16_code)
        if receipt_type in (RECEIPT_HARVEST_FEE, RECEIPT_INFLATION):
            mosaic_id = entry.get("mosaicId", bv.u64)
            amount = entry.get("amount", bv.u64)
            target = (
                entry.get("targetAddress", bv.address24)
                if receipt_type == RECEIPT_HARVEST_FEE
                else None
            )
            entries.append(ReceiptEntry(index, version, receipt_type, mosaic_id, amount, target))
        else:
            entries.append(ReceiptEntry(index, version, receipt_type))
        fields.issues.extend(entry.issues)
    return tuple(entries)


def _resolution(
    fields: Fields, kind: str
) -> tuple[bytes | int | None, tuple[ResolutionEntry, ...] | None]:
    convert = bv.address24 if kind == "address" else bv.u64
    unresolved = fields.get("statement.unresolved", convert)
    raw = fields.raw("statement.resolutionEntries")
    if type(raw) is not list:
        fields.note("statement.resolutionEntries", "invalid_structure")
        return unresolved, None
    entries: list[ResolutionEntry] = []
    for item in raw:
        entry = Fields(item, "statement.resolutionEntries[].")
        source = entry.get("source", _source)
        resolved = entry.get("resolved", convert)
        fields.issues.extend(entry.issues)
        if source is None or resolved is None:
            return unresolved, None
        entries.append(ResolutionEntry(source, resolved))
    # sourceは非減少順であること（対応版ResolutionStatementの追加順）
    if any(a.source > b.source for a, b in zip(entries, entries[1:], strict=False)):
        fields.note("statement.resolutionEntries[].source", "invalid_structure")
        return unresolved, None
    return unresolved, tuple(entries)


def normalize_statements(
    rows: StatementRows,
    blocks: dict[int, BlockRecord],
    excluded: frozenset[int] = frozenset(),
) -> tuple[dict[int, BlockStatements], int]:
    """3種Statementを高さごとに正規化しcountと照合する。戻り値の第2要素は帰属不能文書数。

    `excluded` は採用しなかったブロックの高さで、その文書は他ブロックの照合に影響させない。
    """
    transaction: dict[int, dict[Source, TransactionStatement]] = defaultdict(dict)
    address: dict[int, dict[bytes, ResolutionStatement]] = defaultdict(dict)
    mosaic: dict[int, dict[int, ResolutionStatement]] = defaultdict(dict)
    documents: dict[int, int] = defaultdict(int)
    valid_documents: dict[int, int] = defaultdict(int)
    codes: dict[int, set[str]] = defaultdict(set)
    issues: dict[int, list[FieldIssue]] = defaultdict(list)
    unattributed = 0

    for raw in rows.transaction:
        fields = Fields(raw)
        height = fields.get("statement.height", bv.height)
        if height is not None and height in excluded:
            continue
        if height is None or height not in blocks:
            unattributed += 1
            continue
        documents[height] += 1
        source = fields.get("statement.source", _source)
        receipts = _receipts(fields)
        issues[height].extend(fields.issues)
        if source is None or receipts is None:
            codes[height].add("invalid_structure")
            continue
        if source in transaction[height]:
            codes[height].add("duplicate_record")
            continue
        transaction[height][source] = TransactionStatement(height, source, receipts)
        if not fields.issues:
            valid_documents[height] += 1

    for kind, collection, target in (
        ("address", rows.address_resolution, address),
        ("mosaic", rows.mosaic_resolution, mosaic),
    ):
        for raw in collection:
            fields = Fields(raw)
            height = fields.get("statement.height", bv.height)
            if height is not None and height in excluded:
                continue
            if height is None or height not in blocks:
                unattributed += 1
                continue
            documents[height] += 1
            unresolved, entries = _resolution(fields, kind)
            issues[height].extend(fields.issues)
            if unresolved is None:
                codes[height].add("invalid_structure")
                continue
            existing = target[height].get(unresolved)  # type: ignore[call-overload]
            if existing is not None:
                codes[height].add("duplicate_record")
                if not (existing.valid and entries is not None and existing.entries == entries):
                    # 矛盾する根拠のどちらかを文書順で選ばない。解決を曖昧として扱う。
                    target[height][unresolved] = replace(  # type: ignore[index]
                        existing, conflicting=True
                    )
                continue
            target[height][unresolved] = ResolutionStatement(  # type: ignore[index]
                kind, height, unresolved, entries or (), entries is not None
            )
            if entries is None:
                codes[height].add("invalid_structure")
            elif not fields.issues:
                valid_documents[height] += 1

    result: dict[int, BlockStatements] = {}
    for height, block in blocks.items():
        block_codes = codes[height]
        expected = block.statements_count
        complete: bool | None
        if unattributed:
            complete = None
            block_codes.add("coverage_unverified")
        elif expected is None:
            complete = None
            block_codes.add("statement_count_missing")
        elif documents[height] != expected:
            complete = False
            block_codes.add("statement_count_mismatch")
        else:
            complete = not (block_codes & {"invalid_structure", "duplicate_record"})
        result[height] = BlockStatements(
            height=height,
            block_hash=block.block_hash,
            transaction=dict(transaction[height]),
            address=dict(address[height]),
            mosaic=dict(mosaic[height]),
            document_count=documents[height],
            expected_count=expected,
            complete=complete,
            codes=tuple(sorted(block_codes)),
            field_issues=tuple(issues[height]),
            valid_document_count=valid_documents[height],
        )
    return result, unattributed


# ---- Alias解決 --------------------------------------------------------------------------------


def _select(
    statement: ResolutionStatement | None, target: Source
) -> tuple[bytes | int | None, Source | None, str | None]:
    if statement is None:
        return None, None, "resolution_missing"
    if statement.conflicting:
        return None, None, "resolution_ambiguous"
    if not statement.valid:
        return None, None, "resolution_missing"
    candidates = [e for e in statement.entries if e.source <= target]
    if not candidates:
        return None, None, "resolution_missing"
    best = max(e.source for e in candidates)
    values = {e.resolved for e in candidates if e.source == best}
    if len(values) != 1:
        return None, best, "resolution_ambiguous"
    return values.pop(), best, None


def resolve_address(
    value: bytes,
    source: Source,
    statements: BlockStatements | None,
    network: NetworkIdentifier,
    height: int,
    block_hash: bytes,
) -> ResolutionRecord:
    """UnresolvedAddressを取引時点で解決する。現在のリンク状態を参照しない。"""
    if is_valid_address(value, network):
        return ResolutionRecord("address", value, value, "direct", height, block_hash, source)
    if alias_namespace_id(value, network) is None:
        return ResolutionRecord(
            "address", value, None, "invalid", height, block_hash, source, code="invalid_address"
        )
    statement = statements.address.get(value) if statements is not None else None
    resolved, selected, code = _select(statement, source)
    if code is not None:
        status = "ambiguous" if code == "resolution_ambiguous" else "missing"
        return ResolutionRecord(
            "address", value, None, status, height, block_hash, source, selected, code
        )
    assert type(resolved) is bytes
    if not is_valid_address(resolved, network):
        return ResolutionRecord(
            "address",
            value,
            None,
            "invalid",
            height,
            block_hash,
            source,
            selected,
            "invalid_address",
        )
    return ResolutionRecord(
        "address", value, resolved, "resolved", height, block_hash, source, selected
    )


def resolve_mosaic(
    value: int,
    source: Source,
    statements: BlockStatements | None,
    height: int,
    block_hash: bytes,
) -> ResolutionRecord:
    """UnresolvedMosaicIdを取引時点で解決する。固定の通貨IDで代用しない。"""
    if not is_mosaic_alias(value):
        return ResolutionRecord("mosaic", value, value, "direct", height, block_hash, source)
    statement = statements.mosaic.get(value) if statements is not None else None
    resolved, selected, code = _select(statement, source)
    if code is not None:
        status = "ambiguous" if code == "resolution_ambiguous" else "missing"
        return ResolutionRecord(
            "mosaic", value, None, status, height, block_hash, source, selected, code
        )
    assert type(resolved) is int
    if is_mosaic_alias(resolved):
        return ResolutionRecord(
            "mosaic", value, None, "invalid", height, block_hash, source, selected, "invalid_range"
        )
    return ResolutionRecord(
        "mosaic", value, resolved, "resolved", height, block_hash, source, selected
    )


# ---- Transfer・操作 ---------------------------------------------------------------------------


def _placement(
    record: TransactionRecord | EmbeddedTransactionRecord,
) -> tuple[bytes, int, int | None]:
    if isinstance(record, TransactionRecord):
        return record.transaction_hash, record.index, None
    return record.parent_hash, record.parent_index, record.index


def build_transfer(
    record: TransactionRecord | EmbeddedTransactionRecord,
    statements: BlockStatements | None,
    network: NetworkIdentifier,
) -> TransferRecord | None:
    body = record.transfer
    if body is None:
        return None
    parent_hash, parent_index, embedded_index = _placement(record)
    source = record.receipt_source
    sender = (
        derive_address(record.signer_public_key, network)
        if record.signer_public_key is not None
        else None
    )
    recipient = (
        resolve_address(
            body.recipient, source, statements, network, record.height, record.block_hash
        )
        if body.recipient is not None
        else None
    )
    mosaics = None
    if body.mosaics is not None:
        mosaics = tuple(
            MosaicTransfer(
                entry.unresolved_id,
                resolve_mosaic(
                    entry.unresolved_id, source, statements, record.height, record.block_hash
                )
                if entry.unresolved_id is not None
                else None,
                entry.amount,
            )
            for entry in body.mosaics
        )
    return TransferRecord(
        generation_id=record.generation_id,
        height=record.height,
        block_hash=record.block_hash,
        parent_hash=parent_hash,
        parent_index=parent_index,
        embedded_index=embedded_index,
        version=record.version,
        signer_public_key=record.signer_public_key,
        sender_address=sender,
        recipient=recipient,
        mosaics=mosaics,
        encrypted_format=body.encrypted_format,
        field_issues=record.field_issues,
    )


def _operation_kind(transaction_type: int, body: OperationBody) -> str | None:
    if transaction_type == TX_MOSAIC_DEFINITION:
        return "mosaic_definition"
    if transaction_type == TX_MOSAIC_SUPPLY_CHANGE:
        return {1: "mosaic_supply_increase", 0: "mosaic_supply_decrease"}.get(body.action)  # type: ignore[arg-type]
    if transaction_type == TX_NAMESPACE_REGISTRATION:
        # 過去の存在・有効期間の根拠なしにroot新規/更新を区別しない（統計設計4.5）。
        return {0: "namespace_root_unspecified", 1: "namespace_child_registration"}.get(
            body.registration_type  # type: ignore[arg-type]
        )
    if transaction_type == TX_ADDRESS_ALIAS:
        return {1: "address_alias_link", 0: "address_alias_unlink"}.get(body.alias_action)  # type: ignore[arg-type]
    if transaction_type == TX_MOSAIC_ALIAS:
        return {1: "mosaic_alias_link", 0: "mosaic_alias_unlink"}.get(body.alias_action)  # type: ignore[arg-type]
    return None


def build_operation(
    record: TransactionRecord | EmbeddedTransactionRecord,
    statements: BlockStatements | None,
    network: NetworkIdentifier,
) -> OperationRecord | None:
    body = record.operation
    if body is None or record.transaction_type is None:
        return None
    parent_hash, parent_index, embedded_index = _placement(record)
    codes: list[str] = []
    resolution = None
    if record.transaction_type == TX_MOSAIC_SUPPLY_CHANGE and body.mosaic_id is not None:
        resolution = resolve_mosaic(
            body.mosaic_id, record.receipt_source, statements, record.height, record.block_hash
        )
        if resolution.code is not None:
            codes.append(resolution.code)
    if record.transaction_type in (TX_MOSAIC_ALIAS, TX_MOSAIC_DEFINITION) and (
        body.mosaic_id is not None and is_mosaic_alias(body.mosaic_id)
    ):
        codes.append("invalid_range")  # 実MosaicIdであるべき値
    if record.transaction_type in (
        TX_NAMESPACE_REGISTRATION,
        TX_ADDRESS_ALIAS,
        TX_MOSAIC_ALIAS,
    ) and (body.namespace_id is not None and not is_mosaic_alias(body.namespace_id)):
        codes.append("invalid_range")  # NamespaceIdは最上位ビット1
    if record.transaction_type == TX_ADDRESS_ALIAS and body.address is not None:
        if not is_valid_address(body.address, network):
            codes.append("invalid_address")
    return OperationRecord(
        generation_id=record.generation_id,
        height=record.height,
        block_hash=record.block_hash,
        parent_hash=parent_hash,
        parent_index=parent_index,
        embedded_index=embedded_index,
        transaction_type=record.transaction_type,
        version=record.version,
        operation_kind=_operation_kind(record.transaction_type, body),
        body=body,
        resolution=resolution,
        codes=tuple(dict.fromkeys(codes)),
        field_issues=record.field_issues,
    )


def build_transfers_and_operations(
    transactions: TransactionSet,
    statements: dict[int, BlockStatements],
    network: NetworkIdentifier,
) -> tuple[tuple[TransferRecord, ...], tuple[OperationRecord, ...]]:
    transfers: list[TransferRecord] = []
    operations: list[OperationRecord] = []
    for record in (*transactions.top_level, *transactions.embedded):
        block_statements = statements.get(record.height)
        transfer = build_transfer(record, block_statements, network)
        if transfer is not None:
            transfers.append(transfer)
        operation = build_operation(record, block_statements, network)
        if operation is not None:
            operations.append(operation)
    return tuple(transfers), tuple(operations)


# ---- 報酬・インフレ ---------------------------------------------------------------------------


def block_rewards(
    block: BlockRecord,
    statements: BlockStatements | None,
    currency_mosaic_id: int | None,
) -> BlockRewards:
    """Harvest_Fee/Inflation Receiptから報酬入力を作る。完全性が確認できない総額はNone。"""
    codes: set[str] = set()
    receipts: list[ReceiptRecord] = []
    unusable = False
    if statements is not None:
        for source, statement in sorted(statements.transaction.items()):
            for entry in statement.receipts:
                if entry.receipt_type is None:
                    # 種別が読めないReceiptは報酬Receiptかどうか判定できない。対象外の種別と
                    # 同一視せず、報酬の総額を未確認にする。
                    codes.add("receipt_mismatch")
                    unusable = True
                    continue
                if entry.receipt_type not in (RECEIPT_HARVEST_FEE, RECEIPT_INFLATION):
                    continue
                if entry.version not in KNOWN_RECEIPT_VERSIONS:
                    codes.add("unsupported_version")
                    unusable = True
                    continue
                if (
                    entry.mosaic_id is None
                    or entry.amount is None
                    or (entry.receipt_type == RECEIPT_HARVEST_FEE and entry.target_address is None)
                ):
                    codes.add("receipt_mismatch")
                    unusable = True
                    continue
                if source != BLOCK_SOURCE:
                    # 報酬Receiptはブロック起点(0,0)だけに現れる。他のSourceにあれば
                    # どの合計に属するか確定できないため、報酬の総額を未確認にする。
                    codes.add("receipt_mismatch")
                    unusable = True
                    continue
                assert entry.receipt_type is not None and entry.version is not None
                receipts.append(
                    ReceiptRecord(
                        generation_id=block.generation_id,
                        height=block.height,
                        block_hash=block.block_hash,
                        source=source,
                        receipt_index=entry.receipt_index,
                        receipt_type=entry.receipt_type,
                        version=entry.version,
                        mosaic_id=entry.mosaic_id,
                        amount=entry.amount,
                        target_address=entry.target_address,
                    )
                )
    complete = statements is not None and statements.complete is True and not unusable
    if statements is None or statements.complete is not True:
        codes.add(
            "statement_count_missing"
            if statements is None or statements.complete is None
            else "statement_count_mismatch"
        )
    if currency_mosaic_id is None:
        codes.add("settings_unverified")
        complete = False
    inflation = payout_total = None
    payouts = None
    if currency_mosaic_id is not None:
        if any(r.mosaic_id != currency_mosaic_id for r in receipts):
            codes.add("receipt_mismatch")
            complete = False
    if complete:
        assert currency_mosaic_id is not None
        inflation = sum(r.amount for r in receipts if r.receipt_type == RECEIPT_INFLATION)
        per_target: dict[bytes, int] = defaultdict(int)
        for r in receipts:
            if r.receipt_type == RECEIPT_HARVEST_FEE:
                assert r.target_address is not None
                per_target[r.target_address] += r.amount
        payout_total = sum(per_target.values())
        payouts = tuple(sorted(per_target.items()))
    verified: bool | None = None
    if block.block_type in (BLOCK_NORMAL, BLOCK_IMPORTANCE):
        if inflation is not None and payout_total is not None and block.total_fee is not None:
            verified = payout_total == block.total_fee + inflation
            if not verified:
                codes.add("receipt_mismatch")
    elif block.block_type == BLOCK_NEMESIS:
        verified = None  # Nemesisは R=F+I の必須照合対象外
    return BlockRewards(
        height=block.height,
        block_hash=block.block_hash,
        fee=block.total_fee,
        inflation=inflation,
        payout_total=payout_total,
        payouts=payouts,
        receipts=tuple(receipts),
        verified=verified,
        codes=tuple(sorted(codes)),
    )


def chunk_rewards(
    blocks: dict[int, BlockRecord],
    statements: dict[int, BlockStatements],
    currency_mosaic_id: int | None,
) -> dict[int, BlockRewards]:
    return {
        height: block_rewards(block, statements.get(height), currency_mosaic_id)
        for height, block in sorted(blocks.items())
    }
