"""Deterministic raw BSON/JSON chain behind fake transports; never opens a socket."""

from __future__ import annotations

import copy
from contextlib import nullcontext
from hashlib import sha256

import httpx
from bson import Int64, ObjectId

from symbol_network_report.http_reads import _JsonReader, _RestReader
from symbol_network_report.models import IMPORTANCE_BLOCK, NEMESIS_BLOCK, NORMAL_BLOCK
from symbol_network_report.mongo_reads import _MongoReader

ORIGIN = "http://127.0.0.1:3000"
NODE_VERSION = 0x0100030B
NAMES = {104: "mainnet", 152: "testnet"}


def digest(*parts: object) -> bytes:
    return sha256(repr(parts).encode()).digest()


def signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >= 1 << (bits - 1) else value


class SimChain:
    """Both sources read the same documents unless a test alters one of them."""

    def __init__(
        self,
        network: int = 152,
        *,
        tip: int = 60,
        finalized: int = 50,
        tag: str = "a",
        epoch: int = 1_667_250_467,
        step_ms: int = 600_000,
        dense: int = 0,
    ) -> None:
        self.network, self.tag, self.epoch = network, tag, epoch
        self.step_ms, self.dense = step_ms, dense
        self.seed = digest("seed", network, tag)
        self.final_height, self.round = finalized, (3, 2)
        self.blocks: list[dict] = []
        self.transactions: list[dict] = []
        self.rest_hashes: dict[int, bytes] = {}
        self.rest_versions = "2.5.2"
        self.mongo_version = "7.0.45"
        self.node_version = NODE_VERSION
        self.health = {"apiNode": "up", "db": "up"}
        self.finds: list[str] = []
        self.gets: list[str] = []
        self.fail_finds: list[Exception] = []
        self.fail_gets: list[httpx.Response] = []
        self.before_find = None
        self.extend(tip)
        self.final_rounds = [self._round(finalized, *self.round)]

    # Chain construction -------------------------------------------------

    def _tx(self, height: int, index: int, kind: int, size: int, **tx: object) -> dict:
        return {
            "_id": ObjectId(digest("oid", self.tag, height, index)[:12]),
            "meta": {
                "height": Int64(height),
                "index": index,
                "hash": digest("tx", self.tag, height, index),
            },
            "transaction": {
                "type": kind,
                "version": 1,
                "network": self.network,
                "signerPublicKey": digest("key", height % 7),
                "size": size,
                "maxFee": Int64(1_000_000),
                "signature": b"unused",
                **tx,
            },
        }

    def _block_txs(self, height: int) -> list[dict]:
        rows: list[dict] = []
        if self.dense and height > 1:
            return [self._tx(height, i, 0x4154, 160 + i % 9) for i in range(self.dense)]
        if height == 1 or height % 3 == 0:
            rows.append(self._tx(height, 0, 0x4154, 197))
        if height % 5 == 0:
            rows.append(self._tx(height, len(rows), 0x4148, 184))
        if height % 7 == 0:
            parent = self._tx(
                height,
                len(rows),
                0x4141 if height % 2 else 0x4241,
                301 + height,
                cosignatures=[{"signerPublicKey": digest("co", height), "version": Int64(0)}],
            )
            rows.append(parent)
            for child in range(height % 4):
                rows.append(
                    {
                        "_id": ObjectId(digest("child", self.tag, height, child)[:12]),
                        "meta": {
                            "height": Int64(height),
                            "index": child,
                            "aggregateId": parent["_id"],
                            "aggregateHash": parent["meta"]["hash"],
                        },
                        "transaction": {
                            "type": 0x4154 if child else 0x7F7F,
                            "version": 1,
                            "network": self.network,
                            "signerPublicKey": digest("key", child),
                        },
                    }
                )
        return rows

    def extend(self, tip: int) -> None:
        for height in range(len(self.blocks) + 1, tip + 1):
            rows = self._block_txs(height)
            top = [row for row in rows if "hash" in row["meta"]]
            importance = height == 1 or height % 20 == 0
            multiplier = 0 if height == 1 else 100 + height % 11
            sizes = [row["transaction"]["size"] for row in top]
            padded = sum(-(-size // 8) * 8 for size in sizes[:-1]) + sum(sizes[-1:])
            kind = (
                NEMESIS_BLOCK if height == 1 else IMPORTANCE_BLOCK if importance else NORMAL_BLOCK
            )
            block = {
                "height": Int64(height),
                "timestamp": Int64((height - 1) * self.step_ms + height % 5 * 1000),
                "difficulty": Int64(signed((1 << 63) + height, 64)),
                "previousBlockHash": self.blocks[-1]["meta"]["hash"] if self.blocks else b"\0" * 32,
                "network": self.network,
                "type": kind,
                "version": 1,
                "signerPublicKey": digest("signer", height % 5),
                "beneficiaryAddress": digest("beneficiary", height % 3)[:24],
                "feeMultiplier": multiplier,
                "size": (424 if importance else 376) + padded,
            }
            if importance:
                block.update(
                    harvestingEligibleAccountsCount=Int64(5),
                    votingEligibleAccountsCount=3,
                    totalVotingBalance=Int64(9),
                    previousImportanceBlockHash=digest("importance", height),
                )
            self.blocks.append(
                {
                    "block": block,
                    "meta": {
                        "hash": digest("block", self.network, self.tag, height),
                        "transactionsCount": len(top),
                        "totalTransactionsCount": len(rows),
                        "totalFee": Int64(sum(sizes) * multiplier),
                    },
                }
            )
            self.transactions.extend(rows)

    def _round(self, height: int, epoch: int, point: int) -> dict:
        return {
            "block": {
                "height": Int64(height),
                "finalizationEpoch": epoch,
                "finalizationPoint": point,
                "hash": self.blocks[height - 1]["meta"]["hash"],
            }
        }

    def finalize(self, height: int) -> None:
        self.extend(max(height + 10, len(self.blocks)))
        self.final_height, self.round = height, (self.round[0], self.round[1] + 1)
        self.final_rounds.append(self._round(height, *self.round))

    # MongoDB -------------------------------------------------------------

    def mongo(self, **options: object) -> _MongoReader:
        return _MongoReader(_Database(self), self.network, **options)

    # REST ----------------------------------------------------------------

    def _rest_hash(self, height: int) -> str:
        if height in self.rest_hashes:
            return self.rest_hashes[height].hex()
        for row in self.blocks:
            if row["block"]["height"] == height:
                return row["meta"]["hash"].hex()
        # Removed from MongoDB only; REST still serves the original block.
        return digest("block", self.network, self.tag, height).hex()

    def _handle(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        path = request.url.path
        self.gets.append(path)
        if self.fail_gets:
            return self.fail_gets.pop(0)
        if path == "/chain/info":
            final = self.final_height
            body = {
                "height": str(len(self.blocks)),
                "latestFinalizedBlock": {
                    "height": str(final),
                    "finalizationEpoch": self.round[0],
                    "finalizationPoint": self.round[1],
                    "hash": self._rest_hash(final),
                },
            }
        elif path == "/node/info":
            body = {
                "networkIdentifier": self.network,
                "networkGenerationHashSeed": self.seed.hex(),
                "version": self.node_version,
            }
        elif path == "/node/server":
            body = {"serverInfo": {"restVersion": self.rest_versions}}
        elif path == "/node/health":
            body = {"status": self.health}
        elif path == "/network/properties":
            body = self._properties()
        elif path.startswith("/blocks/"):
            height = int(path.removeprefix("/blocks/"))
            if height > len(self.blocks):
                return httpx.Response(404, json={})
            body = {
                "block": {"height": str(height), "network": self.network},
                "meta": {"hash": self._rest_hash(height)},
            }
        else:
            raise AssertionError("unexpected REST path")
        return httpx.Response(200, json=body)

    def _properties(self) -> dict:
        forks = dict.fromkeys(
            (
                "totalVotingBalanceCalculationFix",
                "treasuryReissuance",
                "strictAggregateTransactionHash",
                "uniqueAggregateTransactionHash",
                "strictVrfPublicKeyCheck",
                "vrfGammaSubgroupCheck",
            ),
            "0",
        )
        lists = (
            "skipSecretLockUniquenessChecks",
            "skipSecretLockExpirations",
            "forceSecretLockExpirations",
        )
        return {
            "network": {
                "identifier": NAMES[self.network],
                "generationHashSeed": self.seed.hex(),
                "epochAdjustment": f"{self.epoch}s",
            },
            "chain": {
                "blockGenerationTargetTime": "30s",
                "blockTimeSmoothingFactor": "3000",
                "maxDifficultyBlocks": "60",
                "maxTransactionsPerBlock": "6'000",
                "currencyMosaicId": "0x72C0'212E'67A0'8BCE",
                "importanceGrouping": "180",
                "votingSetGrouping": "720",
                "minHarvesterBalance": "10'000'000'000",
                "minVoterBalance": "3'000'000'000'000",
                "defaultDynamicFeeMultiplier": "100",
            },
            "forkHeights": {**forks, **dict.fromkeys(lists, "")},
        }

    def rest(self) -> _RestReader:
        client = httpx.Client(transport=httpx.MockTransport(self._handle))
        return _RestReader(_JsonReader(client, ORIGIN), self.network)


def _value(document: dict, path: str) -> object:
    for part in path.split("."):
        document = document[part]
    return document


def _matches(document: dict, filters: dict) -> bool:
    for path, want in filters.items():
        value = _value(document, path)
        if not isinstance(want, dict):
            want = {"$eq": want}
        for operator, bound in want.items():
            ok = {
                "$eq": value == bound,
                "$gte": value >= bound,
                "$lte": value <= bound,
                "$lt": value < bound,
            }[operator]
            if not ok:
                return False
    return True


def _copy(source: object, target: dict, parts: list[str]) -> None:
    name, *rest = parts
    if name not in source:
        return
    value = source[name]
    if not rest:
        target[name] = copy.deepcopy(value)
    elif isinstance(value, list):
        rows = target.setdefault(name, [{} for _ in value])
        for row, output in zip(value, rows, strict=True):
            _copy(row, output, rest)
    else:
        _copy(value, target.setdefault(name, {}), rest)


class _Database:
    """Implements only the fixed command and find shapes used by the production reader."""

    def __init__(self, chain: SimChain) -> None:
        self._chain = chain

    def command(self, command: dict) -> dict:
        if "buildInfo" in command:
            return {"version": self._chain.mongo_version}
        find = command["explain"]
        fields = list(find["filter"])
        pattern = dict.fromkeys(fields, -1)
        descending = find.get("sort", {}).get(fields[0], -1) == -1
        return {
            "queryPlanner": {
                "winningPlan": {
                    "stage": "IXSCAN",
                    "indexName": "_".join(f"{name}_-1" for name in fields),
                    "keyPattern": pattern,
                    "isMultiKey": False,
                    "isPartial": False,
                    "isSparse": False,
                    "direction": "forward" if descending else "backward",
                }
            }
        }

    def __getitem__(self, name: str) -> _Collection:
        return _Collection(self._chain, name)


class _Collection:
    def __init__(self, chain: SimChain, name: str) -> None:
        self._chain, self._name = chain, name

    def find(self, filters: dict, *, projection, limit, batch_size, max_time_ms, **options):
        chain = self._chain
        assert 1 <= batch_size <= 500
        assert 1 <= max_time_ms <= 30_000
        assert set(options) <= {"sort", "hint"}
        chain.finds.append(self._name)
        if chain.before_find:
            chain.before_find(self._name)
        if chain.fail_finds:
            raise chain.fail_finds.pop(0)
        rows = {
            "blocks": chain.blocks,
            "transactions": chain.transactions,
            "finalizedBlocks": chain.final_rounds,
        }[self._name]
        rows = [row for row in rows if _matches(row, filters)]
        for path, order in reversed(options.get("sort", [])):
            rows.sort(key=lambda row, path=path: _value(row, path), reverse=order < 0)
        result = []
        for row in rows[:limit]:
            output: dict = {}
            for path, include in projection.items():
                if include:
                    _copy(row, output, path.split("."))
            result.append(output)
        return nullcontext(iter(result))
