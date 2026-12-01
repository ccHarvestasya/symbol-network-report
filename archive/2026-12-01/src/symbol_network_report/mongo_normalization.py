"""Pure normalization of candidate Catapult BSON shapes; never opens a connection."""

from collections.abc import Iterable

from bson import Binary, Int64, ObjectId

from symbol_network_report.models import (
    AGGREGATE_TYPES,
    IMPORTANCE_BLOCK,
    MAINNET,
    NEMESIS_BLOCK,
    NORMAL_BLOCK,
    TESTNET,
    BlockRecord,
    EmbeddedTransactionRecord,
    FinalizationRecord,
    ImportanceBlockData,
    TransactionRecord,
)


class NormalizationError(ValueError):
    """Sanitized structural error with no raw source values."""


def _mapping(value: object) -> dict:
    if type(value) is not dict:
        raise NormalizationError("expected BSON document")
    return value


def _field(document: dict, name: str) -> object:
    if name not in document:
        raise NormalizationError(f"missing field: {name}")
    return document[name]


def _signed(value: object, bits: int, name: str) -> int:
    expected = Int64 if bits == 64 else int
    if type(value) is not expected:
        raise NormalizationError(f"invalid BSON integer type: {name}")
    if not -(1 << (bits - 1)) <= value < (1 << (bits - 1)):
        raise NormalizationError(f"invalid BSON integer width: {name}")
    return int(value)


def _nonnegative(value: object, bits: int, name: str, *, positive: bool = False) -> int:
    number = _signed(value, bits, name)
    if number < int(positive):
        raise NormalizationError(f"invalid integer range: {name}")
    return number


def _unsigned(value: object, bits: int, name: str) -> int:
    number = _signed(value, bits, name)
    return number if number >= 0 else number + (1 << bits)


def _small(value: object, maximum: int, name: str, *, minimum: int = 0) -> int:
    number = _signed(value, 32, name)
    if not minimum <= number <= maximum:
        raise NormalizationError(f"invalid integer range: {name}")
    return number


def _binary(value: object, length: int, name: str) -> bytes:
    # PyMongo decodes generic subtype 0 as bytes; Binary(0) is accepted for fixtures.
    if type(value) is Binary:
        if value.subtype != 0:
            raise NormalizationError(f"invalid BSON binary subtype: {name}")
    elif type(value) is not bytes:
        raise NormalizationError(f"invalid BSON binary type: {name}")
    if len(value) != length:
        raise NormalizationError(f"invalid binary length: {name}")
    return bytes(value)


def _network(value: object, expected: int) -> int:
    if type(expected) is not int or expected not in (MAINNET, TESTNET):
        raise NormalizationError("unsupported expected network")
    network = _small(value, 255, "network")
    if network != expected:
        raise NormalizationError("network mismatch")
    return network


def _object_id(value: object) -> ObjectId:
    if type(value) is not ObjectId:
        raise NormalizationError("invalid BSON ObjectId")
    return value


_IMPORTANCE_FIELDS = (
    "harvestingEligibleAccountsCount",
    "votingEligibleAccountsCount",
    "totalVotingBalance",
    "previousImportanceBlockHash",
)


def normalize_block(raw: object, *, expected_network: int) -> BlockRecord:
    doc = _mapping(raw)
    block = _mapping(_field(doc, "block"))
    meta = _mapping(_field(doc, "meta"))
    height = _nonnegative(_field(block, "height"), 64, "height", positive=True)
    code = _small(_field(block, "type"), 65535, "block type")
    if code not in (NORMAL_BLOCK, IMPORTANCE_BLOCK, NEMESIS_BLOCK):
        raise NormalizationError("unsupported block type")
    if (height == 1) != (code == NEMESIS_BLOCK):
        raise NormalizationError("invalid nemesis height/type")
    importance = None
    if code in (IMPORTANCE_BLOCK, NEMESIS_BLOCK):
        importance = ImportanceBlockData(
            _nonnegative(_field(block, _IMPORTANCE_FIELDS[0]), 64, _IMPORTANCE_FIELDS[0]),
            _nonnegative(_field(block, _IMPORTANCE_FIELDS[1]), 32, _IMPORTANCE_FIELDS[1]),
            _unsigned(_field(block, _IMPORTANCE_FIELDS[2]), 64, _IMPORTANCE_FIELDS[2]),
            _binary(_field(block, _IMPORTANCE_FIELDS[3]), 32, _IMPORTANCE_FIELDS[3]),
        )
    elif any(name in block for name in _IMPORTANCE_FIELDS):
        raise NormalizationError("unexpected importance fields")
    top = _nonnegative(_field(meta, "transactionsCount"), 32, "transactionsCount")
    total = _nonnegative(_field(meta, "totalTransactionsCount"), 32, "totalTransactionsCount")
    if total < top:
        raise NormalizationError("invalid transaction counts")
    return BlockRecord(
        height=height,
        timestamp_ms=_nonnegative(_field(block, "timestamp"), 64, "timestamp"),
        block_hash=_binary(_field(meta, "hash"), 32, "hash"),
        previous_block_hash=_binary(_field(block, "previousBlockHash"), 32, "previousBlockHash"),
        network_identifier=_network(_field(block, "network"), expected_network),
        block_type=code,
        version=_small(_field(block, "version"), 255, "version", minimum=1),
        difficulty=_unsigned(_field(block, "difficulty"), 64, "difficulty"),
        signer_public_key=_binary(_field(block, "signerPublicKey"), 32, "signerPublicKey"),
        beneficiary_address=_binary(_field(block, "beneficiaryAddress"), 24, "beneficiaryAddress"),
        transaction_count=top,
        total_transaction_count=total,
        fee_multiplier=_unsigned(_field(block, "feeMultiplier"), 32, "feeMultiplier"),
        total_fee=_unsigned(_field(meta, "totalFee"), 64, "totalFee"),
        size=_nonnegative(_field(block, "size"), 32, "size", positive=True),
        importance=importance,
    )


