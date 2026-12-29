"""チェーン世代の識別と世代別設定の取得（P02-04、取得設計3.1/3.2/6.3/6.3.1/7.7、保存設計3.1）。

世代IDは `core.identifiers` の契約（network＋nemesis hash）だけで作る。収集開始ごとにREST
`/node/info` のnetwork・seed、REST/MongoDBの高1のnetwork・hashを登録世代と照合する。根拠欠損は保留、
矛盾は当該networkの停止とし、区別して返す。登録・切替は管理者が行い、ここでは候補を示すだけとする。

設定は登録世代への帰属が確認できる場合だけ候補を作る。項目ごとに値・理由・確認根拠を持ち、不明な項目を
0・false・既定値で代替しない。適用高の根拠がない現在値を過去へ適用しない（適用範囲はNULLのまま）。
保存・採用範囲・設定版の付番はPhase 03/07（保存設計3.1、運用設計4.3）が行う。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ..core.identifiers import ChainIdentity, NetworkIdentifier
from ..core.quality import Acquisition, Disposition, IdentityStatus, Issue, Severity, Source
from .blocks import BlockIdentity, normalize_identity
from .errors import SourceError
from .fields import FieldIssue
from .rest import (
    NETWORK_NAMES,
    Fetched,
    MosaicDefinition,
    NetworkProperties,
    NodeInfo,
    RestBlock,
    ServerInfo,
)

SETTINGS_REFRESH_PERIOD_MS = 24 * 60 * 60 * 1000

# 世代別設定の項目（保存設計3.1 chain_settings の値列と同名）。
SETTING_ITEMS = (
    "epoch_adjustment_seconds",
    "currency_mosaic_id",
    "currency_divisibility",
    "currency_start_height",
    "currency_duration",
    "enable_verifiable_receipts",
    "block_generation_target_seconds",
    "max_transactions_per_block",
    "protocol_version",
)
_PROPERTY_ITEMS = {
    "network.epochAdjustment": "epoch_adjustment_seconds",
    "chain.currencyMosaicId": "currency_mosaic_id",
    "chain.enableVerifiableReceipts": "enable_verifiable_receipts",
    "chain.blockGenerationTargetTime": "block_generation_target_seconds",
    "chain.maxTransactionsPerBlock": "max_transactions_per_block",
}
_MOSAIC_ITEMS = {
    "mosaic.divisibility": "currency_divisibility",
    "mosaic.startHeight": "currency_start_height",
    "mosaic.duration": "currency_duration",
}

_ITEM_FIELDS = {
    **{name: path for path, name in _PROPERTY_ITEMS.items()},
    **{name: path for path, name in _MOSAIC_ITEMS.items()},
    "protocol_version": "version",
}

# 設定再取得の理由（取得設計6.3.1）。
REFRESH_INITIAL = "initial"
REFRESH_PERIODIC = "periodic"
REFRESH_CATAPULT_VERSION = "catapult_version_changed"
REFRESH_REST_VERSION = "rest_version_changed"
REFRESH_CONNECTION = "connection_changed"
REFRESH_EXPLICIT = "explicit_request"
REFRESH_CONTRADICTION = "contradiction"

type Evidence[T] = T | SourceError | None


@dataclass(frozen=True, slots=True)
class IdentityCheck:
    """収集開始時の世代照合結果。

    `identity` は照合済み登録世代（`verified` のときだけ）。`candidate` は根拠が揃い矛盾のない観測上の
    世代（未登録時の登録候補。登録は管理者）。`disposition` は continue/defer/stop_network。
    """

    network: NetworkIdentifier
    status: IdentityStatus
    disposition: Disposition
    identity: ChainIdentity | None
    candidate: ChainIdentity | None
    catapult_version: int | None
    issues: tuple[Issue, ...]

    @property
    def generation_id(self) -> bytes | None:
        return None if self.identity is None else self.identity.generation_id


def _issue(
    code: str,
    network: NetworkIdentifier,
    *,
    disposition: Disposition,
    source: Source | None = None,
    operation: str = "identity",
    field: str | None = None,
    generation_id: bytes | None = None,
) -> Issue:
    severity = Severity.ERROR if disposition is Disposition.STOP_NETWORK else Severity.WARNING
    return Issue(
        code,
        severity,
        disposition,
        source=source,
        operation=operation,
        network=network,
        generation_id=generation_id,
        field=field,
    )


def nemesis_from_mongo(
    rows: Evidence[list[dict[str, object]]], network: NetworkIdentifier
) -> Evidence[BlockIdentity]:
    """MongoDB高1の識別projectionを1件に確定する。欠損・重複は `SourceError`。"""
    if rows is None or isinstance(rows, SourceError):
        return rows
    if not rows:
        return SourceError("block_missing", Source.MONGO, "mongo_block_identity")
    if len(rows) != 1:
        return SourceError("duplicate_record", Source.MONGO, "mongo_block_identity")
    identity, issues = normalize_identity(rows[0], network)
    if identity is None:
        code = next((i.code for i in issues), "invalid_structure")
        field = next((i.field for i in issues), None)
        return SourceError(code, Source.MONGO, "mongo_block_identity", field=field)
    if identity.height != 1:
        return SourceError("invalid_response", Source.MONGO, "mongo_block_identity")
    return identity


def check_identity(
    network: NetworkIdentifier,
    registered: ChainIdentity | None,
    node_info: Evidence[NodeInfo],
    rest_nemesis: Evidence[RestBlock],
    mongo_nemesis: Evidence[BlockIdentity],
    *,
    independent_seed: bytes | None = None,
) -> IdentityCheck:
    """REST・MongoDBの識別根拠を登録世代と照合する（取得設計3.2の手順1）。"""
    if registered is not None and registered.network is not network:
        raise ValueError("registered generation belongs to another network")
    issues: list[Issue] = []
    mismatch = False
    missing = False
    gen = None if registered is None else registered.generation_id

    def stop(code: str, source: Source | None, field: str | None = None) -> None:
        nonlocal mismatch
        mismatch = True
        issues.append(
            _issue(
                code,
                network,
                disposition=Disposition.STOP_NETWORK,
                source=source,
                field=field,
                generation_id=gen,
            )
        )

    def evidence_failed(error: SourceError | None) -> None:
        nonlocal missing
        if error is not None and error.code == "network_mismatch":
            stop("network_mismatch", error.source, error.field)
            return
        missing = True
        issues.append(
            _issue(
                "identity_evidence_missing",
                network,
                disposition=Disposition.DEFER,
                source=None if error is None else error.source,
                operation="identity" if error is None else error.operation,
                generation_id=gen,
            )
        )

    seed = None
    version = None
    if isinstance(node_info, NodeInfo):
        seed = node_info.generation_hash_seed
        version = node_info.catapult_version
    else:
        evidence_failed(node_info)
    hashes: dict[Source, bytes] = {}
    if isinstance(rest_nemesis, RestBlock):
        if rest_nemesis.height != 1:
            evidence_failed(None)
        else:
            hashes[Source.REST] = rest_nemesis.block_hash
    else:
        evidence_failed(rest_nemesis)
    if isinstance(mongo_nemesis, BlockIdentity):
        hashes[Source.MONGO] = mongo_nemesis.block_hash
    else:
        evidence_failed(mongo_nemesis)

    if len(set(hashes.values())) > 1:
        stop("generation_mismatch", Source.MONGO, "meta.hash")
    if registered is not None:
        for source, block_hash in hashes.items():
            if block_hash != registered.nemesis_hash:
                stop("generation_mismatch", source, "meta.hash")
                break
        if seed is not None and seed != registered.generation_hash_seed:
            stop("seed_mismatch", Source.REST, "networkGenerationHashSeed")
    if independent_seed is not None and seed is not None and independent_seed != seed:
        stop("seed_mismatch", Source.REST, "networkGenerationHashSeed")

    candidate = None
    if not mismatch and not missing and seed is not None and hashes:
        candidate = ChainIdentity.create(network, next(iter(hashes.values())), seed)
    if mismatch:
        status, disposition = IdentityStatus.MISMATCH, Disposition.STOP_NETWORK
    elif missing:
        status, disposition = IdentityStatus.UNVERIFIED, Disposition.DEFER
    elif registered is None:
        status, disposition = IdentityStatus.UNREGISTERED, Disposition.DEFER
        issues.append(_issue("chain_identity_unverified", network, disposition=Disposition.DEFER))
    else:
        status, disposition = IdentityStatus.VERIFIED, Disposition.CONTINUE
    return IdentityCheck(
        network=network,
        status=status,
        disposition=disposition,
        identity=registered if status is IdentityStatus.VERIFIED else None,
        candidate=candidate,
        catapult_version=version,
        issues=tuple(issues),
    )


# ---- 世代別設定 -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SettingsCandidate:
    """登録世代に帰属を確認した設定候補（保存設計3.1 chain_settings の候補版）。

    `values` の `None` は値不明で、理由を `item_codes` に持つ。`evidence` は項目ごとの確認元操作。
    適用開始・終了高は根拠がない限り `None`（現在値を過去へ適用しない）。
    """

    generation_id: bytes
    network: NetworkIdentifier
    observed_at_ms: int
    values: Mapping[str, int | bool | str | None]
    item_codes: Mapping[str, tuple[str, ...]]
    evidence: Mapping[str, str]
    effective_from_height: int | None = None
    effective_to_height_exclusive: int | None = None

    def value(self, name: str) -> int | bool | str | None:
        return self.values[name]

    def known_evidence(self) -> dict[str, str | None]:
        """値が既知の項目の確認根拠（未取得の項目の根拠は、設定版の同一性に含めない）。"""
        return {
            name: self.evidence.get(name)
            for name, value in self.values.items()
            if value is not None
        }

    def same_content(self, other: SettingsCandidate) -> bool:
        """正規化した設定内容と根拠が同一か（同一なら設定版を増やさない）。"""
        return (
            self.generation_id == other.generation_id
            and dict(self.values) == dict(other.values)
            and self.known_evidence() == other.known_evidence()
            and self.effective_from_height == other.effective_from_height
            and self.effective_to_height_exclusive == other.effective_to_height_exclusive
        )


@dataclass(frozen=True, slots=True)
class SettingsCheck:
    """設定確認1回の結果（保存設計3.1 settings_checks 相当）。候補がなければ理由を持つ。"""

    network: NetworkIdentifier
    generation_id: bytes | None
    attempted_at_ms: int
    finished_at_ms: int
    acquisition: Acquisition
    identity_status: IdentityStatus
    candidate: SettingsCandidate | None
    issues: tuple[Issue, ...]
    rest_version: str | None = None
    succeeded: bool = False


def _item_issue(code: str, network: NetworkIdentifier, gen: bytes, field: str | None) -> Issue:
    return Issue(
        code,
        Severity.WARNING,
        Disposition.CONTINUE,
        source=Source.REST,
        operation="settings",
        network=network,
        generation_id=gen,
        field=field,
    )


def build_settings(
    identity: IdentityCheck,
    properties: Evidence[Fetched[NetworkProperties]],
    *,
    mosaic: Evidence[Fetched[MosaicDefinition]] = None,
    server: Evidence[Fetched[ServerInfo]] = None,
    attempted_at_ms: int,
    finished_at_ms: int,
) -> SettingsCheck:
    """`/network/properties`（と必要時の通貨定義）から設定候補を作る（取得設計6.3/6.3.1）。

    世代照合が `verified` でない、またはプロパティの識別情報が欠損・矛盾する場合は候補を作らない。
    """
    network = identity.network
    issues: list[Issue] = []
    rest_version = server.value.rest_version if isinstance(server, Fetched) else None
    gen = identity.generation_id
    if identity.status is not IdentityStatus.VERIFIED or identity.identity is None or gen is None:
        issues.append(
            _issue(
                "chain_identity_unverified",
                network,
                disposition=Disposition.DEFER,
                operation="settings",
            )
        )
        return SettingsCheck(
            network,
            None,
            attempted_at_ms,
            finished_at_ms,
            Acquisition.NOT_ACQUIRED,
            identity.status,
            None,
            tuple(issues),
            rest_version,
        )
    if not isinstance(properties, Fetched):
        code = "deferred" if properties is None else properties.code
        issues.append(_item_issue(code, network, gen, None))
        return SettingsCheck(
            network,
            gen,
            attempted_at_ms,
            finished_at_ms,
            Acquisition.FAILED,
            IdentityStatus.VERIFIED,
            None,
            tuple(issues),
            rest_version,
        )
    props = properties.value
    status = IdentityStatus.VERIFIED
    if props.network_name is None or props.generation_hash_seed is None:
        issues.append(
            _issue(
                "identity_evidence_missing",
                network,
                disposition=Disposition.DEFER,
                source=Source.REST,
                operation="settings",
                generation_id=gen,
            )
        )
        status = IdentityStatus.UNVERIFIED
    else:
        if props.network_name != NETWORK_NAMES[network]:
            issues.append(
                _issue(
                    "network_mismatch",
                    network,
                    disposition=Disposition.STOP_NETWORK,
                    source=Source.REST,
                    operation="settings",
                    field="network.identifier",
                    generation_id=gen,
                )
            )
            status = IdentityStatus.MISMATCH
        if props.generation_hash_seed != identity.identity.generation_hash_seed:
            issues.append(
                _issue(
                    "seed_mismatch",
                    network,
                    disposition=Disposition.STOP_NETWORK,
                    source=Source.REST,
                    operation="settings",
                    field="network.generationHashSeed",
                    generation_id=gen,
                )
            )
            status = IdentityStatus.MISMATCH
    if status is not IdentityStatus.VERIFIED:
        return SettingsCheck(
            network,
            gen,
            attempted_at_ms,
            finished_at_ms,
            Acquisition.ACQUIRED,
            status,
            None,
            tuple(issues),
            rest_version,
        )

    values: dict[str, int | bool | str | None] = dict.fromkeys(SETTING_ITEMS)
    codes: dict[str, list[str]] = {name: [] for name in SETTING_ITEMS}
    evidence: dict[str, str] = {}
    values["epoch_adjustment_seconds"] = props.epoch_adjustment_seconds
    values["currency_mosaic_id"] = props.currency_mosaic_id
    values["enable_verifiable_receipts"] = props.enable_verifiable_receipts
    values["block_generation_target_seconds"] = props.block_generation_target_seconds
    values["max_transactions_per_block"] = props.max_transactions_per_block
    for name in _PROPERTY_ITEMS.values():
        evidence[name] = "rest_network_properties"
    _record_field_issues(props.field_issues, _PROPERTY_ITEMS, codes)
    if identity.catapult_version is not None:
        values["protocol_version"] = ".".join(
            str(b) for b in identity.catapult_version.to_bytes(4, "big")
        )
        evidence["protocol_version"] = "rest_node_info"
    else:
        codes["protocol_version"].append("identity_evidence_missing")

    currency = props.currency_mosaic_id
    if isinstance(mosaic, Fetched):
        definition = mosaic.value
        if currency is None or definition.requested_id != currency or not definition.id_matches:
            for name in _MOSAIC_ITEMS.values():
                codes[name].append("settings_mismatch")
        else:
            values["currency_divisibility"] = definition.divisibility
            values["currency_start_height"] = definition.start_height
            values["currency_duration"] = definition.duration
            for name in _MOSAIC_ITEMS.values():
                evidence[name] = "rest_mosaic"
            _record_field_issues(definition.field_issues, _MOSAIC_ITEMS, codes)
    else:
        reason = "deferred" if mosaic is None else mosaic.code
        for name in _MOSAIC_ITEMS.values():
            codes[name].append(reason)

    for name, reasons in codes.items():
        for code in dict.fromkeys(reasons):
            issues.append(_item_issue(code, network, gen, _ITEM_FIELDS[name]))
    candidate = SettingsCandidate(
        generation_id=gen,
        network=network,
        observed_at_ms=properties.finished_at_ms,
        values=MappingProxyType(values),
        item_codes=MappingProxyType({k: tuple(dict.fromkeys(v)) for k, v in codes.items() if v}),
        evidence=MappingProxyType(evidence),
    )
    required = ("epoch_adjustment_seconds", "currency_mosaic_id", "protocol_version")
    succeeded = all(values[name] is not None for name in required)
    return SettingsCheck(
        network,
        gen,
        attempted_at_ms,
        finished_at_ms,
        Acquisition.ACQUIRED,
        IdentityStatus.VERIFIED,
        candidate,
        tuple(issues),
        rest_version,
        succeeded,
    )


def _record_field_issues(
    issues: tuple[FieldIssue, ...], mapping: Mapping[str, str], codes: dict[str, list[str]]
) -> None:
    for issue in issues:
        name = mapping.get(issue.field)
        if name is not None:
            codes[name].append(issue.code)


@dataclass(frozen=True, slots=True)
class SettingsComparison:
    """保存済み確認設定と新しい候補の項目別比較。変更は新設定版候補であり自動採用しない。"""

    changed: tuple[str, ...]
    unconfirmed: tuple[str, ...]
    newly_known: tuple[str, ...]

    @property
    def same(self) -> bool:
        return not self.changed and not self.newly_known


def compare_settings(stored: SettingsCandidate, candidate: SettingsCandidate) -> SettingsComparison:
    """項目ごとに比較する。候補で不明な項目は旧項目を無効化しない（`unconfirmed`）。"""
    if stored.generation_id != candidate.generation_id:
        raise ValueError("different generation")
    changed, unconfirmed, newly = [], [], []
    for name in SETTING_ITEMS:
        old, new = stored.values.get(name), candidate.values.get(name)
        if new is None:
            if old is not None:
                unconfirmed.append(name)
        elif old is None:
            newly.append(name)
        elif old != new or type(old) is not type(new):
            changed.append(name)
    return SettingsComparison(tuple(changed), tuple(unconfirmed), tuple(newly))


@dataclass(frozen=True, slots=True)
class SettingsRefreshState:
    """設定再確認の判定入力（取得設計6.3.1）。保存はPhase 03/07。"""

    has_confirmed_settings: bool
    last_success_at_ms: int | None
    last_catapult_version: int | None = None
    last_rest_version: str | None = None
    connection_changed: bool = False
    explicit_request: bool = False
    contradiction: bool = False
    has_currency_definition: bool = False
    currency_evidence_insufficient: bool = False


def settings_refresh_reasons(
    state: SettingsRefreshState,
    now_ms: int,
    *,
    catapult_version: int | None,
    rest_version: str | None = None,
    period_ms: int = SETTINGS_REFRESH_PERIOD_MS,
) -> tuple[str, ...]:
    """`/network/properties`・`/node/server` の再取得理由。空なら保存済み設定を使う。"""
    reasons: list[str] = []
    if not state.has_confirmed_settings or state.last_success_at_ms is None:
        reasons.append(REFRESH_INITIAL)
    elif now_ms - state.last_success_at_ms >= period_ms:
        reasons.append(REFRESH_PERIODIC)
    if (
        catapult_version is not None
        and state.last_catapult_version is not None
        and catapult_version != state.last_catapult_version
    ):
        reasons.append(REFRESH_CATAPULT_VERSION)
    if (
        rest_version is not None
        and state.last_rest_version is not None
        and rest_version != state.last_rest_version
    ):
        reasons.append(REFRESH_REST_VERSION)
    if state.connection_changed:
        reasons.append(REFRESH_CONNECTION)
    if state.explicit_request:
        reasons.append(REFRESH_EXPLICIT)
    if state.contradiction:
        reasons.append(REFRESH_CONTRADICTION)
    return tuple(reasons)


def mosaic_refresh_needed(state: SettingsRefreshState, currency_changed: bool) -> bool:
    """`/mosaics/{id}` は初回・通貨設定変更・根拠不足時だけ取得する。"""
    return (
        not state.has_currency_definition
        or currency_changed
        or state.currency_evidence_insufficient
    )
