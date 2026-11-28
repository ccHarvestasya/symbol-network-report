"""Source-independent records; validation at the normalization boundary."""

from dataclasses import dataclass

MAINNET = 104
TESTNET = 152
NORMAL_BLOCK = 0x8143
IMPORTANCE_BLOCK = 0x8243
NEMESIS_BLOCK = 0x8043
AGGREGATE_TYPES = frozenset({0x4141, 0x4241})


@dataclass(frozen=True, slots=True)
class ImportanceBlockData:
    harvesting_eligible_accounts_count: int
    voting_eligible_accounts_count: int
    total_voting_balance: int
    previous_importance_block_hash: bytes


@dataclass(frozen=True, slots=True)
class BlockRecord:
    height: int
    timestamp_ms: int
    block_hash: bytes
    previous_block_hash: bytes
    network_identifier: int
    block_type: int
    version: int
    difficulty: int
    signer_public_key: bytes
    beneficiary_address: bytes
    transaction_count: int
    total_transaction_count: int
    fee_multiplier: int
    total_fee: int
    size: int
    importance: ImportanceBlockData | None


@dataclass(frozen=True, slots=True)
class TransactionRecord:
    height: int
    index: int
    transaction_type: int
    version: int
    network_identifier: int
    signer_public_key: bytes
    transaction_hash: bytes
    size: int
    max_fee: int
    cosigners: tuple[bytes, ...]


@dataclass(frozen=True, slots=True)
class EmbeddedTransactionRecord:
    height: int
    index: int
    transaction_type: int
    version: int
    network_identifier: int
    signer_public_key: bytes
    aggregate_hash: bytes


@dataclass(frozen=True, slots=True)
class FinalizationRecord:
    """Persisted MongoDB round record, not a wall-clock finalization timestamp."""

    height: int
    epoch: int
    point: int
    block_hash: bytes
