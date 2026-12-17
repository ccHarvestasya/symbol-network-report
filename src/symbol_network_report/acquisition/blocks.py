"""ブロック・トランザクションの正規化と照合（P02-06、取得設計4.2/4.3/4.7/5.3/5.6/7.1）。

取得した生文書を型付きレコードへ変換する。高さ・ハッシュ・networkを特定できないレコードは採用せず、
その他の不正フィールドは理由付き `None` として当該値と依存指標だけに反映する。取引の親子・index・
件数・手数料の照合はチャンク内で高さごとに行い、異常は当該ブロックに局所化する。
メッセージは暗号化形式の判定にだけ使い、本文・暗号文・そのハッシュを保持しない。
"""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Any

from bson import ObjectId

from ..core.identifiers import NetworkIdentifier
from ..core.timeutil import MAX_UTC_MS
from . import bson_values as bv
from .addresses import alias_namespace_id, is_valid_address
from .fields import FieldError, FieldIssue, Fields

# ブロック種別（取得設計4.2）
BLOCK_NEMESIS = 0x8043
BLOCK_NORMAL = 0x8143
BLOCK_IMPORTANCE = 0x8243
KNOWN_BLOCK_TYPES = frozenset({BLOCK_NEMESIS, BLOCK_NORMAL, BLOCK_IMPORTANCE})
KNOWN_BLOCK_VERSIONS = frozenset({1})

# 取引種別（対応版 client/catapult v1.0.3.11 の登録プラグイン）
TX_TRANSFER = 0x4154
TX_AGGREGATE_COMPLETE = 0x4141
TX_AGGREGATE_BONDED = 0x4241
TX_MOSAIC_DEFINITION = 0x414D
TX_MOSAIC_SUPPLY_CHANGE = 0x424D
TX_NAMESPACE_REGISTRATION = 0x414E
TX_ADDRESS_ALIAS = 0x424E
TX_MOSAIC_ALIAS = 0x434E
AGGREGATE_TYPES = frozenset({TX_AGGREGATE_COMPLETE, TX_AGGREGATE_BONDED})
OPERATION_TYPES = frozenset(
    {
        TX_MOSAIC_DEFINITION,
        TX_MOSAIC_SUPPLY_CHANGE,
        TX_NAMESPACE_REGISTRATION,
        TX_ADDRESS_ALIAS,
        TX_MOSAIC_ALIAS,
    }
)
KNOWN_TRANSACTION_TYPES = frozenset(
    {
        TX_TRANSFER,
        TX_AGGREGATE_COMPLETE,
        TX_AGGREGATE_BONDED,
        TX_MOSAIC_DEFINITION,
        TX_MOSAIC_SUPPLY_CHANGE,
        0x434D,  # Mosaic Supply Revocation
        TX_NAMESPACE_REGISTRATION,
        TX_ADDRESS_ALIAS,
        TX_MOSAIC_ALIAS,
        0x414C,  # Account Key Link
        0x4243,  # VRF Key Link
        0x4143,  # Voting Key Link
        0x424C,  # Node Key Link
        0x4148,  # Hash Lock
        0x4152,  # Secret Lock
        0x4252,  # Secret Proof
        0x4150,  # Account Address Restriction
        0x4250,  # Account Mosaic Restriction
        0x4350,  # Account Operation Restriction
        0x4144,  # Account Metadata
        0x4244,  # Mosaic Metadata
        0x4344,  # Namespace Metadata
        0x4155,  # Multisig Account Modification
        0x4151,  # Mosaic Global Restriction
        0x4251,  # Mosaic Address Restriction
    }
)
# 対応版（catapult v1.0.3.11）のプラグインが受け付ける取引版。Aggregateは1〜3、他の種別は1だけ。
KNOWN_TRANSACTION_VERSIONS = {
    transaction_type: frozenset({1, 2, 3} if transaction_type in AGGREGATE_TYPES else {1})
    for transaction_type in KNOWN_TRANSACTION_TYPES
}
# 固有bodyを解釈する種別の既知版。他の版は共通情報だけを使う。
BODY_VERSIONS = {
    TX_TRANSFER: frozenset({1}),
    TX_MOSAIC_DEFINITION: frozenset({1}),
    TX_MOSAIC_SUPPLY_CHANGE: frozenset({1}),
    TX_NAMESPACE_REGISTRATION: frozenset({1}),
    TX_ADDRESS_ALIAS: frozenset({1}),
    TX_MOSAIC_ALIAS: frozenset({1}),
}
ENCRYPTED_MESSAGE_TYPE = 0x01
ENCRYPTED_MESSAGE_MIN_LENGTH = 29
_NAMESPACE_NAME_CHARS = frozenset(b"abcdefghijklmnopqrstuvwxyz0123456789_-")
NAMESPACE_NAME_MAX = 64


