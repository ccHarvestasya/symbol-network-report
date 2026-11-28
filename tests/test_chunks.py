"""Completeness checks on raw simulated documents through the real normalization."""

from collections.abc import Callable
from dataclasses import replace

import pytest
from bson import Int64, ObjectId

from sim_chain import SimChain, digest
from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.chunks import BlockChunk, ChainPoint, ChunkError, verify_chunk
from symbol_network_report.mongo_normalization import NormalizationError
from symbol_network_report.tx_types import TRANSACTION_TYPES, classify


def point(chain: SimChain, height: int) -> ChainPoint | None:
    return ChainPoint.of(chain.mongo().blocks(height, height)[0]) if height else None


def verify(chain: SimChain, low: int = 2, high: int = 50, **changes: object) -> BlockChunk:
    reader = chain.mongo()
    top, embedded = reader.transactions(low, high)
    arguments = {
        "chain_id": b"c" * 32,
        "network": chain.network,
        "nemesis_hash": chain.blocks[0]["meta"]["hash"],
        "previous": point(chain, low - 1),
        "low": low,
        "high": high,
        "blocks": reader.blocks(low, high),
        "top": top,
        "embedded": embedded,
        **changes,
    }
    return verify_chunk(**arguments)


def tx(chain: SimChain, height: int, *, embedded: bool = False) -> dict:
    rows = [row for row in chain.transactions if row["meta"]["height"] == height]
    return next(row for row in rows if ("aggregateId" in row["meta"]) == embedded)


def test_counts_match_documents() -> None:
    chain = SimChain()
    chunk = verify(chain, 1, 50)
    assert (chunk.low, chunk.high, chunk.previous) == (1, 50, None)
    assert chunk.last == point(chain, 50)
    for item, raw in zip(chunk.blocks, chain.blocks, strict=False):
        rows = [row for row in chain.transactions if row["meta"]["height"] == item.block.height]
        children = [row for row in rows if "aggregateId" in row["meta"]]
        assert item.embedded == len(children)
        assert item.standalone + item.aggregates == len(rows) - len(children)
        assert sum(item.inner_counts) == item.embedded
        assert item.block.total_fee == raw["meta"]["totalFee"]
    assert any(item.embedded for item in chunk.blocks)
    assert any(item.aggregates and not sum(item.inner_counts) for item in chunk.blocks)


def test_unknown_type_is_counted_not_dropped() -> None:
    chunk = verify(SimChain())
    codes = {code for item in chunk.blocks for code, _ in item.embedded_types}
    assert 0x7F7F in codes
    assert classify(0x7F7F) == "unknown"
    assert classify(0x4154) == "transfer"
    assert len(TRANSACTION_TYPES) == 25
    assert all(
        code == row.code and code & 0xC000 == 0x4000 for code, row in TRANSACTION_TYPES.items()
    )


def alter_block(height: int, section: str, name: str, value: object) -> Callable:
    def change(chain: SimChain) -> None:
        chain.blocks[height - 1][section][name] = value

    return change


def alter_tx(height: int, section: str, name: str, value: object, **options: bool) -> Callable:
    def change(chain: SimChain) -> None:
        tx(chain, height, **options)[section][name] = value

    return change


def remove_tx(height: int, **options: bool) -> Callable:
    def change(chain: SimChain) -> None:
        chain.transactions.remove(tx(chain, height, **options))

    return change


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (alter_block(10, "block", "previousBlockHash", digest("x")), "block_link"),
        (alter_block(10, "meta", "hash", digest("x")), "block_link"),
        (alter_block(10, "block", "timestamp", Int64(1)), "block_time"),
        (alter_block(10, "block", "version", 2), "unsupported_block_version"),
        (alter_block(10, "block", "size", 377), "block_size"),
        (alter_block(9, "meta", "totalFee", Int64(1)), "total_fee"),
        (alter_block(9, "block", "feeMultiplier", 1), "total_fee"),
        (alter_block(9, "meta", "transactionsCount", 0), "top_level_count"),
        (alter_block(9, "meta", "totalTransactionsCount", 9), "total_count"),
        (alter_tx(9, "transaction", "size", 198), "total_fee|block_size"),
        (alter_tx(9, "meta", "index", 1), "top_level_index"),
        (alter_tx(7, "meta", "index", 5, embedded=True), "embedded_index"),
        (remove_tx(9), "top_level_count"),
        (remove_tx(14, embedded=True), "embedded_index|total_count"),
    ],
)
def test_inconsistent_documents_are_blocked(change: Callable, code: str) -> None:
    chain = SimChain()
    change(chain)
    with pytest.raises(ChunkError, match=code) as exc:
        verify(chain)
    assert exc.value.disposition == "blocked"


def test_size_padding_between_transactions_only() -> None:
    chain = SimChain()
    item = next(i for i in verify(chain).blocks if i.block.transaction_count > 1)
    rows = [r for r in chain.transactions if r["meta"]["height"] == item.block.height]
    sizes = [r["transaction"]["size"] for r in rows if "hash" in r["meta"]]
    assert sizes[0] % 8
    header = 424 if item.block.importance else 376
    expected = header + sum(size + (-size % 8) for size in sizes[:-1]) + sizes[-1]
    assert item.block.size == expected


def test_orphan_and_wrong_parent_rejected_before_counting() -> None:
    chain = SimChain()
    child = tx(chain, 7, embedded=True)
    child["meta"]["aggregateId"] = ObjectId(b"z" * 12)
    with pytest.raises(NormalizationError):
        verify(chain)
    chain = SimChain()
    top, embedded = chain.mongo().transactions(2, 50)
    wrong = (replace(embedded[0], aggregate_hash=digest("other")), *embedded[1:])
    with pytest.raises(ChunkError):
        verify(chain, embedded=wrong)


def test_range_predecessor_and_network() -> None:
    chain = SimChain()
    for changes, code in (
        ({"previous": point(chain, 5)}, "predecessor"),
        ({"previous": None}, "predecessor"),
        ({"blocks": chain.mongo().blocks(2, 49)}, "range_incomplete"),
        ({"network": 104}, "network_mismatch"),
    ):
        with pytest.raises(ChunkError, match=code):
            verify(chain, **changes)
    with pytest.raises(ChunkError, match="nemesis"):
        verify(chain, 1, 5, nemesis_hash=digest("other"))
    with pytest.raises(ChunkError, match="transaction_outside"):
        verify(chain, 2, 5, top=chain.mongo().transactions(2, 9)[0])
    duplicate = chain.mongo().transactions(2, 50)[0]
    with pytest.raises(ChunkError, match="duplicate"):
        verify(chain, top=(*duplicate, duplicate[0]))


def test_chain_point_bounds() -> None:
    for changes in ({"timestamp_ms": -1}, {"difficulty": True}, {"height": 0}):
        values = {"height": 1, "block_hash": b"h" * 32, "timestamp_ms": 0, "difficulty": 1}
        with pytest.raises(ChainCheckError):
            ChainPoint(**{**values, **changes})
