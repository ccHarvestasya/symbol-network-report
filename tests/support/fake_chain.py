"""取得層試験用の模擬チェーン・MongoDBテストダブル・REST/Nodewatch HTTPモック。

稼働中のノードへ接続しない。BSONの型（Int64/int32/bytes/ObjectId）は対応版のMongoDB表現に合わせる。
"""

import copy
import hashlib
import json
from collections.abc import Callable
from typing import Any

import httpx
from bson import Int64, ObjectId

from symbol_network_report.acquisition import mongo as mongo_module
from symbol_network_report.acquisition.addresses import derive_address
from symbol_network_report.acquisition.blocks import (
    BLOCK_IMPORTANCE,
    BLOCK_NEMESIS,
    BLOCK_NORMAL,
    TX_AGGREGATE_COMPLETE,
    TX_MOSAIC_SUPPLY_CHANGE,
    TX_TRANSFER,
)
from symbol_network_report.acquisition.statements import RECEIPT_HARVEST_FEE, RECEIPT_INFLATION
from symbol_network_report.core.identifiers import ChainIdentity, NetworkIdentifier

CURRENCY = 0x72C0212E67A08BCE
NAMESPACE = 0xE74B99BA41F4AFEE  # 最上位ビット1
EPOCH_ADJUSTMENT = 1_667_250_467
FEE_MULTIPLIER = 100
INFLATION = 1_000_000


def h32(*parts: object) -> bytes:
    return hashlib.sha256(repr(parts).encode()).digest()


def signed64(value: int) -> Int64:
    return Int64(value - 2**64 if value >= 2**63 else value)


def alias_address(network: NetworkIdentifier, namespace_id: int) -> bytes:
    return bytes([network.value | 1]) + namespace_id.to_bytes(8, "little") + bytes(15)


