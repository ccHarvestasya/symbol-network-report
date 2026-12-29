"""世代・設定版・設定適用範囲・設定確認履歴・実行境界の保存（P03-01、保存設計3.1/6.1）。

すべての関数は呼出側の書込みトランザクション（`write_transaction`）内で使う。登録世代は不変で、
世代の切替は現行ポインタの変更だけ（管理操作、P07）。設定値・適用根拠の変更は新しい設定版とし、
同じ内容・根拠なら版を増やさない。現在の設定を過去の高さへ自動適用しない。
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from ..acquisition.acquire import RunContext
from ..acquisition.identity import SETTING_ITEMS, SettingsCandidate, SettingsCheck
from ..core.canonical import domain_digest
from ..core.identifiers import (
    ChainIdentity,
    NetworkIdentifier,
    require_hash,
    require_uuid,
)
from ..core.numeric import HEIGHT_MAX, require_int
from ..core.quality import Acquisition
from .codec import dump_json, load_json, u64_text, u64_value
from .errors import AdoptionConflict

TRIGGER_KINDS = frozenset({"scheduled", "manual", "refetch", "reaggregate", "test"})
RUN_STATES = frozenset({"running", "succeeded", "partial", "failed", "interrupted"})
_U64_ITEMS = frozenset({"currency_mosaic_id", "currency_duration"})
_BOOL_ITEMS = frozenset({"enable_verifiable_receipts"})


def _require_writer(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        raise RuntimeError("write transaction required")


# ---- network・実行境界 -------------------------------------------------------------------------


def ensure_network(connection: sqlite3.Connection, network: NetworkIdentifier, now_ms: int) -> None:
    _require_writer(connection)
    connection.execute(
        "INSERT INTO networks (network_identifier, active_generation_id, updated_at_ms) "
        "VALUES (?, NULL, ?) ON CONFLICT (network_identifier) DO NOTHING",
        (network.value, require_int(now_ms, 0)),
    )


def begin_run(
    connection: sqlite3.Connection,
    run_id: str,
    trigger_kind: str,
    started_at_ms: int,
    config_digest: bytes,
    scheduled_slot_ms: int | None = None,
) -> None:
    """実行開始を記録する（保存設計6.2手順1の短いトランザクション）。"""
    _require_writer(connection)
    if trigger_kind not in TRIGGER_KINDS:
        raise ValueError("unknown trigger kind")
    connection.execute(
        "INSERT INTO collection_runs (run_id, trigger_kind, scheduled_slot_ms, started_at_ms, "
        "finished_at_ms, state, reason, config_digest) VALUES (?, ?, ?, ?, NULL, 'running', NULL, ?)",
        (
            require_uuid(run_id),
            trigger_kind,
            scheduled_slot_ms,
            require_int(started_at_ms, 0),
            require_hash(config_digest),
        ),
    )


def finish_run(
    connection: sqlite3.Connection,
    run_id: str,
    state: str,
    finished_at_ms: int,
    reason: str | None = None,
) -> None:
    _require_writer(connection)
    if state not in RUN_STATES - {"running"}:
        raise ValueError("invalid final run state")
    updated = connection.execute(
        "UPDATE collection_runs SET state = ?, finished_at_ms = ?, reason = ? "
        "WHERE run_id = ? AND state = 'running'",
        (state, require_int(finished_at_ms, 0), reason, require_uuid(run_id)),
    ).rowcount
    if updated != 1:
        raise AdoptionConflict("run_not_running")


def save_run_boundary(connection: sqlite3.Connection, context: RunContext) -> None:
    """実行開始時に固定したH/F/Pと照合結果を保存する。途中で差し替えない。"""
    _require_writer(connection)
    boundary = context.boundary
    generation_id = context.generation_id if context.identity_status == "verified" else None
    settings_version = context.settings_version if generation_id is not None else None
    connection.execute(
        "INSERT INTO run_network_boundaries (run_id, network_identifier, generation_id, "
        "settings_version, height, finalized_height, provisional_ceiling, height_hash, "
        "finalized_hash, epoch, point, observed_at_ms, conditions_json, evidence_json, quality_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            context.run_id,
            context.network.value,
            generation_id,
            settings_version,
            None if boundary is None else boundary.height,
            None if boundary is None else boundary.finalized_height,
            None if boundary is None else boundary.provisional_ceiling,
            context.latest_hash,
            None if boundary is None else boundary.finalized_hash,
            None if boundary is None else boundary.finalization_epoch,
            None if boundary is None else boundary.finalization_point,
            None if boundary is None else boundary.observed_at_ms,
            dump_json({}),
            dump_json(
                {
                    "identity_status": context.identity_status.value,
                    "finalized_verified": None
                    if context.finalization is None
                    else context.finalization.verified,
                    "anchor_verified": None
                    if context.anchor_check is None
                    else context.anchor_check.verified,
                    "disposition": context.disposition.value,
                }
            ),
            dump_json({"codes": sorted({issue.code for issue in context.issues})}),
        ),
    )


# ---- 世代 -------------------------------------------------------------------------------------


def register_generation(
    connection: sqlite3.Connection,
    identity: ChainIdentity,
    run_id: str,
    reason: str,
    now_ms: int,
) -> bool:
    """世代を登録する。既存の登録は変更しない（戻り値は新規登録か）。

    networkに現行世代がなければ現行にする。別の世代が現行なら切り替えない（管理操作の範囲）。
    """
    _require_writer(connection)
    ensure_network(connection, identity.network, now_ms)
    row = connection.execute(
        "SELECT network_identifier, nemesis_hash, generation_hash_seed FROM chain_generations "
        "WHERE generation_id = ?",
        (identity.generation_id,),
    ).fetchone()
    created = row is None
    if row is not None:
        if row != (identity.network.value, identity.nemesis_hash, identity.generation_hash_seed):
            raise AdoptionConflict("generation_conflict")
    else:
        connection.execute(
            "INSERT INTO chain_generations (generation_id, network_identifier, nemesis_hash, "
            "generation_hash_seed, registered_at_ms, registration_run_id, registration_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                identity.generation_id,
                identity.network.value,
                identity.nemesis_hash,
                identity.generation_hash_seed,
                require_int(now_ms, 0),
                require_uuid(run_id),
                reason,
            ),
        )
    connection.execute(
        "UPDATE networks SET active_generation_id = ?, updated_at_ms = ? "
        "WHERE network_identifier = ? AND active_generation_id IS NULL",
        (identity.generation_id, now_ms, identity.network.value),
    )
    return created


def active_generation(
    connection: sqlite3.Connection, network: NetworkIdentifier
) -> ChainIdentity | None:
    row = connection.execute(
        "SELECT g.nemesis_hash, g.generation_hash_seed FROM networks n "
        "JOIN chain_generations g ON g.generation_id = n.active_generation_id "
        "WHERE n.network_identifier = ?",
        (network.value,),
    ).fetchone()
    if row is None:
        return None
    return ChainIdentity.create(network, row[0], row[1])


def generation_network(connection: sqlite3.Connection, generation_id: bytes) -> NetworkIdentifier:
    row = connection.execute(
        "SELECT network_identifier FROM chain_generations WHERE generation_id = ?",
        (generation_id,),
    ).fetchone()
    if row is None:
        raise AdoptionConflict("generation_unregistered")
    return NetworkIdentifier.from_value(row[0])


# ---- 設定版 -----------------------------------------------------------------------------------


def _settings_values(candidate: SettingsCandidate) -> dict[str, object]:
    values: dict[str, object] = {}
    for name in SETTING_ITEMS:
        value = candidate.values.get(name)
        if value is None:
            values[name] = None
        elif name in _U64_ITEMS:
            values[name] = u64_text(value)  # type: ignore[arg-type]
        elif name in _BOOL_ITEMS:
            if type(value) is not bool:
                raise ValueError("boolean setting required")
            values[name] = int(value)
        else:
            values[name] = value
    return values


def save_settings_candidate(connection: sqlite3.Connection, candidate: SettingsCandidate) -> int:
    """設定候補を不変の設定版として保存し版番号を返す。同一内容・根拠なら既存の版を返す。

    値が既知の項目は、確認元も同一性に含める（根拠の変更は新しい版）。値が不明な理由の違いや観測時刻だけ
    では版を増やさない。
    """
    _require_writer(connection)
    generation_network(connection, candidate.generation_id)
    values = _settings_values(candidate)
    evidence = {
        "items": {name: candidate.evidence.get(name) for name in SETTING_ITEMS},
    }
    quality = {
        "items": {name: list(candidate.item_codes.get(name, ())) for name in SETTING_ITEMS},
    }
    digest = domain_digest(
        "settings_content",
        {
            "values": values,
            "evidence": candidate.known_evidence(),
            "effective_from_height": candidate.effective_from_height,
            "effective_to_height_exclusive": candidate.effective_to_height_exclusive,
        },
    )
    row = connection.execute(
        "SELECT settings_version FROM chain_settings WHERE generation_id = ? AND content_digest = ?",
        (candidate.generation_id, digest),
    ).fetchone()
    if row is not None:
        return row[0]
    version = connection.execute(
        "SELECT coalesce(max(settings_version), 0) + 1 FROM chain_settings WHERE generation_id = ?",
        (candidate.generation_id,),
    ).fetchone()[0]
    columns = ", ".join(SETTING_ITEMS)
    placeholders = ", ".join("?" for _ in SETTING_ITEMS)
    connection.execute(
        f"INSERT INTO chain_settings (generation_id, settings_version, {columns}, "
        "effective_from_height, effective_to_height_exclusive, observed_at_ms, evidence_json, "
        f"quality_json, content_digest) VALUES (?, ?, {placeholders}, ?, ?, ?, ?, ?, ?)",
        (
            candidate.generation_id,
            version,
            *(values[name] for name in SETTING_ITEMS),
            candidate.effective_from_height,
            candidate.effective_to_height_exclusive,
            candidate.observed_at_ms,
            dump_json(evidence),
            dump_json(quality),
            digest,
        ),
    )
    return version


def record_settings_check(
    connection: sqlite3.Connection,
    check: SettingsCheck,
    run_id: str,
    operation: str,
    settings_version: int | None,
) -> int:
    """設定確認1回を履歴に記録する。失敗でも既知の設定を消さない。"""
    _require_writer(connection)
    if settings_version is not None and check.generation_id is None:
        raise ValueError("settings version requires generation")
    ensure_network(connection, check.network, check.attempted_at_ms)
    cursor = connection.execute(
        "INSERT INTO settings_checks (network_identifier, generation_id, settings_version, run_id, "
        "operation, attempted_at_ms, finished_at_ms, acquisition, identity_status, evidence_json, "
        "quality_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            check.network.value,
            check.generation_id,
            settings_version,
            require_uuid(run_id),
            operation,
            check.attempted_at_ms,
            check.finished_at_ms,
            check.acquisition.value,
            check.identity_status.value,
            dump_json({"succeeded": check.succeeded, "rest_version": check.rest_version}),
            dump_json({"codes": sorted({issue.code for issue in check.issues})}),
        ),
    )
    return cursor.lastrowid  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class SettingsRange:
    generation_id: bytes
    start_height: int
    end_height_exclusive: int | None
    settings_version: int


def adopt_settings_range(
    connection: sqlite3.Connection,
    generation_id: bytes,
    settings_version: int,
    start_height: int,
    end_height_exclusive: int | None,
    evidence: Mapping[str, object],
    now_ms: int,
    *,
    run_id: str | None = None,
    action_id: str | None = None,
) -> SettingsRange:
    """根拠付きの非競合な設定適用範囲を追加する（保存設計3.1）。

    既存の採用範囲と重なる追加・過去の訂正は拒否する（承認経路はP07-06）。終端なしは根拠
    `open_end_evidence` が必要。開始高不明の候補は範囲を持てない（呼出側が開始高を示す）。候補が有効範囲を
    持つ場合、その外には適用できない。`evidence["items"]` は、この範囲への適用を確認した項目と根拠の対応で、
    ここにない項目は範囲内でも利用できない。
    """
    _require_writer(connection)
    require_int(start_height, 1, HEIGHT_MAX)
    if end_height_exclusive is not None:
        require_int(end_height_exclusive, start_height + 1)
    elif not evidence.get("open_end_evidence"):
        raise AdoptionConflict("open_end_without_evidence")
    if not evidence:
        raise AdoptionConflict("range_evidence_missing")
    if (run_id is None) == (action_id is None):
        raise ValueError("exactly one of run_id or action_id is required")
    items = evidence.get("items")
    if (
        not isinstance(items, Mapping)
        or not items
        or not items.keys() <= set(SETTING_ITEMS)
        or not all(type(reason) is str and reason for reason in items.values())
    ):
        raise AdoptionConflict("settings_item_evidence_missing")
    effective = connection.execute(
        "SELECT effective_from_height, effective_to_height_exclusive FROM chain_settings "
        "WHERE generation_id = ? AND settings_version = ?",
        (generation_id, settings_version),
    ).fetchone()
    if effective is None:
        raise AdoptionConflict("settings_version_unknown")
    end = HEIGHT_MAX + 1 if end_height_exclusive is None else end_height_exclusive
    if (effective[0] is not None and start_height < effective[0]) or (
        effective[1] is not None and end > effective[1]
    ):
        raise AdoptionConflict("settings_range_outside_effective")
    for row in connection.execute(
        "SELECT start_height, end_height_exclusive FROM settings_ranges WHERE generation_id = ?",
        (generation_id,),
    ):
        other_end = HEIGHT_MAX + 1 if row[1] is None else row[1]
        if row[0] < end and start_height < other_end:
            raise AdoptionConflict("settings_range_overlap")
    connection.execute(
        "INSERT INTO settings_ranges (generation_id, start_height, end_height_exclusive, "
        "settings_version, run_id, action_id, adopted_at_ms, evidence_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            generation_id,
            start_height,
            end_height_exclusive,
            settings_version,
            run_id,
            action_id,
            require_int(now_ms, 0),
            dump_json(dict(evidence)),
        ),
    )
    return SettingsRange(generation_id, start_height, end_height_exclusive, settings_version)


@dataclass(frozen=True, slots=True)
class AppliedSettings:
    """高さに適用が確認された設定版と項目値。

    `None` の項目は値不明、またはその高への適用を確認できない（依存処理だけ未確認にする）。
    """

    settings_version: int
    values: Mapping[str, int | bool | str | None]

    def item(self, name: str) -> int | bool | str | None:
        return self.values[name]


def _decode_settings(row: sqlite3.Row | tuple) -> dict[str, int | bool | str | None]:
    values: dict[str, int | bool | str | None] = {}
    for name, value in zip(SETTING_ITEMS, row, strict=True):
        if value is None:
            values[name] = None
        elif name in _U64_ITEMS:
            values[name] = u64_value(value)
        elif name in _BOOL_ITEMS:
            values[name] = bool(value)
        else:
            values[name] = value
    return values


# 通貨のMosaic定義が持つ項目。定義の開始高・有効期間の中だけで使う。
_CURRENCY_DEFINITION_ITEMS = ("currency_divisibility", "currency_start_height", "currency_duration")


# 通貨の現在のMosaic定義を読んだことだけを示す根拠（取得層の確認元）。適用範囲の根拠にはならない。
_CURRENT_DEFINITION = "rest_mosaic"


def _currency_definition_applies(
    values: Mapping[str, int | bool | str | None], height: int, *, range_confirmed: bool
) -> bool:
    """通貨のMosaic定義の項目をこの高さに適用できるか（取得設計6.3、保存設計3.1）。

    定義の開始高・有効期間（0は無期限）が分かれば、必ずその範囲に限る。どちらかが不明なら、採用範囲そのものの
    根拠（世代の設定資料、管理者の登録など）が確認されている場合だけ使う。現在の定義を読んだことだけから、
    過去の適用を推測しない。
    """
    start, duration = values["currency_start_height"], values["currency_duration"]
    if start is not None:
        if height < int(start):
            return False
        if duration:
            return height < int(start) + int(duration)
    return (start is not None and duration is not None) or range_confirmed


def settings_ranges(connection: sqlite3.Connection, generation_id: bytes) -> list[SettingsRange]:
    return [
        SettingsRange(generation_id, row[0], row[1], row[2])
        for row in connection.execute(
            "SELECT start_height, end_height_exclusive, settings_version FROM settings_ranges "
            "WHERE generation_id = ? ORDER BY start_height",
            (generation_id,),
        )
    ]


def settings_at(
    connection: sqlite3.Connection, generation_id: bytes, height: int
) -> AppliedSettings | None:
    """高さに採用された設定版。適用根拠のある項目だけに値を渡す。採用範囲がなければNone。

    通貨のMosaic定義の項目は、採用範囲の中でも、定義の開始高・有効期間の外では渡さない。
    """
    columns = ", ".join(f"s.{name}" for name in SETTING_ITEMS)
    row = connection.execute(
        f"SELECT r.settings_version, r.evidence_json, r.action_id, {columns} FROM settings_ranges r "
        "JOIN chain_settings s ON s.generation_id = r.generation_id "
        "AND s.settings_version = r.settings_version "
        "WHERE r.generation_id = ? AND r.start_height <= ? "
        "AND (r.end_height_exclusive IS NULL OR r.end_height_exclusive > ?)",
        (generation_id, height, height),
    ).fetchone()
    if row is None:
        return None
    evidence = load_json(row[1])
    assert isinstance(evidence, dict)
    values = _decode_settings(row[3:])
    items = evidence["items"]
    usable = {
        name
        for name, reason in items.items()
        if name not in _CURRENCY_DEFINITION_ITEMS
        or _currency_definition_applies(
            values,
            height,
            range_confirmed=row[2] is not None or reason != _CURRENT_DEFINITION,
        )
    }
    return AppliedSettings(
        row[0], {name: value if name in usable else None for name, value in values.items()}
    )


@dataclass(frozen=True, slots=True)
class GenerationEpoch:
    """世代の起点情報としてのepochAdjustment（取得設計6.3）。矛盾・未確認はNone。"""

    epoch_adjustment_seconds: int | None
    settings_version: int | None
    code: str | None


def generation_epoch(connection: sqlite3.Connection, generation_id: bytes) -> GenerationEpoch:
    """同じnemesis/seedで確認した世代の起点情報として、設定版のepochAdjustmentを求める。

    値を持つ版が1つの値に一致する場合だけ利用する。版の間で異なれば `settings_mismatch` とし、
    UTC変換と時刻窓に依存する集計を保留させる（無断採用しない）。根拠の版は、その値を最初に確認した版に
    固定する（同じ値を持つ無関係な設定版の追加で、ブロック改訂の根拠を変えない）。
    """
    rows = connection.execute(
        "SELECT settings_version, epoch_adjustment_seconds FROM chain_settings "
        "WHERE generation_id = ? AND epoch_adjustment_seconds IS NOT NULL "
        "ORDER BY settings_version",
        (generation_id,),
    ).fetchall()
    values = {row[1] for row in rows}
    if not values:
        return GenerationEpoch(None, None, "settings_unverified")
    if len(values) != 1:
        return GenerationEpoch(None, None, "settings_mismatch")
    return GenerationEpoch(rows[0][1], rows[0][0], None)


def latest_settings_check_success(
    connection: sqlite3.Connection, network: NetworkIdentifier, generation_id: bytes
) -> int | None:
    """最終確認成功時刻（最終試行とは区別する）。

    必要な項目の一部が未確認の確認（`succeeded` が偽）は、成功に数えない（取得設計6.3.1）。
    """
    row = connection.execute(
        "SELECT max(finished_at_ms) FROM settings_checks WHERE network_identifier = ? "
        "AND generation_id = ? AND operation = 'settings_refresh' AND acquisition = ? "
        "AND settings_version IS NOT NULL AND json_extract(evidence_json, '$.succeeded') = 1",
        (network.value, generation_id, Acquisition.ACQUIRED.value),
    ).fetchone()
    return row[0]
