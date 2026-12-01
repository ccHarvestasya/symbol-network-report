"""Source-independent records; validation at the normalization boundary."""

from dataclasses import dataclass
from datetime import datetime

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


@dataclass(frozen=True, slots=True)
class ChainInfo:
    height: int
    finalized: FinalizationRecord


@dataclass(frozen=True, slots=True)
class RestNodeIdentity:
    network_identifier: int
    generation_hash_seed: bytes
    version: int


@dataclass(frozen=True, slots=True)
class NodeHealth:
    api_up: bool
    database_up: bool


@dataclass(frozen=True, slots=True)
class BlockIdentity:
    height: int
    network_identifier: int
    block_hash: bytes


RestBlockIdentity = BlockIdentity  # Compatibility name for existing REST callers.


@dataclass(frozen=True, slots=True)
class NetworkProperties:
    network_identifier: int
    generation_hash_seed: bytes
    epoch_adjustment_seconds: int
    block_generation_target_seconds: int
    block_time_smoothing_factor: int
    max_difficulty_blocks: int
    max_transactions_per_block: int
    currency_mosaic_id: int
    importance_grouping: int
    voting_set_grouping: int
    min_harvester_balance: int
    min_voter_balance: int
    default_dynamic_fee_multiplier: int
    fork_heights: tuple[tuple[str, int | tuple[int, ...]], ...]
    raw_fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class FeeMultiplierObservation:
    average: int
    median: int
    highest: int
    lowest: int
    minimum: int


@dataclass(frozen=True, slots=True, repr=False)
class NodeRecord:
    main_public_key: bytes | None
    node_public_key: bytes | None
    endpoint: str | None
    version: str | None
    roles: int | None
    height: int | None
    finalized_height: int | None
    rest_version: str | None
    ssl_enabled: bool | None
    healthy: bool | None
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True, repr=False)
class NodeSnapshot:
    network_identifier: int
    scope: str
    retrieved_at: datetime
    rows: tuple[NodeRecord, ...]
    quality: str
    reasons: tuple[str, ...]
