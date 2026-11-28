"""Fixed MongoDB read boundary; no live factory until profiles are approved."""

import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Literal

from bson import BSON, Int64
from bson.errors import BSONError
from pymongo import MongoClient, timeout
from pymongo.errors import ConnectionFailure, OperationFailure, PyMongoError

from symbol_network_report.config import MongoConfig, NetworkConfig, _mongo
from symbol_network_report.models import (
    MAINNET,
    TESTNET,
    BlockIdentity,
    BlockRecord,
    EmbeddedTransactionRecord,
    FinalizationRecord,
    TransactionRecord,
)
from symbol_network_report.mongo_normalization import (
    _binary,
    _mapping,
    _network,
    _nonnegative,
    normalize_block,
    normalize_finalization,
    normalize_transactions,
)
from symbol_network_report.profiles import require_runtime_profile

_MAX_HEIGHT = (1 << 63) - 1
MAX_CHUNK_BLOCKS = 2000
MAX_TX_ROWS = 20_000
_MAX_BSON_BYTES = 32 * 1024 * 1024
_BATCH_SIZE = 500
_TIMEOUT_MS = 30_000

_BLOCK_FIELDS = (
    "block.height",
    "block.timestamp",
    "block.difficulty",
    "block.previousBlockHash",
    "block.network",
    "block.type",
    "block.version",
    "block.signerPublicKey",
    "block.beneficiaryAddress",
    "block.feeMultiplier",
    "block.size",
    "block.harvestingEligibleAccountsCount",
    "block.votingEligibleAccountsCount",
    "block.totalVotingBalance",
    "block.previousImportanceBlockHash",
    "meta.hash",
    "meta.transactionsCount",
    "meta.totalTransactionsCount",
    "meta.totalFee",
)
_IDENTITY_FIELDS = ("block.height", "block.network", "meta.hash")
_TX_FIELDS = (
    "_id",
    "meta.height",
    "meta.index",
    "meta.hash",
    "meta.aggregateId",
    "meta.aggregateHash",
    "transaction.type",
    "transaction.version",
    "transaction.network",
    "transaction.signerPublicKey",
    "transaction.size",
    "transaction.maxFee",
    "transaction.cosignatures.signerPublicKey",
)
_FINAL_FIELDS = (
    "block.height",
    "block.finalizationEpoch",
    "block.finalizationPoint",
    "block.hash",
)
_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){2}")
_HEIGHT_INDEX = (("block.height", -1),)
_TIMESTAMP_INDEX = (("block.timestamp", -1),)
_TX_INDEX = (("meta.height", -1),)
_ROUND_INDEX = (("block.finalizationEpoch", -1), ("block.finalizationPoint", -1))


type FailureKind = Literal["unavailable", "missing", "limit", "budget", "incomplete", "invalid"]


class MongoReadError(RuntimeError):
    """Sanitized read failure, without connection or document values."""

    def __init__(self, reason: str, kind: FailureKind = "invalid") -> None:
        super().__init__(reason)
        self.kind = kind


# Transient server conditions only; authorization and command errors are not retried.
_TRANSIENT_CODES = frozenset({43, 50, 91, 189, 262, 11600, 11602, 13435, 13436})


def _failure_kind(error: PyMongoError) -> FailureKind:
    if isinstance(error, ConnectionFailure) or error.timeout:
        return "unavailable"
    if isinstance(error, OperationFailure) and error.code in _TRANSIENT_CODES:
        return "unavailable"
    return "invalid"


def _height(value: object) -> Int64:
    if type(value) is not int or not 1 <= value <= _MAX_HEIGHT:
        raise MongoReadError("invalid height")
    return Int64(value)


def _range(low: int, high: int) -> dict:
    lower, upper = _height(low), _height(high)
    if upper < lower or upper - lower + 1 > MAX_CHUNK_BLOCKS:
        raise MongoReadError("invalid height range")
    return {"$gte": lower, "$lte": upper}


def _round(value: object) -> int:
    if type(value) is not int or not 0 <= value < 1 << 31:
        raise MongoReadError("unsupported finalization round range")
    return value


def _projection(fields: tuple[str, ...]) -> dict:
    return {"_id": int("_id" in fields), **dict.fromkeys(fields, 1)}