class FakeChain:
    """高さ1..heightの模擬チェーン。偶数高にTransfer、3の倍数高にAggregate（Alias使用）を置く。"""

    def __init__(
        self,
        network: NetworkIdentifier = NetworkIdentifier.TESTNET,
        height: int = 30,
        finalized: int = 20,
        seed: bytes | None = None,
    ) -> None:
        self.network = network
        self.seed = seed or h32("seed", network)
        self.harvester_key = h32("harvester")
        self.harvester = derive_address(self.harvester_key, network)
        self.sender_key = h32("sender")
        self.recipient = derive_address(h32("recipient"), network)
        self.alias_target = derive_address(h32("alias-target"), network)
        self.blocks: dict[int, dict[str, Any]] = {}
        self.transactions: list[dict[str, Any]] = []
        self.transaction_statements: list[dict[str, Any]] = []
        self.address_statements: list[dict[str, Any]] = []
        self.mosaic_statements: list[dict[str, Any]] = []
        self.finalized_blocks: list[dict[str, Any]] = []
        previous = bytes(32)
        for h in range(1, height + 1):
            previous = self._add_block(h, previous)
        self.height = height
        self.finalized = finalized
        self.epoch, self.point = 7, 3
        self.finalized_blocks.append(
            {
                "block": {
                    "height": Int64(finalized),
                    "finalizationEpoch": self.epoch,
                    "finalizationPoint": self.point,
                    "hash": self.hash(finalized),
                }
            }
        )

    # ---- 構築 ---------------------------------------------------------------------------------

    def hash(self, height: int) -> bytes:
        return self.blocks[height]["meta"]["hash"]

    @property
    def identity(self) -> ChainIdentity:
        return ChainIdentity.create(self.network, self.hash(1), self.seed)

    def _add_block(self, h: int, previous: bytes) -> bytes:
        block_hash = h32("block", self.network, h)
        block_type = (
            BLOCK_NEMESIS if h == 1 else (BLOCK_IMPORTANCE if h % 10 == 0 else BLOCK_NORMAL)
        )
        tops: list[dict[str, Any]] = []
        children: list[dict[str, Any]] = []
        resolutions: list[tuple[str, Any, Any, tuple[int, int]]] = []
        if h > 1 and h % 2 == 0:
            tops.append(self._transfer_top(h, len(tops), self.recipient, CURRENCY, 1_000_000))
        if h > 1 and h % 3 == 0:
            parent = self._aggregate(h, len(tops))
            tops.append(parent)
            alias = alias_address(self.network, NAMESPACE)
            children.append(self._embedded_transfer(parent, 0, alias, NAMESPACE, 5))
            children.append(self._embedded_supply(parent, 1, NAMESPACE))
            source = (parent["meta"]["index"] + 1, 1)
            resolutions.append(("address", alias, self.alias_target, source))
            resolutions.append(("mosaic", signed64(NAMESPACE), signed64(CURRENCY), source))
            resolutions.append(("mosaic", signed64(NAMESPACE), signed64(CURRENCY), (source[0], 2)))
        fee = sum(t["transaction"]["size"] * FEE_MULTIPLIER for t in tops)
        documents = 0
        if h > 1:
            self.transaction_statements.append(
                {
                    "statement": {
                        "height": Int64(h),
                        "source": {"primaryId": 0, "secondaryId": 0},
                        "receipts": [
                            {
                                "version": 1,
                                "type": RECEIPT_HARVEST_FEE,
                                "mosaicId": signed64(CURRENCY),
                                "amount": Int64(fee + INFLATION),
                                "targetAddress": self.harvester,
                            },
                            {
                                "version": 1,
                                "type": RECEIPT_INFLATION,
                                "mosaicId": signed64(CURRENCY),
                                "amount": Int64(INFLATION),
                            },
                        ],
                    }
                }
            )
            documents += 1
        grouped: dict[tuple[str, Any], list[dict[str, Any]]] = {}
        for kind, unresolved, resolved, source in resolutions:
            key = (kind, bytes(unresolved) if kind == "address" else int(unresolved))
            grouped.setdefault(key, []).append(
                {"source": {"primaryId": source[0], "secondaryId": source[1]}, "resolved": resolved}
            )
        for (kind, unresolved), entries in grouped.items():
            target = self.address_statements if kind == "address" else self.mosaic_statements
            target.append(
                {
                    "statement": {
                        "height": Int64(h),
                        "unresolved": unresolved if kind == "address" else signed64(unresolved),
                        "resolutionEntries": entries,
                    }
                }
            )
            documents += 1
        self.blocks[h] = {
            "meta": {
                "hash": block_hash,
                "totalFee": Int64(fee),
                "transactionsCount": len(tops),
                "totalTransactionsCount": len(tops) + len(children),
                **({"statementsCount": documents} if documents else {}),
            },
            "block": {
                "height": Int64(h),
                "timestamp": Int64(h * 30_000),
                "previousBlockHash": previous,
                "network": self.network.value,
                "type": block_type,
                "version": 1,
                "size": 400,
                "difficulty": signed64(2**64 - 5 if h == 2 else 10**14),
                "signerPublicKey": self.harvester_key,
                "beneficiaryAddress": self.harvester,
                "feeMultiplier": FEE_MULTIPLIER,
            },
        }
        if h == 1:
            self.blocks[h]["meta"]["statementsCount"] = 0
        self.transactions.extend(tops)
        self.transactions.extend(children)
        return block_hash

    def _common(self, h: int, index: int, tx_type: int) -> dict[str, Any]:
        return {
            "_id": ObjectId(),
            "meta": {"height": Int64(h), "index": index},
            "transaction": {
                "type": tx_type,
                "version": 1,
                "network": self.network.value,
                "signerPublicKey": self.sender_key,
            },
        }

    def _transfer_top(self, h: int, index: int, recipient: bytes, mosaic: int, amount: int):
        doc = self._common(h, index, TX_TRANSFER)
        doc["meta"]["hash"] = h32("tx", h, index)
        doc["meta"]["addresses"] = [derive_address(self.sender_key, self.network), recipient]
        doc["transaction"].update(
            size=200,
            maxFee=Int64(50_000),
            recipientAddress=recipient,
            mosaics=[{"id": signed64(mosaic), "amount": Int64(amount)}],
        )
        return doc

    def _aggregate(self, h: int, index: int) -> dict[str, Any]:
        doc = self._common(h, index, TX_AGGREGATE_COMPLETE)
        doc["meta"]["hash"] = h32("agg", h, index)
        doc["meta"]["addresses"] = [derive_address(self.sender_key, self.network)]
        doc["transaction"].update(size=480, maxFee=Int64(100_000))
        return doc

    def _embedded(self, parent: dict[str, Any], index: int, tx_type: int) -> dict[str, Any]:
        doc = self._common(int(parent["meta"]["height"]), index, tx_type)
        doc["meta"].update(aggregateId=parent["_id"], aggregateHash=parent["meta"]["hash"])
        return doc

    def _embedded_transfer(self, parent, index, recipient, mosaic, amount):
        doc = self._embedded(parent, index, TX_TRANSFER)
        doc["transaction"].update(
            recipientAddress=recipient,
            mosaics=[{"id": signed64(mosaic), "amount": Int64(amount)}],
            message=b"\x01" + bytes(40),
        )
        return doc

    def _embedded_supply(self, parent, index, mosaic):
        doc = self._embedded(parent, index, TX_MOSAIC_SUPPLY_CHANGE)
        doc["transaction"].update(mosaicId=signed64(mosaic), action=1, delta=Int64(10))
        return doc

    # ---- MongoDB ----------------------------------------------------------------------------

    def database(self) -> FakeDatabase:
        return FakeDatabase(
            {
                "blocks": [self.blocks[h] for h in sorted(self.blocks)],
                "transactions": self.transactions,
                "finalizedBlocks": self.finalized_blocks,
                "transactionStatements": self.transaction_statements,
                "addressResolutionStatements": self.address_statements,
                "mosaicResolutionStatements": self.mosaic_statements,
            }
        )

    # ---- REST -------------------------------------------------------------------------------

    def rest_block(self, h: int) -> dict[str, Any]:
        doc = self.blocks[h]
        return {
            "meta": {"hash": doc["meta"]["hash"].hex().upper()},
            "block": {
                "height": str(h),
                "network": self.network.value,
                "timestamp": str(int(doc["block"]["timestamp"])),
                "previousBlockHash": doc["block"]["previousBlockHash"].hex().upper(),
            },
        }

    def rest_routes(self) -> dict[str, Any]:
        name = "testnet" if self.network is NetworkIdentifier.TESTNET else "mainnet"
        routes: dict[str, Any] = {
            "/node/info": {
                "networkIdentifier": self.network.value,
                "networkGenerationHashSeed": self.seed.hex().upper(),
                "version": 0x0100030B,
            },
            "/chain/info": {
                "height": str(self.height),
                "latestFinalizedBlock": {
                    "height": str(self.finalized),
                    "hash": self.hash(self.finalized).hex().upper(),
                    "finalizationEpoch": self.epoch,
                    "finalizationPoint": self.point,
                },
            },
            "/network/properties": {
                "network": {
                    "identifier": name,
                    "generationHashSeed": self.seed.hex().upper(),
                    "epochAdjustment": f"{EPOCH_ADJUSTMENT}s",
                },
                "chain": {
                    "currencyMosaicId": "0x72C0'212E'67A0'8BCE",
                    "enableVerifiableReceipts": "true",
                    "blockGenerationTargetTime": "30s",
                    "maxTransactionsPerBlock": "6'000",
                },
            },
            f"/mosaics/{CURRENCY:016X}": {
                "mosaic": {
                    "id": f"{CURRENCY:016X}",
                    "divisibility": 6,
                    "startHeight": "1",
                    "duration": "0",
                }
            },
            "/node/health": {"status": {"apiNode": "up", "db": "up"}},
            "/node/server": {"serverInfo": {"restVersion": "2.5.2"}},
        }
        for h in self.blocks:
            routes[f"/blocks/{h}"] = self.rest_block(h)
        return routes