@dataclass(frozen=True, slots=True)
class BlockIdentity:
    height: int
    network: NetworkIdentifier
    block_hash: bytes


@dataclass(frozen=True, slots=True)
class BlockRecord:
    """ブロック明細。`None` は不明（理由は `field_issues`）であり0やfalseではない。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    network: NetworkIdentifier
    timestamp_ms: int | None
    timestamp_utc_ms: int | None
    previous_block_hash: bytes | None
    block_type: int | None
    version: int | None
    size: int | None
    difficulty: int | None
    signer_public_key: bytes | None
    beneficiary_address: bytes | None
    fee_multiplier: int | None
    total_fee: int | None
    top_level_count: int | None
    total_transaction_count: int | None
    statements_count: int | None
    field_issues: tuple[FieldIssue, ...] = ()

    @property
    def kind(self) -> str:
        """nemesis/normal/importance/unknown（不明な種別は `unknown`）。"""
        return {
            BLOCK_NEMESIS: "nemesis",
            BLOCK_NORMAL: "normal",
            BLOCK_IMPORTANCE: "importance",
        }.get(self.block_type, "unknown")  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class MosaicEntry:
    """Transferのモザイク1件。IDは未解決（UnresolvedMosaicId）。"""

    unresolved_id: int | None
    amount: int | None


@dataclass(frozen=True, slots=True)
class TransferBody:
    """Transfer固有項目（未解決）。`mosaics=None` は配列不正（空配列とは異なる）。"""

    recipient: bytes | None
    mosaics: tuple[MosaicEntry, ...] | None
    encrypted_format: bool | None


@dataclass(frozen=True, slots=True)
class OperationBody:
    """モザイク・Namespace操作の固有項目（取得設計5.6）。種別外の項目は `None`。"""

    mosaic_id: int | None = None
    namespace_id: int | None = None
    parent_id: int | None = None
    nonce: int | None = None
    flags: int | None = None
    divisibility: int | None = None
    duration: int | None = None
    action: int | None = None
    delta: int | None = None
    registration_type: int | None = None
    name: str | None = None
    alias_action: int | None = None
    address: bytes | None = None


@dataclass(frozen=True, slots=True)
class TransactionRecord:
    """トップレベル取引。キーは (generation_id, block_hash, transaction_hash)。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    index: int
    transaction_hash: bytes
    transaction_type: int | None
    version: int | None
    signer_public_key: bytes | None
    size: int | None
    max_fee: int | None
    involved_addresses: frozenset[bytes] | None
    transfer: TransferBody | None = None
    operation: OperationBody | None = None
    field_issues: tuple[FieldIssue, ...] = ()

    @property
    def receipt_source(self) -> tuple[int, int]:
        return (self.index + 1, 0)