def normalize_finalization(raw: object) -> FinalizationRecord:
    block = _mapping(_field(_mapping(raw), "block"))
    return FinalizationRecord(
        height=_nonnegative(_field(block, "height"), 64, "height", positive=True),
        epoch=_unsigned(_field(block, "finalizationEpoch"), 32, "finalizationEpoch"),
        point=_unsigned(_field(block, "finalizationPoint"), 32, "finalizationPoint"),
        block_hash=_binary(_field(block, "hash"), 32, "hash"),
    )


def _transaction_fields(meta: dict, tx: dict, expected_network: int) -> dict:
    return {
        "height": _nonnegative(_field(meta, "height"), 64, "height", positive=True),
        "index": _nonnegative(_field(meta, "index"), 32, "index"),
        "transaction_type": _small(_field(tx, "type"), 65535, "transaction type"),
        "version": _small(_field(tx, "version"), 255, "version", minimum=1),
        "network_identifier": _network(_field(tx, "network"), expected_network),
        "signer_public_key": _binary(_field(tx, "signerPublicKey"), 32, "signerPublicKey"),
    }


def _cosigners(tx: dict, code: int) -> tuple[bytes, ...]:
    if code not in AGGREGATE_TYPES:
        if "cosignatures" in tx:
            raise NormalizationError("unexpected cosignatures")
        return ()
    array = _field(tx, "cosignatures")
    if type(array) is not list:
        raise NormalizationError("invalid cosignatures array")
    return tuple(
        _binary(_field(_mapping(row), "signerPublicKey"), 32, "cosignerPublicKey") for row in array
    )


def normalize_transactions(
    rows: Iterable[object], *, expected_network: int
) -> tuple[tuple[TransactionRecord, ...], tuple[EmbeddedTransactionRecord, ...]]:
    """Normalize an already bounded chunk; no I/O or implicit parent lookups."""
    parents: dict[ObjectId, TransactionRecord] = {}
    children: list[tuple[ObjectId, EmbeddedTransactionRecord]] = []
    seen_ids: set[ObjectId] = set()
    seen_hashes: set[bytes] = set()
    top_indexes: set[tuple[int, int]] = set()
    child_indexes: set[tuple[ObjectId, int]] = set()
    for raw in rows:
        doc = _mapping(raw)
        oid = _object_id(_field(doc, "_id"))
        if oid in seen_ids:
            raise NormalizationError("duplicate transaction ObjectId")
        seen_ids.add(oid)
        meta = _mapping(_field(doc, "meta"))
        tx = _mapping(_field(doc, "transaction"))
        fields = _transaction_fields(meta, tx, expected_network)
        if "aggregateId" in meta:
            parent_id = _object_id(meta["aggregateId"])
            if (
                "hash" in meta
                or any(name in tx for name in ("size", "maxFee", "cosignatures"))
                or fields["transaction_type"] in AGGREGATE_TYPES
            ):
                raise NormalizationError("invalid embedded structure")
            child = EmbeddedTransactionRecord(
                **fields, aggregate_hash=_binary(_field(meta, "aggregateHash"), 32, "aggregateHash")
            )
            key = (parent_id, child.index)
            if key in child_indexes:
                raise NormalizationError("duplicate embedded index")
            child_indexes.add(key)
            children.append((parent_id, child))
        else:
            if "aggregateHash" in meta:
                raise NormalizationError("invalid top-level structure")
            parent = TransactionRecord(
                **fields,
                transaction_hash=_binary(_field(meta, "hash"), 32, "hash"),
                size=_nonnegative(_field(tx, "size"), 32, "size", positive=True),
                max_fee=_unsigned(_field(tx, "maxFee"), 64, "maxFee"),
                cosigners=_cosigners(tx, fields["transaction_type"]),
            )
            top_key = (parent.height, parent.index)
            if parent.transaction_hash in seen_hashes or top_key in top_indexes:
                raise NormalizationError("duplicate top-level hash or index")
            seen_hashes.add(parent.transaction_hash)
            top_indexes.add(top_key)
            parents[oid] = parent
    for parent_id, child in children:
        owner = parents.get(parent_id)
        if (
            owner is None
            or owner.transaction_type not in AGGREGATE_TYPES
            or owner.transaction_hash != child.aggregate_hash
            or owner.height != child.height
        ):
            raise NormalizationError("embedded parent mismatch")
    top = tuple(sorted(parents.values(), key=lambda row: (row.height, row.index)))
    embedded = tuple(
        sorted(
            (child for _, child in children),
            key=lambda row: (row.height, row.aggregate_hash, row.index),
        )
    )
    return top, embedded
