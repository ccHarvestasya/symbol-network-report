"""Nodewatch固定読み取りとノード観測の正規化（P02-03/P02-08、取得設計6.5〜6.8）。

各networkの固定originから `/api/symbol/nodes/api` と `/api/symbol/nodes/peer` を順次取得する。
二つの応答を同一瞬間の観測とみなさず、片方の失敗は他方の観測を妨げない。前回成功したscopeを
今回へ混ぜない。応答に世代識別・個別観測時刻がないため、世代との対応は未確認
（`generation_id=None`、`identity_status=unverified`）、元データの鮮度は不明とする。現在有効な
世代を暗黙に付与しない。返されたendpointへアクセスしない。
"""

import hashlib
import math
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ..core.identifiers import NetworkIdentifier, require_uuid
from ..core.numeric import HEIGHT_MAX, U32_MAX
from ..core.quality import (
    Acquisition,
    Completeness,
    Disposition,
    Finality,
    Freshness,
    IdentityStatus,
    Issue,
    Severity,
    Source,
)
from .errors import SourceError
from .fields import FieldError, FieldIssue, Fields
from .http import HttpJsonSource, new_http_client
from .json_values import hex32, json_bool, json_int, safe_text
from .runtime import AcquisitionLimits, Budget

NODEWATCH_ORIGINS = {
    NetworkIdentifier.MAINNET: "https://nodewatch.symbol.tools",
    NetworkIdentifier.TESTNET: "https://nodewatch.symbol.tools/testnet",
}
SCOPES = ("api", "peer")
_OPERATIONS = {"api": "nodewatch_api_nodes", "peer": "nodewatch_peer_nodes"}
_QUERY = {"only_ssl": "false", "limit": "0"}
ROLE_PEER = 1
ROLE_API = 2
ROLE_VOTING = 4
KNOWN_ROLE_BITS = ROLE_PEER | ROLE_API | ROLE_VOTING


@dataclass(frozen=True, slots=True)
class NodeRecord:
    """1観測レコード。`record_key` は元のJSON構造のdigest（重複判定の照合候補、生値は保持しない）。"""

    record_key: bytes
    main_public_key: bytes | None
    node_public_key: bytes | None
    endpoint: str | None
    version: str | None
    roles: int | None
    height: int | None
    finalized_height: int | None
    rest_version: str | None
    is_healthy: bool | None
    is_ssl_enabled: bool | None
    field_issues: tuple[FieldIssue, ...] = ()

    @property
    def unknown_role_bits(self) -> int | None:
        return None if self.roles is None else self.roles & ~KNOWN_ROLE_BITS


@dataclass(frozen=True, slots=True)
class NodeScopeSnapshot:
    """1 scopeの取得結果。失敗時は `records=()`・`error_code` を持ち、0件の正常応答と区別する。"""

    network: NetworkIdentifier
    scope: str
    acquisition: Acquisition
    started_at_ms: int
    finished_at_ms: int
    records: tuple[NodeRecord, ...] = ()
    received_count: int = 0
    invalid_count: int = 0
    duplicate_count: int = 0
    error_code: str | None = None
    date_ms: int | None = None
    last_modified_ms: int | None = None
    age_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class CombinedNode:
    record: NodeRecord
    scopes: frozenset[str]


@dataclass(frozen=True, slots=True)
class NodeObservationGroup:
    """同一収集グループの2 scopeと結合結果（取得設計6.5/6.7/6.8）。"""

    group_id: str
    network: NetworkIdentifier
    generation_id: bytes | None
    identity_status: IdentityStatus
    started_at_ms: int
    finished_at_ms: int
    scopes: tuple[NodeScopeSnapshot, ...]
    combined: tuple[CombinedNode, ...]
    combined_completeness: Completeness
    finality: Finality
    source_observed_at_ms: int | None
    source_freshness: Freshness
    issues: tuple[Issue, ...]


# ---- 構造digest -------------------------------------------------------------------------------


def _structure(value: object, out: bytearray) -> None:
    """型を区別しキー順を無視した構造の正準バイト列（配列順は維持）。"""
    if value is None:
        out += b"n"
    elif value is True:
        out += b"t"
    elif value is False:
        out += b"f"
    elif type(value) is int:
        text = str(value).encode()
        out += b"i" + struct.pack(">I", len(text)) + text
    elif type(value) is float:
        if not math.isfinite(value):
            raise ValueError("non-finite")
        out += b"d" + struct.pack(">d", value)
    elif type(value) is str:
        data = value.encode("utf-8", "surrogatepass")
        out += b"s" + struct.pack(">I", len(data)) + data
    elif type(value) is list:
        out += b"a" + struct.pack(">I", len(value))
        for item in value:
            _structure(item, out)
    elif type(value) is dict:
        out += b"o" + struct.pack(">I", len(value))
        for key in sorted(value):
            data = key.encode("utf-8", "surrogatepass")
            out += struct.pack(">I", len(data)) + data
            _structure(value[key], out)
    else:
        raise ValueError("unsupported json value")