@dataclass(frozen=True, slots=True)
class EmbeddedTransactionRecord:
    """Aggregate内部取引。キーは親キーと内部index。内部取引のハッシュは持たない。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    parent_hash: bytes
    parent_index: int
    index: int
    transaction_type: int | None
    version: int | None
    signer_public_key: bytes | None
    transfer: TransferBody | None = None
    operation: OperationBody | None = None
    field_issues: tuple[FieldIssue, ...] = ()

    @property
    def receipt_source(self) -> tuple[int, int]:
        return (self.parent_index + 1, self.index + 1)


@dataclass(frozen=True, slots=True)
class BlockTransactionCheck:
    """高さごとの取引照合。`None` は照合不能（根拠不足・未知プラグイン）。"""

    height: int
    top_level_count: int
    embedded_count: int
    invalid_rows: int
    unknown_types: int
    counts_verified: bool | None
    structure_verified: bool
    fee_verified: bool | None
    codes: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return self.counts_verified is True and self.structure_verified and self.invalid_rows == 0


@dataclass(frozen=True, slots=True)
class TransactionSet:
    top_level: tuple[TransactionRecord, ...]
    embedded: tuple[EmbeddedTransactionRecord, ...]
    checks: dict[int, BlockTransactionCheck]
    unattributed_rows: int = 0


# ---- ブロック ---------------------------------------------------------------------------------


def _network(expected: NetworkIdentifier) -> Any:
    def convert(value: object) -> NetworkIdentifier:
        number = bv.u8_code(value)
        if number != expected.value:
            raise FieldError("network_mismatch")
        return expected

    return convert


def normalize_identity(
    row: object, network: NetworkIdentifier
) -> tuple[BlockIdentity | None, tuple[FieldIssue, ...]]:
    """識別projection（block.height・block.network・meta.hash）。特定不能ならNone。"""
    fields = Fields(row)
    height = fields.get("block.height", bv.height)
    found = fields.get("block.network", _network(network))
    block_hash = fields.get("meta.hash", bv.hash32)
    if height is None or found is None or block_hash is None:
        return None, tuple(fields.issues)
    return BlockIdentity(height, found, block_hash), tuple(fields.issues)


def normalize_block(
    row: object,
    network: NetworkIdentifier,
    generation_id: bytes,
    epoch_adjustment_seconds: int | None,
) -> tuple[BlockRecord | None, tuple[FieldIssue, ...]]:
    """ブロック明細を正規化する。高さ・ハッシュ・networkが不正なら採用不可（None）。

    `epoch_adjustment_seconds` は当該高に適用確認済みの値だけを渡す。不明ならUTC時刻をNoneとし
    原時刻を保持する。
    """
    fields = Fields(row)
    height = fields.get("block.height", bv.height)
    block_hash = fields.get("meta.hash", bv.hash32)
    found = fields.get("block.network", _network(network))
    if height is None or block_hash is None or found is None:
        return None, tuple(fields.issues)
    timestamp = fields.get("block.timestamp", bv.timestamp)
    utc = None
    if timestamp is not None and epoch_adjustment_seconds is not None:
        candidate = epoch_adjustment_seconds * 1000 + timestamp
        if candidate <= MAX_UTC_MS:
            utc = candidate
        else:
            fields.note("block.timestamp", "invalid_range")
    block_type = fields.get("block.type", bv.u16_code)
    if block_type is not None:
        if block_type not in KNOWN_BLOCK_TYPES:
            fields.note("block.type", "unknown_type")
        elif (height == 1) != (block_type == BLOCK_NEMESIS):
            fields.note("block.type", "invalid_structure")
    version = fields.get("block.version", bv.positive_u8)
    if version is not None and version not in KNOWN_BLOCK_VERSIONS:
        fields.note("block.version", "unsupported_version")
    top = fields.get("meta.transactionsCount", bv.nonnegative_i32)
    total = fields.get("meta.totalTransactionsCount", bv.nonnegative_i32)
    if top is not None and total is not None and total < top:
        fields.note("meta.totalTransactionsCount", "invalid_range")
        total = None
    statements_count = None
    if fields.present("meta.statementsCount"):
        statements_count = fields.get("meta.statementsCount", bv.nonnegative_i32)
    else:
        fields.note("meta.statementsCount", "statement_count_missing")
    record = BlockRecord(
        generation_id=generation_id,
        height=height,
        block_hash=block_hash,
        network=found,
        timestamp_ms=timestamp,
        timestamp_utc_ms=utc,
        previous_block_hash=fields.get("block.previousBlockHash", bv.hash32),
        block_type=block_type,
        version=version,
        size=fields.get("block.size", bv.positive_i32),
        difficulty=fields.get("block.difficulty", bv.u64),
        signer_public_key=fields.get("block.signerPublicKey", bv.key32),
        beneficiary_address=fields.get("block.beneficiaryAddress", bv.address24),
        fee_multiplier=fields.get("block.feeMultiplier", bv.u32),
        total_fee=fields.get("meta.totalFee", bv.u64),
        top_level_count=top,
        total_transaction_count=total,
        statements_count=statements_count,
        field_issues=(),
    )
    return _with_issues(record, fields.issues), tuple(fields.issues)


def _with_issues(record: Any, issues: list[FieldIssue]) -> Any:
    return replace(record, field_issues=tuple(issues))


# ---- 取引固有項目 -----------------------------------------------------------------------------


def _message_format(value: object) -> bool:
    data = bv.binary(value)
    return len(data) >= ENCRYPTED_MESSAGE_MIN_LENGTH and data[0] == ENCRYPTED_MESSAGE_TYPE


def parse_transfer(fields: Fields) -> TransferBody:
    recipient = fields.get("transaction.recipientAddress", bv.address24)
    raw_mosaics = fields.raw("transaction.mosaics")
    mosaics: tuple[MosaicEntry, ...] | None
    if not fields.present("transaction.mosaics"):
        fields.note("transaction.mosaics", "field_missing")
        mosaics = None
    elif type(raw_mosaics) is not list:
        fields.note("transaction.mosaics", "invalid_structure")
        mosaics = None
    else:
        entries = []
        for item in raw_mosaics:
            entry = Fields(item, "transaction.mosaics[].")
            if type(item) is not dict:
                fields.note("transaction.mosaics", "invalid_structure")
                entries.append(MosaicEntry(None, None))
                continue
            mosaic_id = entry.get("id", bv.u64)
            amount = entry.get("amount", bv.u64)
            fields.issues.extend(entry.issues)
            entries.append(MosaicEntry(mosaic_id, amount))
        mosaics = tuple(entries)
    if fields.present("transaction.message"):
        # 対応版TransferMapperは0バイトのメッセージを省略する。存在すればgeneric binaryを要求する。
        encrypted = fields.get("transaction.message", _message_format)
    else:
        encrypted = False
    return TransferBody(recipient, mosaics, encrypted)


def _namespace_name(value: object) -> str:
    data = bv.binary(value)
    if not 1 <= len(data) <= NAMESPACE_NAME_MAX or not set(data) <= _NAMESPACE_NAME_CHARS:
        raise FieldError("invalid_range")
    return data.decode("ascii")


def parse_operation(fields: Fields, transaction_type: int) -> OperationBody:
    get = fields.get
    if transaction_type == TX_MOSAIC_DEFINITION:
        return OperationBody(
            mosaic_id=get("transaction.id", bv.u64),
            nonce=get("transaction.nonce", bv.u32),
            flags=get("transaction.flags", bv.u8_code),
            divisibility=get("transaction.divisibility", bv.u8_code),
            duration=get("transaction.duration", bv.u64),
        )
    if transaction_type == TX_MOSAIC_SUPPLY_CHANGE:
        return OperationBody(
            mosaic_id=get("transaction.mosaicId", bv.u64),
            action=get("transaction.action", bv.choice(frozenset({0, 1}))),
            delta=get("transaction.delta", bv.u64),
        )
    if transaction_type == TX_NAMESPACE_REGISTRATION:
        registration = get("transaction.registrationType", bv.choice(frozenset({0, 1})))
        body = OperationBody(
            registration_type=registration,
            namespace_id=get("transaction.id", bv.u64),
            name=get("transaction.name", _namespace_name),
        )
        if registration == 0:
            return replace(body, duration=get("transaction.duration", bv.u64))
        if registration == 1:
            return replace(body, parent_id=get("transaction.parentId", bv.u64))
        return body
    if transaction_type == TX_ADDRESS_ALIAS:
        return OperationBody(
            namespace_id=get("transaction.namespaceId", bv.u64),
            alias_action=get("transaction.aliasAction", bv.choice(frozenset({0, 1}))),
            address=get("transaction.address", bv.address24),
        )
    if transaction_type == TX_MOSAIC_ALIAS:
        return OperationBody(
            namespace_id=get("transaction.namespaceId", bv.u64),
            alias_action=get("transaction.aliasAction", bv.choice(frozenset({0, 1}))),
            mosaic_id=get("transaction.mosaicId", bv.u64),
        )
    raise ValueError("not an operation type")


def _bodies(
    fields: Fields, transaction_type: int | None, version: int | None
) -> tuple[TransferBody | None, OperationBody | None]:
    if transaction_type is None or transaction_type not in BODY_VERSIONS:
        return None, None
    if version is None:
        return None, None
    if version not in BODY_VERSIONS[transaction_type]:
        fields.note("transaction.version", "unsupported_version")
        return None, None
    if transaction_type == TX_TRANSFER:
        return parse_transfer(fields), None
    return None, parse_operation(fields, transaction_type)


def _addresses(value: object) -> frozenset[bytes]:
    if type(value) is not list:
        raise FieldError("invalid_structure")
    return frozenset(bv.address24(item) for item in value)


# ---- 取引のチャンク正規化 ---------------------------------------------------------------------


@dataclass(slots=True)
class _Row:
    object_id: ObjectId | None
    height: int | None
    index: int | None
    transaction_type: int | None
    version: int | None
    signer: bytes | None
    fields: Fields
    aggregate_id: ObjectId | None = None
    aggregate_hash: bytes | None = None
    embedded: bool = False
    invalid: bool = False


@dataclass(slots=True)
class _Height:
    top: list[_Row] = field(default_factory=list)
    embedded: list[_Row] = field(default_factory=list)
    invalid: int = 0
    codes: set[str] = field(default_factory=set)


def normalize_transactions(
    rows: list[dict[str, Any]],
    blocks: dict[int, BlockRecord],
    network: NetworkIdentifier,
    generation_id: bytes,
    excluded: frozenset[int] = frozenset(),
) -> TransactionSet:
    """1チャンクの取引行を正規化し、高さごとに親子・index・件数・手数料を照合する。

    `blocks` は同じチャンクで取得・照合済みのブロック。対応するブロックのない行は採用しない。
    `excluded` はチャンク内で採用しなかったブロックの高さで、その行は他ブロックの照合に影響させない。
    高さ不正・範囲外の行は帰属不能として全ブロックの件数照合を未確認にする。
    """
    by_height: dict[int, _Height] = defaultdict(_Height)
    parsed: list[_Row] = []
    unattributed = 0
    for raw in rows:
        fields = Fields(raw)
        object_id = fields.raw("_id")
        object_id = object_id if type(object_id) is ObjectId else None
        height = fields.get("meta.height", bv.height)
        row = _Row(
            object_id=object_id,
            height=height,
            index=fields.get("meta.index", bv.nonnegative_i32),
            transaction_type=fields.get("transaction.type", bv.u16_code),
            version=fields.get("transaction.version", bv.positive_u8),
            signer=fields.get("transaction.signerPublicKey", bv.key32),
            fields=fields,
        )
        fields.get("transaction.network", _network(network))
        if fields.present("meta.aggregateId"):
            row.embedded = True
            row.aggregate_id = fields.get("meta.aggregateId", bv.object_id)
            row.aggregate_hash = fields.get("meta.aggregateHash", bv.hash32)
        if height is not None and height in excluded:
            continue
        if height is None or height not in blocks:
            unattributed += 1
            continue
        state = by_height[height]
        if (
            object_id is None
            or row.index is None
            or (row.embedded and (row.aggregate_id is None or row.aggregate_hash is None))
        ):
            row.invalid = True
            state.invalid += 1
            continue
        if any(i.code == "network_mismatch" for i in fields.issues):
            state.codes.add("network_mismatch")
        parsed.append(row)
        (state.embedded if row.embedded else state.top).append(row)

    top_records: list[TransactionRecord] = []
    embedded_records: list[EmbeddedTransactionRecord] = []
    checks: dict[int, BlockTransactionCheck] = {}
    for height, block in sorted(blocks.items()):
        state = by_height.get(height, _Height())
        tops, children = _normalize_height(state, block, generation_id, network)
        top_records.extend(tops)
        embedded_records.extend(children)
        checks[height] = _check_height(state, block, tops, children, unattributed)
    return TransactionSet(tuple(top_records), tuple(embedded_records), checks, unattributed)


def _normalize_height(
    state: _Height, block: BlockRecord, generation_id: bytes, network: NetworkIdentifier
) -> tuple[list[TransactionRecord], list[EmbeddedTransactionRecord]]:
    tops: list[TransactionRecord] = []
    parents: dict[ObjectId, TransactionRecord] = {}
    seen_hashes: set[bytes] = set()
    seen_indexes: set[int] = set()
    for row in sorted(state.top, key=lambda r: r.index or 0):
        fields = row.fields
        if fields.present("meta.aggregateHash"):
            state.codes.add("invalid_structure")
        transaction_hash = fields.get("meta.hash", bv.hash32)
        if transaction_hash is None:
            state.invalid += 1
            continue
        if transaction_hash in seen_hashes:
            state.codes.add("duplicate_record")
            continue
        assert row.index is not None and row.object_id is not None
        if row.index in seen_indexes:
            state.codes.add("duplicate_index")
            continue
        seen_hashes.add(transaction_hash)
        seen_indexes.add(row.index)
        addresses = fields.get("meta.addresses", _addresses)
        if addresses is not None:
            raw_addresses = fields.raw("meta.addresses")
            if len(addresses) != len(raw_addresses):  # type: ignore[arg-type]
                fields.note("meta.addresses", "duplicate_record")  # 1識別子として扱い診断する
            if any(
                not is_valid_address(a, network) and alias_namespace_id(a, network) is None
                for a in addresses
            ):
                # 未知の識別子表現。値は保持し、集合指標を未確認にする根拠を残す。
                fields.note("meta.addresses", "invalid_address")
        transfer, operation = _bodies(fields, row.transaction_type, row.version)
        size = fields.get("transaction.size", bv.positive_i32)
        max_fee = fields.get("transaction.maxFee", bv.u64)
        if row.transaction_type is not None and row.transaction_type not in KNOWN_TRANSACTION_TYPES:
            fields.note("transaction.type", "unknown_type")
        record = TransactionRecord(
            generation_id=generation_id,
            height=block.height,
            block_hash=block.block_hash,
            index=row.index,
            transaction_hash=transaction_hash,
            transaction_type=row.transaction_type,
            version=row.version,
            signer_public_key=row.signer,
            size=size,
            max_fee=max_fee,
            involved_addresses=addresses,
            transfer=transfer,
            operation=operation,
            field_issues=tuple(fields.issues),
        )
        tops.append(record)
        parents[row.object_id] = record
    children: list[EmbeddedTransactionRecord] = []
    per_parent: dict[ObjectId, set[int]] = defaultdict(set)
    for row in sorted(state.embedded, key=lambda r: r.index or 0):
        fields = row.fields
        assert row.aggregate_id is not None and row.index is not None
        parent = parents.get(row.aggregate_id)
        if (
            parent is None
            or parent.transaction_type not in AGGREGATE_TYPES
            or parent.transaction_hash != row.aggregate_hash
            or fields.present("meta.hash")
            or row.transaction_type in AGGREGATE_TYPES
        ):
            state.codes.add("aggregate_parent_mismatch")
            continue
        if row.index in per_parent[row.aggregate_id]:
            state.codes.add("duplicate_index")
            continue
        per_parent[row.aggregate_id].add(row.index)
        if row.transaction_type is not None and row.transaction_type not in KNOWN_TRANSACTION_TYPES:
            fields.note("transaction.type", "unknown_type")
        transfer, operation = _bodies(fields, row.transaction_type, row.version)
        children.append(
            EmbeddedTransactionRecord(
                generation_id=generation_id,
                height=block.height,
                block_hash=block.block_hash,
                parent_hash=parent.transaction_hash,
                parent_index=parent.index,
                index=row.index,
                transaction_type=row.transaction_type,
                version=row.version,
                signer_public_key=row.signer,
                transfer=transfer,
                operation=operation,
                field_issues=tuple(fields.issues),
            )
        )
    # index連続性（対象版は0始まり連続）
    if sorted(r.index for r in tops) != list(range(len(tops))):
        state.codes.add("invalid_structure")
    for indexes in per_parent.values():
        if sorted(indexes) != list(range(len(indexes))):
            state.codes.add("invalid_structure")
    children.sort(key=lambda r: (r.parent_index, r.index))
    return tops, children


def _check_height(
    state: _Height,
    block: BlockRecord,
    tops: list[TransactionRecord],
    children: list[EmbeddedTransactionRecord],
    unattributed: int,
) -> BlockTransactionCheck:
    codes = set(state.codes)
    unknown = sum(
        1
        for r in (*tops, *children)
        if r.transaction_type is not None and r.transaction_type not in KNOWN_TRANSACTION_TYPES
    )
    structure_ok = not (
        codes
        & {
            "aggregate_parent_mismatch",
            "duplicate_index",
            "duplicate_record",
            "invalid_structure",
            "network_mismatch",
        }
    )
    counts: bool | None
    if block.top_level_count is None or block.total_transaction_count is None:
        counts = None
    elif unattributed or state.invalid:
        counts = None
    else:
        matches = (
            len(tops) == block.top_level_count
            and len(tops) + len(children) == block.total_transaction_count
            and structure_ok
        )
        if matches:
            counts = True
        elif unknown:
            counts = None  # 未知プラグインのDeepCountの意味は保証できない
        else:
            counts = False
            codes.add("transaction_count_mismatch")
    if counts is None:
        codes.add("coverage_unverified")
    fee: bool | None = None
    if counts is True and block.fee_multiplier is not None and block.total_fee is not None:
        sizes = [r.size for r in tops]
        if all(size is not None for size in sizes):
            paid = sum(size * block.fee_multiplier for size in sizes)  # type: ignore[operator]
            fee = paid == block.total_fee
            if not fee:
                codes.add("fee_mismatch")
    return BlockTransactionCheck(
        height=block.height,
        top_level_count=len(tops),
        embedded_count=len(children),
        invalid_rows=state.invalid,
        unknown_types=unknown,
        counts_verified=counts,
        structure_verified=structure_ok,
        fee_verified=fee,
        codes=tuple(sorted(codes)),
    )
