"""MongoDB固定読み取り（P02-01、取得設計4.1/4.5/4.6/5.2）。

`MongoReader` は固定のfind操作と索引メタデータの読み取りだけを提供し、MongoClient/Database/
Collectionを外部へ渡さない。各findは固定filter・projection・sort、メタデータから選んだ既存索引の
hint、maxTimeMS、行数・受信容量の上限を持つ。索引不在・不適合ではhintを外して再試行しない。
書込み・索引追加・任意コマンド・任意集約・全件走査は行わない。返す生文書は取得層内の正規化
（`blocks`・`statements`）だけが利用する。
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import bson
from bson import Int64
from bson.errors import BSONError
from pymongo import MongoClient
from pymongo.errors import (
    ConnectionFailure,
    ExecutionTimeout,
    NetworkTimeout,
    OperationFailure,
    PyMongoError,
)

from ..core.config import MongoCredentials, NetworkSettings
from ..core.identifiers import NetworkIdentifier
from ..core.numeric import HEIGHT_MAX, I64_MAX, U32_MAX, require_int
from ..core.quality import Source
from .errors import SourceError
from .runtime import AcquisitionLimits, Budget

type IndexKey = tuple[tuple[str, int], ...]

# 取得設計4.5/5.2の既存索引キー（対応版 mongoDbPrepare.js）。名前ではなくキーで照合する。
BLOCK_HEIGHT_INDEX: IndexKey = (("block.height", -1),)
BLOCK_TIMESTAMP_INDEX: IndexKey = (("block.timestamp", -1),)
TRANSACTION_HEIGHT_INDEX: IndexKey = (("meta.height", -1),)
FINALIZATION_ROUND_INDEX: IndexKey = (
    ("block.finalizationEpoch", -1),
    ("block.finalizationPoint", -1),
)
TRANSACTION_STATEMENT_INDEX: IndexKey = (
    ("statement.height", 1),
    ("statement.source.primaryId", 1),
    ("statement.source.secondaryId", 1),
)
RESOLUTION_STATEMENT_INDEX: IndexKey = (("statement.height", 1), ("statement.unresolved", 1))

IDENTITY_FIELDS = ("block.height", "block.network", "meta.hash")
BOUNDARY_FIELDS = (
    "block.height",
    "block.timestamp",
    "block.network",
    "meta.hash",
    "block.previousBlockHash",
)
BLOCK_FIELDS = (
    "block.height",
    "block.timestamp",
    "block.previousBlockHash",
    "block.network",
    "block.type",
    "block.version",
    "block.size",
    "block.difficulty",
    "block.signerPublicKey",
    "block.beneficiaryAddress",
    "block.feeMultiplier",
    "meta.hash",
    "meta.totalFee",
    "meta.transactionsCount",
    "meta.totalTransactionsCount",
    "meta.statementsCount",
)
TRANSACTION_FIELDS = (
    "_id",
    "meta.height",
    "meta.index",
    "meta.hash",
    "meta.addresses",
    "meta.aggregateId",
    "meta.aggregateHash",
    "transaction.type",
    "transaction.version",
    "transaction.network",
    "transaction.signerPublicKey",
    "transaction.size",
    "transaction.maxFee",
    # Transfer（取得設計5.3）
    "transaction.recipientAddress",
    "transaction.mosaics",
    "transaction.message",
    # モザイク・Namespace操作（取得設計5.6）
    "transaction.id",
    "transaction.nonce",
    "transaction.flags",
    "transaction.divisibility",
    "transaction.duration",
    "transaction.mosaicId",
    "transaction.action",
    "transaction.delta",
    "transaction.registrationType",
    "transaction.name",
    "transaction.parentId",
    "transaction.namespaceId",
    "transaction.aliasAction",
    "transaction.address",
)
FINALIZATION_FIELDS = (
    "block.height",
    "block.finalizationEpoch",
    "block.finalizationPoint",
    "block.hash",
)
TRANSACTION_STATEMENT_FIELDS = (
    "statement.height",
    "statement.source",
    "statement.receipts.version",
    "statement.receipts.type",
    "statement.receipts.mosaicId",
    "statement.receipts.amount",
    "statement.receipts.targetAddress",
)
RESOLUTION_STATEMENT_FIELDS = (
    "statement.height",
    "statement.unresolved",
    "statement.resolutionEntries.source",
    "statement.resolutionEntries.resolved",
)

STATEMENT_COLLECTIONS = (
    ("transactionStatements", TRANSACTION_STATEMENT_INDEX, TRANSACTION_STATEMENT_FIELDS),
    ("addressResolutionStatements", RESOLUTION_STATEMENT_INDEX, RESOLUTION_STATEMENT_FIELDS),
    ("mosaicResolutionStatements", RESOLUTION_STATEMENT_INDEX, RESOLUTION_STATEMENT_FIELDS),
)
_STATEMENT_OPERATIONS = {
    "transactionStatements": "mongo_transaction_statements",
    "addressResolutionStatements": "mongo_address_resolution_statements",
    "mosaicResolutionStatements": "mongo_mosaic_resolution_statements",
}

# 再試行で解決し得るサーバーエラー（接続・選出・シャットダウン等）。認証・命令エラーは含めない。
_TRANSIENT_CODES = frozenset({6, 7, 89, 91, 189, 262, 9001, 10107, 11600, 11602, 13435, 13436})
_AUTH_CODES = frozenset({13, 18})
_HINT_CODES = frozenset({2, 17007})


class MongoCollection(Protocol):
    def list_indexes(self) -> Any: ...

    def find(self, *args: Any, **kwargs: Any) -> Any: ...


class MongoDatabase(Protocol):
    def __getitem__(self, name: str) -> MongoCollection: ...


def _height_bson(value: object) -> Int64:
    return Int64(require_int(value, 1, HEIGHT_MAX))


def _projection(fields: tuple[str, ...]) -> dict[str, int]:
    projection = dict.fromkeys(fields, 1)
    if "_id" not in fields:
        projection["_id"] = 0
    return projection


def _u32_as_int32(value: object) -> int:
    number = require_int(value, 0, U32_MAX)
    return number - 2**32 if number >= 2**31 else number


def _map_error(error: Exception, operation: str) -> SourceError:
    if isinstance(error, ExecutionTimeout | NetworkTimeout):
        return SourceError("timeout", Source.MONGO, operation, retryable=True)
    if isinstance(error, ConnectionFailure):
        return SourceError("connection_failed", Source.MONGO, operation, retryable=True)
    if isinstance(error, OperationFailure):
        if error.code in _AUTH_CODES:
            return SourceError("authentication_failed", Source.MONGO, operation)
        if error.code == 50:
            return SourceError("timeout", Source.MONGO, operation, retryable=True)
        if error.code in _HINT_CODES:
            return SourceError("index_unavailable", Source.MONGO, operation)
        if error.code in _TRANSIENT_CODES:
            return SourceError("connection_failed", Source.MONGO, operation, retryable=True)
        return SourceError("invalid_response", Source.MONGO, operation)
    if isinstance(error, PyMongoError) and getattr(error, "timeout", False):
        return SourceError("timeout", Source.MONGO, operation, retryable=True)
    if isinstance(error, PyMongoError):
        return SourceError("connection_failed", Source.MONGO, operation, retryable=True)
    return SourceError("invalid_response", Source.MONGO, operation)


@dataclass(slots=True)
class StatementBudget:
    """3種Statementで共有する文書数・要素数・容量の上限（取得設計5.2、取引側と別予算）。"""

    documents: int
    elements: int
    bytes: int


@dataclass(frozen=True, slots=True)
class StatementRows:
    transaction: tuple[dict[str, Any], ...]
    address_resolution: tuple[dict[str, Any], ...]
    mosaic_resolution: tuple[dict[str, Any], ...]


class MongoReader:
    """固定の読み取り操作。生文書は取得層の正規化だけが利用する。"""

    def __init__(
        self,
        database: MongoDatabase,
        network: NetworkIdentifier,
        limits: AcquisitionLimits,
        budget: Budget,
    ) -> None:
        if type(network) is not NetworkIdentifier:
            raise ValueError("network required")
        self._database = database
        self._limits = limits
        self._budget = budget
        self._index_names: dict[tuple[str, IndexKey], str] = {}
        self.network = network

    # ---- 共通 -------------------------------------------------------------------------------

    def _max_time_ms(self, operation: str) -> int:
        remaining = self._budget.remaining()
        limit = self._limits.mongo_max_time_ms
        if remaining is not None:
            left = int(remaining * 1000)
            if left < 1:
                raise SourceError("budget_exhausted", Source.MONGO, operation)
            limit = min(limit, left)
        return limit

    def index_name(self, collection: str, keys: IndexKey) -> str:
        """メタデータから対応キーの既存索引名を選ぶ。partial・sparse・hiddenは不適合とする。"""
        cache_key = (collection, keys)
        if cache_key in self._index_names:
            return self._index_names[cache_key]
        operation = "mongo_index_metadata"
        try:
            indexes = list(self._database[collection].list_indexes())
        except Exception as error:  # noqa: BLE001 - 取得元例外を固定コードへ変換する
            raise _map_error(error, operation) from None
        incompatible = False
        for index in indexes:
            if not isinstance(index, Mapping):
                continue
            key = index.get("key")
            if not isinstance(key, Mapping):
                continue
            pattern = tuple((name, value) for name, value in key.items())
            if pattern != keys:
                continue
            name = index.get("name")
            if (
                type(name) is not str
                or "partialFilterExpression" in index
                or index.get("sparse") is True
                or index.get("hidden") is True
            ):
                incompatible = True
                continue
            self._index_names[cache_key] = name
            return name
        code = "index_incompatible" if incompatible else "index_unavailable"
        raise SourceError(code, Source.MONGO, operation)

    def _find(
        self,
        operation: str,
        collection: str,
        filters: dict[str, Any],
        fields: tuple[str, ...],
        index: IndexKey,
        *,
        limit: int,
        sort: tuple[tuple[str, int], ...] = (),
        row_limit: int | None = None,
        byte_limit: int | None = None,
        element_counter: Any = None,
    ) -> list[dict[str, Any]]:
        """固定find。行数上限+1・容量上限を検出したら途中の結果を捨てて失敗とする。"""
        if self._budget.exhausted():
            raise SourceError("budget_exhausted", Source.MONGO, operation)
        hint = self.index_name(collection, index)
        max_time_ms = self._max_time_ms(operation)
        kwargs: dict[str, Any] = {
            "projection": _projection(fields),
            "limit": limit,
            "batch_size": min(limit, self._limits.mongo_batch_size),
            "max_time_ms": max_time_ms,
            "hint": hint,
        }
        if sort:
            kwargs["sort"] = list(sort)
        rows: list[dict[str, Any]] = []
        received = 0
        try:
            with self._database[collection].find(filters, **kwargs) as cursor:
                for row in cursor:
                    if type(row) is not dict:
                        raise SourceError("invalid_response", Source.MONGO, operation)
                    if row_limit is not None and len(rows) >= row_limit:
                        raise SourceError("row_limit_exceeded", Source.MONGO, operation)
                    received += len(bson.encode(row))
                    if byte_limit is not None and received > byte_limit:
                        raise SourceError("byte_limit_exceeded", Source.MONGO, operation)
                    if element_counter is not None:
                        element_counter(row, received)
                    rows.append(row)
        except SourceError:
            raise
        except BSONError:
            raise SourceError("invalid_response", Source.MONGO, operation) from None
        except Exception as error:  # noqa: BLE001
            raise _map_error(error, operation) from None
        return rows

    def _range_filter(self, field: str, low: int, high: int, operation: str) -> dict[str, Any]:
        try:
            lower, upper = _height_bson(low), _height_bson(high)
        except ValueError:
            raise SourceError("invalid_range", Source.MONGO, operation) from None
        if upper < lower or upper - lower + 1 > self._limits.chunk_size:
            raise SourceError("invalid_range", Source.MONGO, operation)
        return {field: {"$gte": lower, "$lte": upper}}

    # ---- blocks / finalizedBlocks ----------------------------------------------------------

    def block_identities(self, low: int, high: int) -> list[dict[str, Any]]:
        """高さ範囲の識別projection（hash再照合用）。存在・一意性の判定は呼出側が行う。"""
        operation = "mongo_block_identity"
        return self._find(
            operation,
            "blocks",
            self._range_filter("block.height", low, high, operation),
            IDENTITY_FIELDS,
            BLOCK_HEIGHT_INDEX,
            limit=high - low + 2,
            sort=(("block.height", 1),),
        )

    def blocks(self, low: int, high: int) -> list[dict[str, Any]]:
        operation = "mongo_blocks"
        return self._find(
            operation,
            "blocks",
            self._range_filter("block.height", low, high, operation),
            BLOCK_FIELDS,
            BLOCK_HEIGHT_INDEX,
            limit=high - low + 2,
            sort=(("block.height", 1),),
        )

    def finalized_round(self, epoch: int, point: int) -> list[dict[str, Any]]:
        """固定Epoch/Pointの確定記録（最大2行）。heightは非一意のため使わない。"""
        operation = "mongo_finalized_round"
        try:
            filters = {
                "block.finalizationEpoch": _u32_as_int32(epoch),
                "block.finalizationPoint": _u32_as_int32(point),
            }
        except ValueError:
            raise SourceError("invalid_range", Source.MONGO, operation) from None
        return self._find(
            operation,
            "finalizedBlocks",
            filters,
            FINALIZATION_FIELDS,
            FINALIZATION_ROUND_INDEX,
            limit=2,
        )

    def block_at_or_after(self, symbol_timestamp_ms: int) -> list[dict[str, Any]]:
        """時刻境界の直後（timestamp >= S の最初の1件）。"""
        return self._time_boundary(symbol_timestamp_ms, after=True)

    def block_before(self, symbol_timestamp_ms: int) -> list[dict[str, Any]]:
        """時刻境界の直前（timestamp < S の最後の1件）。"""
        return self._time_boundary(symbol_timestamp_ms, after=False)

    def _time_boundary(self, value: int, *, after: bool) -> list[dict[str, Any]]:
        operation = "mongo_time_boundary"
        try:
            bound = Int64(require_int(value, 0, I64_MAX))
        except ValueError:
            raise SourceError("invalid_range", Source.MONGO, operation) from None
        return self._find(
            operation,
            "blocks",
            {"block.timestamp": {"$gte" if after else "$lt": bound}},
            BOUNDARY_FIELDS,
            BLOCK_TIMESTAMP_INDEX,
            limit=1,
            sort=(("block.timestamp", 1 if after else -1),),
        )

    # ---- transactions -----------------------------------------------------------------------

    def transactions(self, low: int, high: int) -> list[dict[str, Any]]:
        """取引明細（トップレベル・Embedded）。行数上限+1・容量超過で失敗する。"""
        operation = "mongo_transactions"
        limit = self._limits.transaction_row_limit
        return self._find(
            operation,
            "transactions",
            self._range_filter("meta.height", low, high, operation),
            TRANSACTION_FIELDS,
            TRANSACTION_HEIGHT_INDEX,
            limit=limit + 1,
            sort=(("meta.height", 1),),
            row_limit=limit,
            byte_limit=self._limits.transaction_byte_limit,
        )

    # ---- statements -------------------------------------------------------------------------

    def statements(self, low: int, high: int) -> StatementRows:
        """3種のStatementを同じ高さ範囲で取得する。文書数・要素数・容量は3種合計で制限する。"""
        budget = StatementBudget(
            self._limits.statement_document_limit,
            self._limits.statement_element_limit,
            self._limits.statement_byte_limit,
        )
        results: list[tuple[dict[str, Any], ...]] = []
        for collection, index, fields in STATEMENT_COLLECTIONS:
            operation = _STATEMENT_OPERATIONS[collection]
            start_bytes = budget.bytes

            def count_elements(
                row: dict[str, Any], received: int, operation: str = operation
            ) -> None:
                statement = row.get("statement")
                elements = 0
                if isinstance(statement, dict):
                    for name in ("receipts", "resolutionEntries"):
                        value = statement.get(name)
                        if isinstance(value, list):
                            elements += len(value)
                budget.elements -= elements
                if budget.elements < 0:
                    raise SourceError("element_limit_exceeded", Source.MONGO, operation)

            rows = self._find(
                operation,
                collection,
                self._range_filter("statement.height", low, high, operation),
                fields,
                index,
                limit=budget.documents + 1,
                sort=(("statement.height", 1),),
                row_limit=budget.documents,
                byte_limit=start_bytes,
                element_counter=count_elements,
            )
            budget.documents -= len(rows)
            budget.bytes = start_bytes - sum(len(bson.encode(row)) for row in rows)
            results.append(tuple(rows))
        return StatementRows(*results)


def client_options(
    settings: NetworkSettings,
    credentials: MongoCredentials | None,
    limits: AcquisitionLimits,
) -> dict[str, Any]:
    """MongoClientの固定オプション。自動発見・自動切替・再試行読取を無効にする。"""
    host = settings.mongo_host
    if host is None or settings.mongo_port is None or settings.mongo_database is None:
        raise ValueError("connection settings required")
    if (settings.mongo_auth_mode == "password") != (credentials is not None):
        raise ValueError("credentials do not match authentication mode")
    connect_ms = limits.http_connect_timeout_seconds * 1000
    options: dict[str, Any] = {
        "host": f"[{host}]" if ":" in host else host,
        "port": settings.mongo_port,
        "directConnection": True,
        "connect": False,
        "retryReads": False,
        "retryWrites": False,
        "maxPoolSize": 1,
        "minPoolSize": 0,
        "serverSelectionTimeoutMS": connect_ms,
        "connectTimeoutMS": connect_ms,
        "socketTimeoutMS": limits.mongo_max_time_ms + connect_ms,
        "readPreference": "primary",
        "appname": "symbol-network-report",
        "document_class": dict,
        "tz_aware": False,
    }
    if credentials is not None:
        options.update(
            username=credentials.username.reveal(),
            password=credentials.password.reveal(),
            authSource=credentials.auth_source,
        )
    return options


@contextmanager
def open_mongo(
    network: NetworkIdentifier,
    settings: NetworkSettings,
    credentials: MongoCredentials | None,
    limits: AcquisitionLimits,
    budget: Budget,
) -> Iterator[MongoReader]:
    """networkの接続設定からMongoReaderを開く。設定は `require_chain_connection` 済みであること。"""
    try:
        client: MongoClient[dict[str, Any]] = MongoClient(
            **client_options(settings, credentials, limits)
        )
    except PyMongoError, ValueError, TypeError:
        raise SourceError("connection_failed", Source.MONGO, "mongo_index_metadata") from None
    try:
        assert settings.mongo_database is not None
        yield MongoReader(client[settings.mongo_database], network, limits, budget)
    finally:
        client.close()
