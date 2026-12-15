"""Symbol REST固定読み取り（P02-02、取得設計6.2/6.3）。

固定GETだけを提供し、URL・任意クエリを受け付けない。応答は型付きの値へ正規化し、必須項目の欠損・
不正は `SourceError`（フィールドパス付き）、任意項目の不正は項目別の `None` と `FieldIssue` とする。
REST版が未知であることだけを理由に独立した既知共通項目を破棄しない。
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ..core.identifiers import NetworkIdentifier
from ..core.numeric import U32_MAX, U64_MAX, require_int
from ..core.quality import Source
from .errors import SourceError
from .fields import FieldError, FieldIssue, Fields
from .http import HttpFetch, HttpJsonSource, new_http_client
from .json_values import (
    hex32,
    json_int,
    mosaic_id_hex,
    rest_height,
    rest_timestamp,
    rest_u64,
    setting_bool,
    setting_decimal,
    setting_hex,
    setting_seconds,
    u8,
    u32,
    version_text,
)
from .runtime import AcquisitionLimits, Budget

# Symbol MosaicIdの上限（最上位ビット0）。最上位ビット1はNamespace（Alias）。
MOSAIC_ID_MAX = 2**63 - 1
NETWORK_NAMES = {NetworkIdentifier.MAINNET: "mainnet", NetworkIdentifier.TESTNET: "testnet"}


@dataclass(frozen=True, slots=True)
class Fetched[T]:
    """取得値と取得メタデータ（開始/完了UTC時刻、試行回数）。"""

    value: T
    started_at_ms: int
    finished_at_ms: int
    attempts: int


@dataclass(frozen=True, slots=True)
class ChainInfo:
    height: int
    finalized_height: int
    finalized_hash: bytes
    finalization_epoch: int
    finalization_point: int


@dataclass(frozen=True, slots=True)
class NodeInfo:
    network: NetworkIdentifier
    generation_hash_seed: bytes
    catapult_version: int

    @property
    def catapult_version_text(self) -> str:
        """U32の4バイトを上位から十進のドット区切りにした版（例: 1.0.3.11）。"""
        return ".".join(str(byte) for byte in self.catapult_version.to_bytes(4, "big"))


@dataclass(frozen=True, slots=True)
class RestBlock:
    height: int
    network: NetworkIdentifier
    block_hash: bytes
    timestamp_ms: int
    previous_block_hash: bytes


@dataclass(frozen=True, slots=True)
class NodeHealth:
    api_node: bool | None
    db: bool | None
    field_issues: tuple[FieldIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class ServerInfo:
    rest_version: str | None
    field_issues: tuple[FieldIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class MosaicDefinition:
    """`/mosaics/{id}` の通貨定義。値が不明な項目は `None` と理由。"""

    requested_id: int
    mosaic_id: int | None
    divisibility: int | None
    start_height: int | None
    duration: int | None
    field_issues: tuple[FieldIssue, ...] = ()

    @property
    def id_matches(self) -> bool:
        return self.mosaic_id == self.requested_id


@dataclass(frozen=True, slots=True)
class NetworkProperties:
    """`/network/properties` の正規化値。識別情報とその他の設定項目を項目別に扱う。"""

    network_name: str | None
    generation_hash_seed: bytes | None
    epoch_adjustment_seconds: int | None
    currency_mosaic_id: int | None
    enable_verifiable_receipts: bool | None
    block_generation_target_seconds: int | None
    max_transactions_per_block: int | None
    field_issues: tuple[FieldIssue, ...] = ()


def _required(fields: Fields, operation: str) -> None:
    if fields.issues:
        issue = fields.issues[0]
        raise SourceError(issue.code, Source.REST, operation, field=issue.field)


def normalize_chain_info(value: object) -> ChainInfo:
    operation = "rest_chain_info"
    fields = Fields(value)
    result = (
        fields.get("height", rest_height),
        fields.get("latestFinalizedBlock.height", rest_height),
        fields.get("latestFinalizedBlock.hash", hex32),
        fields.get("latestFinalizedBlock.finalizationEpoch", u32),
        fields.get("latestFinalizedBlock.finalizationPoint", u32),
    )
    _required(fields, operation)
    return ChainInfo(*result)  # type: ignore[arg-type]


def normalize_node_info(value: object, expected: NetworkIdentifier) -> NodeInfo:
    operation = "rest_node_info"
    fields = Fields(value)
    network = fields.get("networkIdentifier", u8)
    seed = fields.get("networkGenerationHashSeed", hex32)
    version = fields.get("version", u32)
    _required(fields, operation)
    if network != expected.value:
        raise SourceError("network_mismatch", Source.REST, operation, field="networkIdentifier")
    return NodeInfo(expected, seed, version)  # type: ignore[arg-type]


def normalize_block(value: object, expected: NetworkIdentifier, height: int) -> RestBlock:
    operation = "rest_block"
    fields = Fields(value)
    result = (
        fields.get("block.height", rest_height),
        fields.get("block.network", u8),
        fields.get("meta.hash", hex32),
        fields.get("block.timestamp", rest_timestamp),
        fields.get("block.previousBlockHash", hex32),
    )
    _required(fields, operation)
    returned_height, network, block_hash, timestamp, previous = result
    if returned_height != height:
        raise SourceError("invalid_response", Source.REST, operation, field="block.height")
    if network != expected.value:
        raise SourceError("network_mismatch", Source.REST, operation, field="block.network")
    return RestBlock(height, expected, block_hash, timestamp, previous)  # type: ignore[arg-type]


def _health_status(value: object) -> bool:
    if value == "up":
        return True
    if value == "down":
        return False
    raise FieldError("invalid_type" if type(value) is not str else "invalid_range")


def normalize_health(value: object) -> NodeHealth:
    fields = Fields(value)
    api = fields.get("status.apiNode", _health_status)
    db = fields.get("status.db", _health_status)
    return NodeHealth(api, db, tuple(fields.issues))


def normalize_server(value: object) -> ServerInfo:
    fields = Fields(value)
    version = fields.get("serverInfo.restVersion", version_text)
    return ServerInfo(version, tuple(fields.issues))


def normalize_mosaic(value: object, requested_id: int) -> MosaicDefinition:
    fields = Fields(value)
    mosaic_id = fields.get("mosaic.id", mosaic_id_hex)
    divisibility = fields.get("mosaic.divisibility", json_int(0, 6))
    start_height = fields.get("mosaic.startHeight", rest_height)
    duration = fields.get("mosaic.duration", rest_u64)
    return MosaicDefinition(
        requested_id, mosaic_id, divisibility, start_height, duration, tuple(fields.issues)
    )


def _network_name(value: object) -> str:
    if type(value) is not str:
        raise FieldError("invalid_type")
    if value not in ("mainnet", "testnet"):
        raise FieldError("invalid_range")
    return value


def normalize_network_properties(value: object) -> NetworkProperties:
    """設定文字列を項目別に解釈する。不明な項目は `None` と理由、0・falseで代替しない。"""
    fields = Fields(value)
    return NetworkProperties(
        network_name=fields.get("network.identifier", _network_name),
        generation_hash_seed=fields.get("network.generationHashSeed", hex32),
        epoch_adjustment_seconds=fields.get("network.epochAdjustment", setting_seconds()),
        currency_mosaic_id=fields.get("chain.currencyMosaicId", setting_hex(1, MOSAIC_ID_MAX)),
        enable_verifiable_receipts=fields.get("chain.enableVerifiableReceipts", setting_bool),
        block_generation_target_seconds=fields.get(
            "chain.blockGenerationTargetTime", setting_seconds(1)
        ),
        max_transactions_per_block=fields.get(
            "chain.maxTransactionsPerBlock", setting_decimal(1, U32_MAX)
        ),
        field_issues=tuple(fields.issues),
    )


class RestReader:
    """networkのREST固定操作。"""

    def __init__(self, source: HttpJsonSource, network: NetworkIdentifier) -> None:
        if type(network) is not NetworkIdentifier:
            raise ValueError("network required")
        self._source = source
        self.network = network

    def _fetch[T](self, operation: str, path: str, normalize: Callable[[object], T]) -> Fetched[T]:
        fetch: HttpFetch = self._source.get(operation, path)
        return Fetched(
            normalize(fetch.value), fetch.started_at_ms, fetch.finished_at_ms, fetch.attempts
        )

    def chain_info(self) -> Fetched[ChainInfo]:
        return self._fetch("rest_chain_info", "/chain/info", normalize_chain_info)

    def node_info(self) -> Fetched[NodeInfo]:
        return self._fetch(
            "rest_node_info", "/node/info", lambda v: normalize_node_info(v, self.network)
        )

    def network_properties(self) -> Fetched[NetworkProperties]:
        return self._fetch(
            "rest_network_properties", "/network/properties", normalize_network_properties
        )

    def block(self, height: int) -> Fetched[RestBlock]:
        try:
            height = require_int(height, 1, 2**63 - 1)
        except ValueError:
            raise SourceError("invalid_range", Source.REST, "rest_block") from None
        return self._fetch(
            "rest_block", f"/blocks/{height}", lambda v: normalize_block(v, self.network, height)
        )

    def mosaic(self, mosaic_id: int) -> Fetched[MosaicDefinition]:
        """IDは16桁の大文字16進でパスに埋め込む（ユーザー入力URLは使わない）。"""
        try:
            mosaic_id = require_int(mosaic_id, 1, U64_MAX)
        except ValueError:
            raise SourceError("invalid_range", Source.REST, "rest_mosaic") from None
        return self._fetch(
            "rest_mosaic",
            f"/mosaics/{mosaic_id:016X}",
            lambda v: normalize_mosaic(v, mosaic_id),
        )

    def node_health(self) -> Fetched[NodeHealth]:
        return self._fetch("rest_node_health", "/node/health", normalize_health)

    def node_server(self) -> Fetched[ServerInfo]:
        return self._fetch("rest_node_server", "/node/server", normalize_server)


@contextmanager
def open_rest(
    network: NetworkIdentifier, origin: str, limits: AcquisitionLimits, budget: Budget
) -> Iterator[RestReader]:
    """管理者設定の固定originでRestReaderを開く（`require_chain_connection` 済みのorigin）。"""
    with new_http_client(limits) as client:
        yield RestReader(HttpJsonSource(client, origin, Source.REST, limits, budget), network)