class FakeCursor:
    def __init__(self, rows: list[dict[str, Any]], error: Exception | None = None) -> None:
        self._rows = rows
        self._error = error

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def __iter__(self):
        yield from self._rows
        if self._error is not None:
            raise self._error


def _lookup(doc: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(doc, dict) or part not in doc:
            return None
        doc = doc[part]
    return doc


def _matches(doc: dict[str, Any], filters: dict[str, Any]) -> bool:
    for path, condition in filters.items():
        value = _lookup(doc, path)
        if isinstance(condition, dict):
            for op, bound in condition.items():
                if value is None:
                    return False
                if op == "$gte" and not value >= bound:
                    return False
                if op == "$lte" and not value <= bound:
                    return False
                if op == "$lt" and not value < bound:
                    return False
        elif value != condition:
            return False
    return True


DEFAULT_INDEXES = {
    "blocks": [mongo_module.BLOCK_HEIGHT_INDEX, mongo_module.BLOCK_TIMESTAMP_INDEX],
    "transactions": [mongo_module.TRANSACTION_HEIGHT_INDEX],
    "finalizedBlocks": [mongo_module.FINALIZATION_ROUND_INDEX],
    "transactionStatements": [mongo_module.TRANSACTION_STATEMENT_INDEX],
    "addressResolutionStatements": [mongo_module.RESOLUTION_STATEMENT_INDEX],
    "mosaicResolutionStatements": [mongo_module.RESOLUTION_STATEMENT_INDEX],
}


class FakeCollection:
    def __init__(self, database: FakeDatabase, name: str) -> None:
        self._database = database
        self.name = name

    def list_indexes(self):
        if self.name in self._database.index_error:
            raise self._database.index_error[self.name]
        result = [{"name": "_id_", "key": {"_id": 1}}]
        for keys in self._database.indexes.get(self.name, []):
            name = "_".join(f"{k}_{v}" for k, v in keys)
            entry: dict[str, Any] = {"name": name, "key": dict(keys)}
            entry.update(self._database.index_options.get((self.name, keys), {}))
            result.append(entry)
        return iter(result)

    def find(self, filters: dict[str, Any], **kwargs: Any) -> FakeCursor:
        self._database.calls.append((self.name, copy.deepcopy(filters), kwargs))
        hook = self._database.hooks.get(self.name)
        if hook is not None:
            hook(self._database, len([c for c in self._database.calls if c[0] == self.name]))
        if self.name in self._database.find_error:
            error = self._database.find_error[self.name]
            if self._database.error_after is None:
                raise error
        rows = [copy.deepcopy(d) for d in self._database.data[self.name] if _matches(d, filters)]
        for key, direction in reversed(kwargs.get("sort", [])):
            rows.sort(key=lambda d, key=key: _lookup(d, key), reverse=direction < 0)
        rows = rows[: kwargs["limit"]]
        error = self._database.find_error.get(self.name) if self._database.error_after else None
        if error is not None:
            rows = rows[: self._database.error_after]
        return FakeCursor(rows, error)


class FakeDatabase:
    """固定findと索引メタデータだけを持つMongoDBテストダブル。書込み系APIを持たない。"""

    def __init__(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.data = data
        self.indexes = {k: list(v) for k, v in DEFAULT_INDEXES.items()}
        self.index_options: dict[tuple[str, Any], dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.hooks: dict[str, Callable[[FakeDatabase, int], None]] = {}
        self.find_error: dict[str, Exception] = {}
        self.index_error: dict[str, Exception] = {}
        self.error_after: int | None = None

    def __getitem__(self, name: str) -> FakeCollection:
        return FakeCollection(self, name)


# ---- HTTP -----------------------------------------------------------------------------------


def json_response(value: Any, status: int = 200, headers: dict[str, str] | None = None):
    return raw_response(json.dumps(value).encode(), status, headers)


def raw_response(body: bytes, status: int = 200, headers: dict[str, str] | None = None):
    """未読のストリームを持つ応答（実通信と同じくストリーム受信させる）。"""
    return httpx.Response(
        status,
        stream=httpx.ByteStream(body),
        headers={"content-type": "application/json", **(headers or {})},
    )


class Routes:
    """固定パス→応答の辞書を持つHTTPモック。呼出履歴を記録する。"""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.overrides: dict[str, Callable[[httpx.Request], httpx.Response]] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        for prefix in ("/testnet",):
            if path.startswith(prefix + "/api/"):
                path = path[len(prefix) :]
        if path in self.overrides:
            return self.overrides[path](request)
        if path not in self.routes:
            return raw_response(b"{}", 404)
        return json_response(self.routes[path])

    def client(self) -> httpx.Client:
        return httpx.Client(
            transport=httpx.MockTransport(self),
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            follow_redirects=False,
        )


class FakeClock:
    """模擬時計。sleepは実時間を待たず時刻を進める。"""

    def __init__(self, utc_ms: int = 1_800_000_000_000) -> None:
        self.now = 0.0
        self.base = utc_ms
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def utc_ms(self) -> int:
        return self.base + int(self.now * 1000)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