def structure_bytes(value: object) -> bytes:
    out = bytearray()
    _structure(value, out)
    return bytes(out)


# ---- 行の正規化 -------------------------------------------------------------------------------


def _endpoint(value: object) -> str:
    text = safe_text(value)
    if any(char.isspace() for char in text):
        raise FieldError("invalid_range")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise FieldError("invalid_range") from None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or port == 0
    ):
        raise FieldError("invalid_range")
    return text


def normalize_node(value: dict[str, Any], key: bytes) -> NodeRecord:
    """1行を正規化する。不正なフィールドは理由付き `None`、他の有効なフィールドは保持する。"""
    fields = Fields(value)
    endpoint_raw = fields.raw("endpoint")
    if endpoint_raw == "":
        fields.note("endpoint", "field_missing")
        endpoint = None
    else:
        endpoint = fields.get("endpoint", _endpoint)
    height = fields.get("height", json_int(1, HEIGHT_MAX))
    finalized = fields.get("finalizedHeight", json_int(1, HEIGHT_MAX))
    if height is not None and finalized is not None and finalized > height:
        fields.note("finalizedHeight", "invalid_node_height")
        finalized = None
    roles = fields.get("roles", json_int(0, U32_MAX))
    if roles is not None and roles & ~KNOWN_ROLE_BITS:
        fields.note("roles", "unknown_role_bits")
    return NodeRecord(
        record_key=key,
        main_public_key=fields.get("mainPublicKey", hex32),
        node_public_key=fields.get("nodePublicKey", hex32),
        endpoint=endpoint,
        version=fields.get("version", safe_text),
        roles=roles,
        height=height,
        finalized_height=finalized,
        rest_version=fields.get("restVersion", safe_text),
        is_healthy=fields.get("isHealthy", json_bool),
        is_ssl_enabled=fields.get("isSslEnabled", json_bool),
        field_issues=tuple(fields.issues),
    )


def normalize_scope(value: object, row_limit: int) -> tuple[tuple[NodeRecord, ...], int, int, int]:
    """一覧を正規化する。戻り値は (重複除去済みレコード, 受信行数, 不正行数, scope内重複数)。

    非オブジェクト行は異常件数として数え、正常レコードに混ぜない。完全一致の重複だけを除く。
    """
    if type(value) is not list:
        raise FieldError("invalid_response")
    if len(value) > row_limit:
        raise FieldError("row_limit_exceeded")
    records: list[NodeRecord] = []
    seen: dict[bytes, bytes] = {}
    invalid = 0
    duplicates = 0
    for row in value:
        if type(row) is not dict:
            invalid += 1
            continue
        try:
            raw = structure_bytes(row)
        except ValueError, RecursionError:
            invalid += 1
            continue
        key = hashlib.sha256(raw).digest()
        if key in seen:
            if seen[key] != raw:
                raise FieldError("duplicate_record")  # digest衝突は観測として採用しない
            duplicates += 1
            continue
        seen[key] = raw
        records.append(normalize_node(row, key))
    return tuple(records), len(value), invalid, duplicates


def combine_scopes(snapshots: tuple[NodeScopeSnapshot, ...]) -> tuple[CombinedNode, ...]:
    """同一グループ内で完全一致するレコードを1件とし、由来scopeを保持する。"""
    combined: dict[bytes, tuple[NodeRecord, set[str]]] = {}
    for snapshot in snapshots:
        if snapshot.acquisition is not Acquisition.ACQUIRED:
            continue
        for record in snapshot.records:
            entry = combined.setdefault(record.record_key, (record, set()))
            entry[1].add(snapshot.scope)
    return tuple(CombinedNode(record, frozenset(scopes)) for record, scopes in combined.values())


class NodewatchReader:
    """networkのNodewatch固定操作。"""

    def __init__(
        self, source: HttpJsonSource, network: NetworkIdentifier, limits: AcquisitionLimits
    ) -> None:
        if type(network) is not NetworkIdentifier:
            raise ValueError("network required")
        self._source = source
        self._limits = limits
        self.network = network

    def scope(self, scope: str) -> NodeScopeSnapshot:
        if scope not in SCOPES:
            raise ValueError("unsupported scope")
        operation = _OPERATIONS[scope]
        clock = self._source.clock
        started = clock.utc_ms()
        try:
            fetch = self._source.get(operation, f"/api/symbol/nodes/{scope}", dict(_QUERY))
            records, received, invalid, duplicates = normalize_scope(
                fetch.value, self._limits.nodewatch_row_limit
            )
        except SourceError as error:
            return NodeScopeSnapshot(
                self.network,
                scope,
                Acquisition.FAILED,
                started,
                clock.utc_ms(),
                error_code=error.code,
            )
        except FieldError as error:
            return NodeScopeSnapshot(
                self.network,
                scope,
                Acquisition.FAILED,
                started,
                clock.utc_ms(),
                error_code=error.code,
            )
        return NodeScopeSnapshot(
            self.network,
            scope,
            Acquisition.ACQUIRED,
            fetch.started_at_ms,
            fetch.finished_at_ms,
            records,
            received,
            invalid,
            duplicates,
            date_ms=fetch.date_ms,
            last_modified_ms=fetch.last_modified_ms,
            age_seconds=fetch.age_seconds,
        )

    def observe(self, group_id: str) -> NodeObservationGroup:
        """api・peerを順次取得し、観測グループを作る。"""
        require_uuid(group_id)
        snapshots = tuple(self.scope(scope) for scope in SCOPES)
        return build_group(group_id, self.network, snapshots)