def _check_plan(result: dict, index: tuple[tuple[str, int], ...], *, direction: str | None) -> None:
    """Only a classic linear indexed winning plan is supported initially."""
    planner = result.get("queryPlanner")
    if type(planner) is not dict:
        raise MongoReadError("missing query plan")
    plan = planner.get("winningPlan")
    if type(plan) is not dict:
        raise MongoReadError("missing winning plan")
    if "queryPlan" in plan:
        plan = plan["queryPlan"]
    allowed = {"LIMIT", "FETCH", "PROJECTION_DEFAULT", "PROJECTION_SIMPLE", "PROJECTION_COVERED"}
    for _ in range(16):
        if type(plan) is not dict:
            break
        stage = plan.get("stage")
        if stage == "IXSCAN":
            name = "_".join(f"{key}_{order}" for key, order in index)
            pattern = plan.get("keyPattern")
            if (
                plan.get("indexName") != name
                or type(pattern) is not dict
                or tuple(pattern.items()) != index
                or plan.get("isMultiKey") is not False
                or plan.get("isPartial") is not False
                or plan.get("isSparse") is not False
                or plan.get("direction") not in ("forward", "backward")
                or (direction is not None and plan.get("direction") != direction)
                or "inputStage" in plan
                or "inputStages" in plan
            ):
                break
            return
        if stage not in allowed or "inputStages" in plan:
            break
        plan = plan.get("inputStage")
    raise MongoReadError("unsupported indexed query plan")


def _validated_config(config: MongoConfig) -> MongoConfig:
    data = {"host": config.host, "port": config.port, "auth": config.auth, "tls": config.tls}
    if config.auth == "read_only":
        data.update(
            username_env=config.username_env,
            password_env=config.password_env,
            auth_database=config.auth_database,
        )
    elif any(
        value is not None
        for value in (config.username_env, config.password_env, config.auth_database)
    ):
        raise MongoReadError("unexpected credential references")
    return _mongo(data)


def _client_options(config: MongoConfig) -> dict:
    config = _validated_config(config)
    host = f"[{config.host}]" if ":" in config.host else config.host
    options = {
        "host": host,
        "port": config.port,
        "tls": config.tls,
        "directConnection": True,
        "connect": False,
        "retryReads": False,
        "retryWrites": False,
        "maxPoolSize": 2,
        "minPoolSize": 0,
        "serverSelectionTimeoutMS": 5000,
        "connectTimeoutMS": 5000,
        "socketTimeoutMS": _TIMEOUT_MS,
        "readPreference": "primary",
        "appname": "symbol-network-report",
    }
    if config.auth == "read_only":
        username = os.environ.get(config.username_env or "")
        password = os.environ.get(config.password_env or "")
        if not username or not password:
            raise MongoReadError("missing MongoDB credentials")
        options.update(username=username, password=password, authSource=config.auth_database)
    return options


