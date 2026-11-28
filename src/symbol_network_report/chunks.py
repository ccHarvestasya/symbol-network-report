"""Pure completeness checks for one contiguous, bounded block and transaction chunk."""

from collections import defaultdict
from dataclasses import dataclass

from symbol_network_report.chain_identity import ChainCheckError, _hash, _height
from symbol_network_report.models import (
    AGGREGATE_TYPES,
    IMPORTANCE_BLOCK,
    NEMESIS_BLOCK,
    NORMAL_BLOCK,
    BlockRecord,
    EmbeddedTransactionRecord,
    TransactionRecord,
)

SUPPORTED_BLOCK_VERSIONS = frozenset({1})
_HEADER_BYTES = {NORMAL_BLOCK: 376, IMPORTANCE_BLOCK: 424, NEMESIS_BLOCK: 424}


class ChunkError(ChainCheckError):
    """Fixed code naming the failed check; no heights, hashes, or accounts."""


@dataclass(frozen=True, slots=True, repr=False)
class ChainPoint:
    """Last block before a chunk; needed for links, intervals, and weighted difficulty."""

    height: int
    block_hash: bytes
    timestamp_ms: int
    difficulty: int

    def __post_init__(self) -> None:
        _height(self.height)
        _hash(self.block_hash)
        for value in (self.timestamp_ms, self.difficulty):
            if type(value) is not int or value < 0:
                raise ChunkError("invalid_chain_point")

    @classmethod
    def of(cls, block: BlockRecord) -> ChainPoint:
        return cls(block.height, block.block_hash, block.timestamp_ms, block.difficulty)


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedBlock:
    """Counts and fees of one block after every mandatory check has passed."""

    block: BlockRecord
    standalone: int
    aggregates: int
    embedded: int
    top_types: tuple[tuple[int, int], ...]
    embedded_types: tuple[tuple[int, int], ...]
    inner_counts: tuple[int, ...]


@dataclass(frozen=True, slots=True, repr=False)
class BlockChunk:
    chain_id: bytes
    previous: ChainPoint | None
    blocks: tuple[VerifiedBlock, ...]

    @property
    def low(self) -> int:
        return self.blocks[0].block.height

    @property
    def high(self) -> int:
        return self.blocks[-1].block.height

    @property
    def last(self) -> ChainPoint:
        return ChainPoint.of(self.blocks[-1].block)


def _counts(values: list[int]) -> tuple[tuple[int, int], ...]:
    result: dict[int, int] = defaultdict(int)
    for value in values:
        result[value] += 1
    return tuple(sorted(result.items()))


def _verify_block(
    block: BlockRecord,
    top: list[TransactionRecord],
    children: dict[bytes, list[EmbeddedTransactionRecord]],
) -> VerifiedBlock:
    if [row.index for row in top] != list(range(len(top))):
        raise ChunkError("top_level_index_mismatch")
    embedded: list[EmbeddedTransactionRecord] = []
    inner: list[int] = []
    for row in top:
        rows = sorted(children.pop(row.transaction_hash, ()), key=lambda child: child.index)
        if row.transaction_type in AGGREGATE_TYPES:
            if [child.index for child in rows] != list(range(len(rows))):
                raise ChunkError("embedded_index_mismatch")
            inner.append(len(rows))
        elif rows:
            raise ChunkError("embedded_parent_mismatch")
        if any(child.height != block.height for child in rows):
            raise ChunkError("embedded_parent_mismatch")
        embedded.extend(rows)
    if len(top) != block.transaction_count:
        raise ChunkError("top_level_count_mismatch")
    if len(top) + len(embedded) != block.total_transaction_count:
        raise ChunkError("total_count_mismatch")
    sizes = [row.size for row in top]
    if sum(sizes) * block.fee_multiplier != block.total_fee:
        raise ChunkError("total_fee_mismatch")
    # Padding to eight bytes separates transactions; the last one is not padded.
    content = sum(-(-size // 8) * 8 for size in sizes[:-1]) + sum(sizes[-1:])
    if _HEADER_BYTES[block.block_type] + content != block.size:
        raise ChunkError("block_size_mismatch")
    return VerifiedBlock(
        block,
        len(top) - len(inner),
        len(inner),
        len(embedded),
        _counts([row.transaction_type for row in top]),
        _counts([row.transaction_type for row in embedded]),
        tuple(inner),
    )


def verify_chunk(
    chain_id: bytes,
    network: int,
    nemesis_hash: bytes,
    previous: ChainPoint | None,
    low: int,
    high: int,
    blocks: tuple[BlockRecord, ...],
    top: tuple[TransactionRecord, ...],
    embedded: tuple[EmbeddedTransactionRecord, ...],
) -> BlockChunk:
    """Accept a chunk only if every height, link, count, fee, and size is consistent."""
    _hash(chain_id)
    if _height(low) > _height(high):
        raise ChunkError("invalid_chunk_range")
    if [row.height for row in blocks] != list(range(low, high + 1)):
        raise ChunkError("block_range_incomplete")
    if (previous is None) != (low == 1) or (previous and previous.height != low - 1):
        raise ChunkError("chunk_predecessor_mismatch")
    if any(row.network_identifier != network for row in (*blocks, *top, *embedded)):
        raise ChunkError("network_mismatch")
    if any(not low <= row.height <= high for row in (*top, *embedded)):
        raise ChunkError("transaction_outside_chunk")
    if len({row.transaction_hash for row in top}) != len(top):
        raise ChunkError("duplicate_transaction_hash")
    by_height: dict[int, list[TransactionRecord]] = defaultdict(list)
    for row in top:
        by_height[row.height].append(row)
    children: dict[bytes, list[EmbeddedTransactionRecord]] = defaultdict(list)
    for row in embedded:
        children[row.aggregate_hash].append(row)
    verified = []
    parent = previous
    for block in blocks:
        if block.version not in SUPPORTED_BLOCK_VERSIONS:
            raise ChunkError("unsupported_block_version")
        if block.block_type not in _HEADER_BYTES:
            raise ChunkError("unsupported_block_type")
        if parent is None:
            if block.block_hash != nemesis_hash:
                raise ChunkError("nemesis_hash_mismatch")
        else:
            if block.previous_block_hash != parent.block_hash:
                raise ChunkError("block_link_mismatch")
            if block.timestamp_ms <= parent.timestamp_ms:
                raise ChunkError("block_time_mismatch")
        rows = sorted(by_height[block.height], key=lambda row: row.index)
        verified.append(_verify_block(block, rows, children))
        parent = ChainPoint.of(block)
    if any(children.values()):
        raise ChunkError("embedded_parent_mismatch")
    return BlockChunk(chain_id, previous, tuple(verified))