def build_group(
    group_id: str, network: NetworkIdentifier, snapshots: tuple[NodeScopeSnapshot, ...]
) -> NodeObservationGroup:
    issues: list[Issue] = [
        Issue(
            code,
            Severity.DIAGNOSTIC,
            Disposition.CONTINUE,
            source=Source.NODEWATCH,
            operation="node_observation",
            network=network,
            scope="combined",
        )
        for code in (
            "chain_identity_unverified",
            "source_observation_time_unknown",
            "source_freshness_unknown",
            "coverage_unverified",
        )
    ]
    acquired = [s for s in snapshots if s.acquisition is Acquisition.ACQUIRED]
    for snapshot in snapshots:
        if snapshot.acquisition is not Acquisition.ACQUIRED:
            assert snapshot.error_code is not None
            issues.append(
                Issue(
                    snapshot.error_code,
                    Severity.WARNING,
                    Disposition.CONTINUE,
                    source=Source.NODEWATCH,
                    operation=_OPERATIONS[snapshot.scope],
                    network=network,
                    scope=snapshot.scope,
                )
            )
            issues.append(
                Issue(
                    "scope_missing",
                    Severity.WARNING,
                    Disposition.CONTINUE,
                    source=Source.NODEWATCH,
                    operation="node_observation",
                    network=network,
                    scope="combined",
                )
            )
            continue
        if snapshot.invalid_count:
            issues.append(
                Issue(
                    "invalid_structure",
                    Severity.WARNING,
                    Disposition.CONTINUE,
                    source=Source.NODEWATCH,
                    operation=_OPERATIONS[snapshot.scope],
                    network=network,
                    scope=snapshot.scope,
                    affected_count=snapshot.invalid_count,
                )
            )
        if snapshot.duplicate_count:
            issues.append(
                Issue(
                    "duplicate_record",
                    Severity.DIAGNOSTIC,
                    Disposition.CONTINUE,
                    source=Source.NODEWATCH,
                    operation=_OPERATIONS[snapshot.scope],
                    network=network,
                    scope=snapshot.scope,
                    affected_count=snapshot.duplicate_count,
                )
            )
        unknown_roles = sum(1 for r in snapshot.records if r.unknown_role_bits)
        if unknown_roles:
            issues.append(
                Issue(
                    "unknown_role_bits",
                    Severity.DIAGNOSTIC,
                    Disposition.CONTINUE,
                    source=Source.NODEWATCH,
                    operation=_OPERATIONS[snapshot.scope],
                    network=network,
                    scope=snapshot.scope,
                    affected_count=unknown_roles,
                )
            )
    if len(acquired) == len(snapshots):
        # 網羅性・元データ鮮度が不明なため完全にはしない（取得設計7.2）。
        completeness = Completeness.UNVERIFIED
    elif acquired:
        completeness = Completeness.PARTIAL
    else:
        completeness = Completeness.GAP
    return NodeObservationGroup(
        group_id=group_id,
        network=network,
        generation_id=None,
        identity_status=IdentityStatus.UNVERIFIED,
        started_at_ms=min(s.started_at_ms for s in snapshots),
        finished_at_ms=max(s.finished_at_ms for s in snapshots),
        scopes=snapshots,
        combined=combine_scopes(snapshots),
        combined_completeness=completeness,
        finality=Finality.NOT_APPLICABLE,
        source_observed_at_ms=None,
        source_freshness=Freshness.UNKNOWN,
        issues=tuple(issues),
    )


@contextmanager
def open_nodewatch(
    network: NetworkIdentifier, limits: AcquisitionLimits, budget: Budget
) -> Iterator[NodewatchReader]:
    """固定originでNodewatchReaderを開く。接続先は設定から受け付けない。"""
    with new_http_client(limits) as client:
        source = HttpJsonSource(
            client, NODEWATCH_ORIGINS[network], Source.NODEWATCH, limits, budget
        )
        yield NodewatchReader(source, network, limits)