class _MongoReader:
    """Fixed reads; remaining() supplies the caller's run budget in seconds."""

    def __init__(
        self, database, network: int, *, remaining: Callable[[], float] | None = None
    ) -> None:
        self._database = database
        self._network = network
        self._remaining = remaining

    def _timeout_ms(self) -> int:
        """Never outlive the run budget; MongoDB treats zero as unlimited."""
        if self._remaining is None:
            return _TIMEOUT_MS
        left = int(self._remaining() * 1000)
        if left < 1:
            raise MongoReadError("run budget exhausted", "budget")
        return min(left, _TIMEOUT_MS)

    def _read(
        self,
        collection: str,
        filters: dict,
        fields: tuple[str, ...],
        index: tuple[tuple[str, int], ...],
        *,
        limit: int,
        sort: tuple[tuple[str, int], ...] = (),
        direction: str | None = None,
    ) -> list[dict]:
        projection = _projection(fields)
        limit_ms = self._timeout_ms()
        # The plan check is advisory; the hint makes a missing index an error, not a scan.
        hint = "_".join(f"{key}_{order}" for key, order in index)
        command = {
            "find": collection,
            "filter": filters,
            "projection": projection,
            "limit": limit,
            "batchSize": min(limit, _BATCH_SIZE),
            "maxTimeMS": limit_ms,
            "hint": hint,
        }
        if sort:
            command["sort"] = dict(sort)
        rows = []
        byte_count = 0
        try:
            with timeout(limit_ms / 1000):
                plan = self._database.command(
                    {"explain": command, "verbosity": "queryPlanner", "maxTimeMS": limit_ms}
                )
                _check_plan(plan, index, direction=direction)
                kwargs = {
                    "projection": projection,
                    "limit": limit,
                    "batch_size": min(limit, _BATCH_SIZE),
                    "max_time_ms": limit_ms,
                    "hint": hint,
                }
                if sort:
                    kwargs["sort"] = list(sort)
                with self._database[collection].find(filters, **kwargs) as cursor:
                    for row in cursor:
                        byte_count += len(BSON.encode(row))
                        if len(rows) >= limit or byte_count > _MAX_BSON_BYTES:
                            raise MongoReadError("MongoDB read limit exceeded", "limit")
                        rows.append(row)
        except PyMongoError as error:
            raise MongoReadError("MongoDB read failed", _failure_kind(error)) from None
        except BSONError:
            raise MongoReadError("MongoDB read failed") from None
        return rows

    def server_version(self) -> str:
        """Fixed metadata read; compared with the approved profile versions."""
        limit_ms = self._timeout_ms()
        try:
            with timeout(limit_ms / 1000):
                result = self._database.command({"buildInfo": 1, "maxTimeMS": limit_ms})
        except PyMongoError as error:
            raise MongoReadError("MongoDB read failed", _failure_kind(error)) from None
        version = result.get("version") if type(result) is dict else None
        if type(version) is not str or not _VERSION.fullmatch(version):
            raise MongoReadError("invalid server version")
        return version

    def block_identity(self, height: int) -> BlockIdentity:
        requested = _height(height)
        rows = self._read(
            "blocks", {"block.height": requested}, _IDENTITY_FIELDS, _HEIGHT_INDEX, limit=2
        )
        if len(rows) != 1:
            kind = "invalid" if rows else "missing"
            raise MongoReadError("block identity missing or ambiguous", kind)
        block = _mapping(rows[0].get("block"))
        meta = _mapping(rows[0].get("meta"))
        actual = _nonnegative(block.get("height"), 64, "height", positive=True)
        if actual != height:
            raise MongoReadError("block height mismatch")
        return BlockIdentity(
            actual,
            _network(block.get("network"), self._network),
            _binary(meta.get("hash"), 32, "hash"),
        )

    def blocks(self, low: int, high: int) -> tuple[BlockRecord, ...]:
        bounds = _range(low, high)
        rows = self._read(
            "blocks",
            {"block.height": bounds},
            _BLOCK_FIELDS,
            _HEIGHT_INDEX,
            limit=high - low + 2,
            sort=(("block.height", 1),),
            direction="backward",
        )
        records = tuple(normalize_block(row, expected_network=self._network) for row in rows)
        if tuple(row.height for row in records) != tuple(range(low, high + 1)):
            raise MongoReadError("block range incomplete or inconsistent", "incomplete")
        return records

    def transactions(
        self, low: int, high: int
    ) -> tuple[tuple[TransactionRecord, ...], tuple[EmbeddedTransactionRecord, ...]]:
        bounds = _range(low, high)
        rows = self._read(
            "transactions",
            {"meta.height": bounds},
            _TX_FIELDS,
            _TX_INDEX,
            limit=MAX_TX_ROWS + 1,
            sort=(("meta.height", 1),),
            direction="backward",
        )
        if len(rows) > MAX_TX_ROWS:
            raise MongoReadError("transaction row limit exceeded", "limit")
        top, embedded = normalize_transactions(rows, expected_network=self._network)
        if any(not low <= row.height <= high for row in (*top, *embedded)):
            raise MongoReadError("transaction outside requested range")
        return top, embedded

    def finalized_round(self, epoch: int, point: int) -> FinalizationRecord:
        rows = self._read(
            "finalizedBlocks",
            {"block.finalizationEpoch": _round(epoch), "block.finalizationPoint": _round(point)},
            _FINAL_FIELDS,
            _ROUND_INDEX,
            limit=2,
        )
        if len(rows) != 1:
            kind = "invalid" if rows else "missing"
            raise MongoReadError("finalization round missing or ambiguous", kind)
        record = normalize_finalization(rows[0])
        if (record.epoch, record.point) != (epoch, point):
            raise MongoReadError("finalization round mismatch")
        return record

    def _timestamp_boundary(self, timestamp_ms: int, *, start: bool) -> BlockRecord | None:
        if type(timestamp_ms) is not int or not 0 <= timestamp_ms <= _MAX_HEIGHT:
            raise MongoReadError("invalid timestamp")
        rows = self._read(
            "blocks",
            {"block.timestamp": {"$gte" if start else "$lt": Int64(timestamp_ms)}},
            _BLOCK_FIELDS,
            _TIMESTAMP_INDEX,
            limit=1,
            sort=(("block.timestamp", 1 if start else -1),),
            direction="backward" if start else "forward",
        )
        if not rows:
            return None
        record = normalize_block(rows[0], expected_network=self._network)
        if (record.timestamp_ms >= timestamp_ms) != start:
            raise MongoReadError("timestamp boundary mismatch")
        return record

    def first_at_or_after(self, timestamp_ms: int) -> BlockRecord | None:
        return self._timestamp_boundary(timestamp_ms, start=True)

    def last_before(self, timestamp_ms: int) -> BlockRecord | None:
        return self._timestamp_boundary(timestamp_ms, start=False)


@contextmanager
def open_mongo(
    config: NetworkConfig,
    *,
    profile_id: str,
    versions: tuple[str, ...],
    remaining: Callable[[], float] | None = None,
) -> Iterator[_MongoReader]:
    if config.enabled is not True:
        raise MongoReadError("network disabled")
    if config.network not in ("mainnet", "testnet"):
        raise MongoReadError("unsupported network")
    mongo = _validated_config(config.mongo)
    require_runtime_profile(profile_id, "mongodb", versions)
    network = MAINNET if config.network == "mainnet" else TESTNET
    try:
        client = MongoClient(**_client_options(mongo))
    except PyMongoError, ValueError:
        raise MongoReadError("MongoDB client setup failed") from None
    try:
        yield _MongoReader(client["catapult"], network, remaining=remaining)
    finally:
        client.close()
