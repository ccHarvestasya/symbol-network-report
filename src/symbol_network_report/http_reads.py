"""Fixed HTTP reads; production factories remain blocked by candidate profiles."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from time import monotonic
from typing import Literal

import httpx

from symbol_network_report.config import NetworkConfig, _rest
from symbol_network_report.models import (
    MAINNET,
    TESTNET,
    ChainInfo,
    FeeMultiplierObservation,
    NetworkProperties,
    NodeHealth,
    NodeSnapshot,
    RestBlockIdentity,
    RestNodeIdentity,
)
from symbol_network_report.nodewatch_normalization import normalize_node_snapshot
from symbol_network_report.profiles import require_runtime_profile
from symbol_network_report.rest_normalization import (
    normalize_block_identity,
    normalize_chain_info,
    normalize_fee_multipliers,
    normalize_health,
    normalize_network_properties,
    normalize_node_info,
    normalize_server_version,
)

_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_RESPONSE_BUDGET_SECONDS = 30
_READ_SECONDS = 15.0
_CONNECT_SECONDS = 5.0
_MAX_HEIGHT = (1 << 63) - 1

type FailureKind = Literal["unavailable", "missing", "budget", "invalid"]

_TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


class HttpReadError(RuntimeError):
    """Sanitized acquisition failure; never contains raw response or URL."""

    def __init__(self, kind: FailureKind, reason: str, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.kind = kind
        self.retry_after = retry_after


def _status_error(response: httpx.Response) -> HttpReadError:
    status = response.status_code
    if status in _TRANSIENT_STATUS:
        delay = response.headers.get("retry-after", "")
        seconds = int(delay) if delay.isascii() and delay.isdecimal() and len(delay) < 7 else None
        return HttpReadError("unavailable", "unexpected HTTP status", seconds)
    return HttpReadError("missing" if status == 404 else "invalid", "unexpected HTTP status")


def _network(config: NetworkConfig) -> int:
    if config.enabled is not True:
        raise HttpReadError("invalid", "network disabled")
    if config.network == "mainnet":
        return MAINNET
    if config.network == "testnet":
        return TESTNET
    raise HttpReadError("invalid", "unsupported network")


def _rest_origin(config: NetworkConfig) -> str:
    rest = _rest({"host": config.rest.host, "port": config.rest.port, "tls": config.rest.tls})
    host = f"[{rest.host}]" if ":" in rest.host else rest.host
    scheme = "https" if rest.tls else "http"
    return f"{scheme}://{host}:{rest.port}"


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise ValueError("invalid JSON constant")


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(_READ_SECONDS, connect=_CONNECT_SECONDS, pool=_CONNECT_SECONDS),
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
        verify=True,
        trust_env=False,
        follow_redirects=False,
        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
    )


class _JsonReader:
    """Private transport boundary; only the typed readers select operations."""

    def __init__(
        self,
        client: httpx.Client,
        origin: str,
        *,
        max_bytes: int = _MAX_RESPONSE_BYTES,
        remaining: Callable[[], float] | None = None,
    ) -> None:
        self._client = client
        self._origin = origin
        self._max_bytes = max_bytes
        self._remaining = remaining

    def _get(self, path: str, *, params: dict[str, str] | None = None) -> object:
        budget: float = _RESPONSE_BUDGET_SECONDS
        if self._remaining is not None:
            budget = min(budget, self._remaining())
            if budget <= 0:
                raise HttpReadError("budget", "run budget exhausted")
        deadline = monotonic() + budget
        try:
            with self._client.stream(
                "GET",
                self._origin + path,
                params=params,
                follow_redirects=False,
                timeout=httpx.Timeout(
                    min(_READ_SECONDS, budget),
                    connect=min(_CONNECT_SECONDS, budget),
                    pool=min(_CONNECT_SECONDS, budget),
                ),
            ) as response:
                if response.status_code != 200:
                    raise _status_error(response)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise HttpReadError("invalid", "unsupported content encoding")
                media = response.headers.get("content-type", "").split(";", 1)[0].strip()
                if media.lower() != "application/json":
                    raise HttpReadError("invalid", "unexpected HTTP media type")
                length = response.headers.get("content-length")
                if length is not None:
                    if not length.isascii() or not length.isdecimal() or len(length) > 20:
                        raise HttpReadError("invalid", "invalid content length")
                    if int(length) > self._max_bytes:
                        raise HttpReadError("invalid", "HTTP response exceeds byte limit")
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if monotonic() > deadline:
                        raise HttpReadError("unavailable", "HTTP response budget exceeded")
                    if len(body) + len(chunk) > self._max_bytes:
                        raise HttpReadError("invalid", "HTTP response exceeds byte limit")
                    body.extend(chunk)
                if monotonic() > deadline:
                    raise HttpReadError("unavailable", "HTTP response budget exceeded")
        except httpx.HTTPError:
            raise HttpReadError("unavailable", "HTTP transport failure") from None
        try:
            return json.loads(
                body.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_invalid_constant,
            )
        except ValueError, RecursionError:
            raise HttpReadError("invalid", "invalid JSON response") from None


class _RestReader:
    def __init__(self, reader: _JsonReader, network: int) -> None:
        self._reader = reader
        self._network = network

    def chain_info(self) -> ChainInfo:
        return normalize_chain_info(self._reader._get("/chain/info"))

    def node_info(self) -> RestNodeIdentity:
        return normalize_node_info(self._reader._get("/node/info"), expected_network=self._network)

    def block_identity(self, height: int) -> RestBlockIdentity:
        if type(height) is not int or not 1 <= height <= _MAX_HEIGHT:
            raise HttpReadError("invalid", "invalid block height")
        return normalize_block_identity(
            self._reader._get(f"/blocks/{height}"),
            expected_network=self._network,
            expected_height=height,
        )

    def network_properties(self) -> NetworkProperties:
        return normalize_network_properties(
            self._reader._get("/network/properties"), expected_network=self._network
        )

    def server_version(self) -> str:
        return normalize_server_version(self._reader._get("/node/server"))

    def health(self) -> NodeHealth:
        return normalize_health(self._reader._get("/node/health"))

    def fee_multipliers(self) -> FeeMultiplierObservation:
        return normalize_fee_multipliers(self._reader._get("/network/fees/transaction"))


class _NodeWatchReader:
    def __init__(self, reader: _JsonReader, network: int) -> None:
        self._reader = reader
        self._network = network

    def _snapshot(self, scope: Literal["api", "peer"]) -> NodeSnapshot:
        if scope not in ("api", "peer"):
            raise HttpReadError("invalid", "unsupported observation scope")
        raw = self._reader._get(
            f"/api/symbol/nodes/{scope}", params={"only_ssl": "false", "limit": "0"}
        )
        return normalize_node_snapshot(
            raw, expected_network=self._network, scope=scope, retrieved_at=datetime.now(UTC)
        )

    def api_nodes(self) -> NodeSnapshot:
        return self._snapshot("api")

    def peer_nodes(self) -> NodeSnapshot:
        return self._snapshot("peer")


@contextmanager
def open_rest(
    config: NetworkConfig,
    *,
    profile_id: str,
    versions: tuple[str, ...],
    remaining: Callable[[], float] | None = None,
) -> Iterator[_RestReader]:
    network = _network(config)
    origin = _rest_origin(config)
    require_runtime_profile(profile_id, "symbol-rest", versions)
    with _client() as client:
        yield _RestReader(_JsonReader(client, origin, remaining=remaining), network)


@contextmanager
def open_nodewatch(
    config: NetworkConfig, *, profile_id: str, versions: tuple[str, ...]
) -> Iterator[_NodeWatchReader]:
    network = _network(config)
    require_runtime_profile(profile_id, "nodewatch", versions)
    origin = "https://nodewatch.symbol.tools"
    if network == TESTNET:
        origin += "/testnet"
    with _client() as client:
        yield _NodeWatchReader(_JsonReader(client, origin), network)
