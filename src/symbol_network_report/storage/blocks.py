"""ブロック改訂・採用head・取引明細の保存と統計入力の読み出し（P03-01/08、保存設計3.2〜3.4）。

採用済み改訂は不変で、同一内容なら改訂を増やさない。確定headのhash矛盾は拒否（停止）し、確定採用と
同じ高さの暫定head解除を同一トランザクションで行う。同じhashのheadを、既知の項目が欠けた候補で置換しない
（一時取得失敗による格下げの防止）。確定headの既知の値と矛盾する候補は、値を訂正せず（訂正は管理者承認）、
矛盾した項目を根拠に記録した改訂にして依存指標を不一致にする（統計設計7.5）。取引明細は、その高さの
取引照合が完全な場合だけ改訂単位で保存し、欠損した取引集合を空として保存しない。
"""

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from ..acquisition.blocks import (
    BLOCK_IMPORTANCE,
    BLOCK_NEMESIS,
    BLOCK_NORMAL,
    BlockRecord,
    BlockTransactionCheck,
    EmbeddedTransactionRecord,
    TransactionRecord,
)
from ..acquisition.fields import FieldIssue
from ..acquisition.statements import BlockRewards, BlockStatements
from ..core.canonical import domain_digest
from ..core.numeric import require_int
from ..core.quality import Finality
from ..statistics.basic import (
    CAPACITY_MISMATCH,
    CAPACITY_NOT_APPLICABLE,
    CAPACITY_UNVERIFIED,
    CAPACITY_VALID,
    EMBEDDED,
    FEE_RECONCILIATION,
    TOP_LEVEL,
    BlockFact,
    TxFact,
)
from .chain import AppliedSettings
from .codec import big_text, big_value, dump_json, load_json, u64_text, u64_value
from .errors import AdoptionConflict

_ADOPTABLE = (Finality.FINALIZED, Finality.PROVISIONAL)


@dataclass(frozen=True, slots=True)
class TransactionRow:
    parent_index: int
    embedded_index: int  # -1はトップレベル
    parent_hash: bytes
    transaction_type: int | None
    version: int | None
    signer_public_key: bytes | None
    size: int | None
    max_fee: int | None
    actual_fee: int | None
    addresses_known: bool | None
    field_codes: tuple[tuple[str, str], ...]

    def content(self) -> list[object]:
        return [
            self.parent_index,
            self.embedded_index,
            self.parent_hash,
            self.transaction_type,
            self.version,
            self.signer_public_key,
            self.size,
            self.max_fee,
            self.actual_fee,
            self.addresses_known,
            [list(item) for item in self.field_codes],
        ]


@dataclass(frozen=True, slots=True)
class BlockCandidate:
    """1ブロックの採用候補（改訂の内容）。`transactions=None` は明細を保存しない（不完全）。"""

    generation_id: bytes
    height: int
    block_hash: bytes
    settings_version: int | None
    columns: Mapping[str, object]
    transactions: tuple[TransactionRow, ...] | None
    quality: Mapping[str, object]
    evidence: Mapping[str, object]
    content_digest: bytes

    @property
    def timestamp_utc_ms(self) -> int | None:
        return self.columns["timestamp_utc_ms"]  # type: ignore[return-value]


def _field_codes(issues: Iterable[FieldIssue]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted({(issue.field, issue.code) for issue in issues}))


def _quality(issues: Iterable[FieldIssue]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for field_path, code in _field_codes(issues):
        result.setdefault(field_path, []).append(code)
    return result


def transaction_rows(
    record: BlockRecord,
    top_level: Iterable[TransactionRecord],
    embedded: Iterable[EmbeddedTransactionRecord],
) -> tuple[TransactionRow, ...]:
    rows: list[TransactionRow] = []
    for tx in top_level:
        actual = (
            tx.size * record.fee_multiplier
            if tx.size is not None and record.fee_multiplier is not None
            else None
        )
        rows.append(
            TransactionRow(
                parent_index=tx.index,
                embedded_index=-1,
                parent_hash=tx.transaction_hash,
                transaction_type=tx.transaction_type,
                version=tx.version,
                signer_public_key=tx.signer_public_key,
                size=tx.size,
                max_fee=tx.max_fee,
                actual_fee=actual,
                addresses_known=None if tx.involved_addresses is None else True,
                field_codes=_field_codes(tx.field_issues),
            )
        )
    for child in embedded:
        rows.append(
            TransactionRow(
                parent_index=child.parent_index,
                embedded_index=child.index,
                parent_hash=child.parent_hash,
                transaction_type=child.transaction_type,
                version=child.version,
                signer_public_key=child.signer_public_key,
                size=None,
                max_fee=None,
                actual_fee=None,
                addresses_known=None,
                field_codes=_field_codes(child.field_issues),
            )
        )
    return tuple(sorted(rows, key=lambda row: (row.parent_index, row.embedded_index)))


def _capacity(
    record: BlockRecord, check: BlockTransactionCheck | None, applied: AppliedSettings | None
) -> tuple[str, int | None, int | None, list[str]]:
    """容量計数 D_b と適用上限 C_b（統計設計3.7）。採用できない場合は理由を返す。"""
    if record.block_type == BLOCK_NEMESIS:
        return CAPACITY_NOT_APPLICABLE, None, None, []
    codes: list[str] = []
    used = None
    if record.block_type not in (BLOCK_NORMAL, BLOCK_IMPORTANCE):
        codes.append("unknown_type" if record.block_type is not None else "field_missing")
    elif (
        check is not None
        and check.counts_verified is True
        and check.structure_verified
        and check.unknown_types == 0
        and record.total_transaction_count is not None
    ):
        used = record.total_transaction_count
    else:
        codes.append("capacity_unverified")
    limit = None
    if applied is not None:
        value = applied.item("max_transactions_per_block")
        if type(value) is int:
            limit = value
    if limit is None:
        codes.append("settings_unverified")
    if used is None or limit is None:
        return CAPACITY_UNVERIFIED, used, limit, codes
    if used > limit:
        return CAPACITY_MISMATCH, used, limit, ["capacity_limit_mismatch"]
    return CAPACITY_VALID, used, limit, []


def build_block_candidate(
    record: BlockRecord,
    check: BlockTransactionCheck | None,
    top_level: Iterable[TransactionRecord],
    embedded: Iterable[EmbeddedTransactionRecord],
    statements: BlockStatements | None,
    rewards: BlockRewards | None,
    applied: AppliedSettings | None,
    epoch_settings_version: int | None,
) -> BlockCandidate:
    """取得結果の1ブロックから改訂候補を作る。設定は当該高に採用された版だけを使う。"""
    tx_complete = check is not None and check.complete
    rows = transaction_rows(record, top_level, embedded) if tx_complete else None
    capacity_status, used, limit, capacity_codes = _capacity(record, check, applied)
    inflation = payout = None
    reward_verified = None
    reward_codes: list[str] = []
    if rewards is not None:
        inflation, payout = rewards.inflation, rewards.payout_total
        reward_verified = rewards.verified
        reward_codes = list(rewards.codes)
    columns: dict[str, object] = {
        "timestamp_ms": record.timestamp_ms,
        "timestamp_utc_ms": record.timestamp_utc_ms,
        "previous_block_hash": record.previous_block_hash,
        "block_type": record.block_type,
        "version": record.version,
        "size": record.size,
        "difficulty": u64_text(record.difficulty),
        "signer_public_key": record.signer_public_key,
        "beneficiary_address": record.beneficiary_address,
        "fee_multiplier": record.fee_multiplier,
        "total_fee": u64_text(record.total_fee),
        "top_level_count": record.top_level_count,
        "total_transaction_count": record.total_transaction_count,
        "statements_count": record.statements_count,
        "inflation_amount": big_text(inflation),
        "harvest_payout_total": big_text(payout),
        "capacity_limit": limit,
        "capacity_used": used,
    }
    transactions_digest = (
        None if rows is None else domain_digest("transaction_set", [row.content() for row in rows])
    )
    evidence: dict[str, object] = {
        "transactions": {
            "stored": rows is not None,
            "counts_verified": None if check is None else check.counts_verified,
            "structure_verified": None if check is None else check.structure_verified,
            "fee_verified": None if check is None else check.fee_verified,
            "invalid_rows": None if check is None else check.invalid_rows,
            "unknown_types": None if check is None else check.unknown_types,
            "codes": [] if check is None else sorted(check.codes),
            "digest": transactions_digest,
        },
        "capacity": {"status": capacity_status, "codes": sorted(set(capacity_codes))},
        "statements": {
            "complete": None if statements is None else statements.complete,
            "codes": [] if statements is None else sorted(statements.codes),
        },
        "rewards": {"verified": reward_verified, "codes": sorted(reward_codes)},
        "settings": {
            "version": None if applied is None else applied.settings_version,
            # UTC変換に実際に使った版だけを根拠にする。
            "epoch_version": None if record.timestamp_utc_ms is None else epoch_settings_version,
        },
    }
    quality = {"fields": _quality(record.field_issues)}
    settings_version = None if applied is None else applied.settings_version
    return _candidate(
        record.generation_id,
        record.height,
        record.block_hash,
        settings_version,
        columns,
        rows,
        quality,
        evidence,
    )


def _candidate(
    generation_id: bytes,
    height: int,
    block_hash: bytes,
    settings_version: int | None,
    columns: Mapping[str, object],
    transactions: tuple[TransactionRow, ...] | None,
    quality: Mapping[str, object],
    evidence: Mapping[str, object],
) -> BlockCandidate:
    digest = domain_digest(
        "block_revision",
        {
            "generation_id": generation_id,
            "height": height,
            "block_hash": block_hash,
            "settings_version": settings_version,
            "columns": columns,
            "quality": quality,
            "evidence": evidence,
        },
    )
    return BlockCandidate(
        generation_id=generation_id,
        height=height,
        block_hash=block_hash,
        settings_version=settings_version,
        columns=columns,
        transactions=transactions,
        quality=quality,
        evidence=evidence,
        content_digest=digest,
    )


@dataclass(frozen=True, slots=True)
class HeadChange:
    """採用headの変化。統計の影響範囲（旧窓・新窓・隣接高）の決定に使う。"""

    height: int
    finality: Finality
    old_timestamp_utc_ms: int | None
    new_timestamp_utc_ms: int | None
    old_hash: bytes | None
    new_hash: bytes | None


class BlockOutcome(StrEnum):
    ADOPTED = "adopted"
    UNCHANGED = "unchanged"
    KEPT = "kept"
    """同じhashの既知の項目が欠けた候補を採用せず、現行headを維持した。"""
    CONFLICT = "conflict"
    """確定headの値を維持し、矛盾した項目を記録した（訂正待ち）。"""


@dataclass(frozen=True, slots=True)
class BlockAdoption:
    outcome: BlockOutcome
    changes: tuple[HeadChange, ...]
    conflicts: frozenset[str] = frozenset()


# チェーン上の内容ではなく適用設定・照合から導く列。値の違いをチェーン根拠の矛盾と扱わない。
_DERIVED_COLUMNS = frozenset({"timestamp_utc_ms", "capacity_limit", "capacity_used"})

_COLUMNS = (
    "timestamp_ms",
    "timestamp_utc_ms",
    "previous_block_hash",
    "block_type",
    "version",
    "size",
    "difficulty",
    "signer_public_key",
    "beneficiary_address",
    "fee_multiplier",
    "total_fee",
    "top_level_count",
    "total_transaction_count",
    "statements_count",
    "inflation_amount",
    "harvest_payout_total",
    "capacity_limit",
    "capacity_used",
)


@dataclass(frozen=True, slots=True)
class _Head:
    block_id: int
    block_revision_id: int
    block_hash: bytes
    content_digest: bytes
    settings_version: int | None
    columns: dict[str, object]
    quality: dict[str, object]
    evidence: dict[str, object]

    @property
    def conflicts(self) -> frozenset[str]:
        return _conflict_fields(self.evidence)


def _conflict_fields(evidence: Mapping[str, object]) -> frozenset[str]:
    conflict = evidence.get("conflict")
    return frozenset(conflict["fields"]) if isinstance(conflict, dict) else frozenset()


def _head(
    connection: sqlite3.Connection, generation_id: bytes, height: int, finality: Finality
) -> _Head | None:
    columns = ", ".join(f"r.{name}" for name in _COLUMNS)
    row = connection.execute(
        f"SELECT h.block_id, h.block_revision_id, b.block_hash, r.content_digest, r.settings_version, "
        f"r.quality_json, r.evidence_json, {columns} FROM block_heads h JOIN blocks b ON b.block_id = h.block_id "
        "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
        "WHERE h.generation_id = ? AND h.height = ? AND h.finality = ?",
        (generation_id, height, finality.value),
    ).fetchone()
    if row is None:
        return None
    quality, evidence = load_json(row[5]), load_json(row[6])
    assert isinstance(quality, dict) and isinstance(evidence, dict)
    return _Head(
        block_id=row[0],
        block_revision_id=row[1],
        block_hash=row[2],
        content_digest=row[3],
        settings_version=row[4],
        columns=dict(zip(_COLUMNS, row[7:], strict=True)),
        quality=quality,
        evidence=evidence,
    )


def _stored_rows(connection: sqlite3.Connection, revision_id: int) -> tuple[TransactionRow, ...]:
    rows = connection.execute(
        "SELECT parent_index, embedded_index, parent_hash, transaction_type, version, "
        "signer_public_key, size, max_fee, actual_fee, addresses_known, quality_json "
        "FROM transactions WHERE block_revision_id = ? ORDER BY parent_index, embedded_index",
        (revision_id,),
    ).fetchall()
    result: list[TransactionRow] = []
    for row in rows:
        quality = load_json(row[10])
        assert isinstance(quality, dict)
        result.append(
            TransactionRow(
                parent_index=row[0],
                embedded_index=row[1],
                parent_hash=row[2],
                transaction_type=row[3],
                version=row[4],
                signer_public_key=row[5],
                size=row[6],
                max_fee=u64_value(row[7]),
                actual_fee=big_value(row[8]),
                addresses_known=None if row[9] is None else bool(row[9]),
                field_codes=tuple((item[0], item[1]) for item in quality["fields"]),
            )
        )
    return tuple(result)


_ROW_VALUES = (
    "parent_hash",
    "transaction_type",
    "version",
    "signer_public_key",
    "size",
    "max_fee",
    "addresses_known",
)


def _compare_rows(
    old: tuple[TransactionRow, ...], new: tuple[TransactionRow, ...]
) -> tuple[bool, bool]:
    """同じブロックの完全な取引集合どうしの (矛盾, 既知項目の欠落)。"""
    stored = {(row.parent_index, row.embedded_index): row for row in old}
    found = {(row.parent_index, row.embedded_index): row for row in new}
    if stored.keys() != found.keys():
        return True, False
    conflict = lost = False
    for key, row in stored.items():
        for name in _ROW_VALUES:
            before, after = getattr(row, name), getattr(found[key], name)
            if before is None or before == after:
                continue
            if after is None:
                lost = True
            else:
                conflict = True
    return conflict, lost


def _known(columns: Mapping[str, object], evidence: Mapping[str, object]) -> set[str]:
    known = {name for name, value in columns.items() if value is not None}
    transactions = evidence.get("transactions")
    if isinstance(transactions, dict) and transactions.get("stored"):
        known.add("transactions")
    if isinstance(transactions, dict) and transactions.get("counts_verified") is not None:
        known.add("transaction_counts_checked")
    statements = evidence.get("statements")
    if isinstance(statements, dict) and statements.get("complete") is not None:
        known.add("statements_checked")
    capacity = evidence.get("capacity")
    if isinstance(capacity, dict) and capacity.get("status") == CAPACITY_VALID:
        known.add("capacity")
    return known


def _compare(
    connection: sqlite3.Connection, old: _Head, candidate: BlockCandidate
) -> tuple[frozenset[str], bool]:
    """同じhashの現行headと候補の (矛盾した項目, 既知項目の欠落)。

    矛盾は、双方で読めた値が異なる場合と、読めた行だけで件数・構造の照合が成立しない場合だけ。欠損・
    不正な行のため照合できない候補は、一時的な取得失敗と同じく欠落として扱う。
    """
    conflicts = {
        name
        for name in _COLUMNS
        if name not in _DERIVED_COLUMNS
        and old.columns[name] is not None
        and candidate.columns[name] is not None
        and old.columns[name] != candidate.columns[name]
    }
    lost = not _known(old.columns, old.evidence) <= _known(candidate.columns, candidate.evidence)
    before, after = old.evidence["transactions"], candidate.evidence["transactions"]
    assert isinstance(before, dict) and isinstance(after, dict)
    if before["stored"]:
        if candidate.transactions is not None:
            if bytes.fromhex(before["digest"]) != after["digest"]:
                conflict, missing = _compare_rows(
                    _stored_rows(connection, old.block_revision_id), candidate.transactions
                )
                lost = lost or missing
                if conflict:
                    conflicts.add("transactions")
        elif after["counts_verified"] is False or (
            after["structure_verified"] is False and not after["invalid_rows"]
        ):
            conflicts.add("transactions")
    old_statements, new_statements = old.evidence["statements"], candidate.evidence["statements"]
    assert isinstance(old_statements, dict) and isinstance(new_statements, dict)
    if old_statements["complete"] is True and new_statements["complete"] is False:
        conflicts.add("statements")
    if conflicts and before["fee_verified"] is not False and after["fee_verified"] is False:
        # 採用済みの明細では照合が成立していても、再取得した内容では成立しない。
        conflicts.add(FEE_RECONCILIATION)
    return frozenset(conflicts), lost


def _verified_again(name: str, candidate: BlockCandidate) -> bool:
    """以前に矛盾した項目を、候補が読み直せたか（矛盾がなければ解消とみなせる）。"""
    if name == "transactions":
        return candidate.transactions is not None
    if name == "statements":
        statements = candidate.evidence["statements"]
        return isinstance(statements, dict) and statements["complete"] is True
    if name == FEE_RECONCILIATION:
        transactions = candidate.evidence["transactions"]
        return isinstance(transactions, dict) and transactions["fee_verified"] is True
    return candidate.columns[name] is not None


def _conflicted(
    connection: sqlite3.Connection, old: _Head, candidate: BlockCandidate, found: frozenset[str]
) -> BlockCandidate:
    """現行headの値・明細を維持し、矛盾した項目と観測値を根拠に加えた改訂候補を作る。"""
    pending = {name for name in old.conflicts if not _verified_again(name, candidate)}
    previous = old.evidence.get("conflict")
    observed: dict[str, object] = {}
    if isinstance(previous, dict):
        observed.update({n: v for n, v in previous["observed"].items() if n in pending})
    for name in found & candidate.columns.keys():
        observed[name] = candidate.columns[name]
    for name in found & {"transactions", "statements"}:
        observed[name] = candidate.evidence[name]
    if FEE_RECONCILIATION in found:
        observed[FEE_RECONCILIATION] = False
    evidence = {
        **old.evidence,
        "conflict": {"fields": sorted(found | pending), "observed": observed},
    }
    stored = old.evidence["transactions"]
    assert isinstance(stored, dict)
    return _candidate(
        candidate.generation_id,
        candidate.height,
        old.block_hash,
        old.settings_version,
        old.columns,
        _stored_rows(connection, old.block_revision_id) if stored["stored"] else None,
        old.quality,
        evidence,
    )


def _block_id(connection: sqlite3.Connection, candidate: BlockCandidate, now_ms: int) -> int:
    row = connection.execute(
        "SELECT block_id FROM blocks WHERE generation_id = ? AND height = ? AND block_hash = ?",
        (candidate.generation_id, candidate.height, candidate.block_hash),
    ).fetchone()
    if row is not None:
        return row[0]
    cursor = connection.execute(
        "INSERT INTO blocks (generation_id, height, block_hash, first_seen_at_ms) VALUES (?, ?, ?, ?)",
        (candidate.generation_id, candidate.height, candidate.block_hash, now_ms),
    )
    return cursor.lastrowid  # type: ignore[return-value]


def _set_head(
    connection: sqlite3.Connection,
    candidate: BlockCandidate,
    finality: Finality,
    block_id: int,
    revision_id: int,
) -> None:
    connection.execute(
        "INSERT INTO block_heads (generation_id, height, finality, block_id, block_revision_id) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (generation_id, height, finality) DO UPDATE SET "
        "block_id = excluded.block_id, block_revision_id = excluded.block_revision_id",
        (candidate.generation_id, candidate.height, finality.value, block_id, revision_id),
    )


def _insert_revision(
    connection: sqlite3.Connection,
    candidate: BlockCandidate,
    finality: Finality,
    block_id: int,
    run_id: str,
    now_ms: int,
) -> int:
    revision = connection.execute(
        "SELECT coalesce(max(revision), 0) + 1 FROM block_revisions WHERE block_id = ?",
        (block_id,),
    ).fetchone()[0]
    names = ", ".join(_COLUMNS)
    placeholders = ", ".join("?" for _ in _COLUMNS)
    cursor = connection.execute(
        "INSERT INTO block_revisions (block_id, revision, run_id, settings_version, finality, "
        f"adopted_at_ms, {names}, quality_json, evidence_json, content_digest) "
        f"VALUES (?, ?, ?, ?, ?, ?, {placeholders}, ?, ?, ?)",
        (
            block_id,
            revision,
            run_id,
            candidate.settings_version,
            finality.value,
            now_ms,
            *(candidate.columns[name] for name in _COLUMNS),
            dump_json(candidate.quality),
            dump_json(candidate.evidence),
            candidate.content_digest,
        ),
    )
    revision_id: int = cursor.lastrowid  # type: ignore[assignment]
    for row in candidate.transactions or ():
        connection.execute(
            "INSERT INTO transactions (block_revision_id, parent_index, embedded_index, parent_hash, "
            "transaction_type, version, signer_public_key, size, max_fee, actual_fee, "
            "addresses_known, quality_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                revision_id,
                row.parent_index,
                row.embedded_index,
                row.parent_hash,
                row.transaction_type,
                row.version,
                row.signer_public_key,
                row.size,
                u64_text(row.max_fee),
                big_text(row.actual_fee),
                None if row.addresses_known is None else int(row.addresses_known),
                dump_json({"fields": [list(item) for item in row.field_codes]}),
            ),
        )
    return revision_id


def adopt_block(
    connection: sqlite3.Connection,
    candidate: BlockCandidate,
    finality: Finality,
    run_id: str,
    now_ms: int,
) -> BlockAdoption:
    """1ブロックの候補を採用する。同一内容・格下げなら変化なし。

    - 確定: 既存の確定headとhashが異なれば `AdoptionConflict`（停止、置換しない）。同じ高さの暫定headを
      同じトランザクションで外す。同じhashで既知の値が矛盾すれば、値を維持して矛盾を記録する。保存済みの値と
      すべて一致する候補を再取得できれば、矛盾の記録を解消する。
    - 暫定: 同じ高さに確定headがあれば `AdoptionConflict`（暫定で確定を上書きしない）。hashが変われば
      新しいブロックの改訂をheadにする（旧改訂は履歴に残る）。同じhashの矛盾は最新の見え方で置換する。
    """
    if not connection.in_transaction:
        raise RuntimeError("write transaction required")
    if finality not in _ADOPTABLE:
        raise ValueError("finality must be finalized or provisional")
    require_int(now_ms, 0)
    changes: list[HeadChange] = []
    gen, height = candidate.generation_id, candidate.height
    finalized = _head(connection, gen, height, Finality.FINALIZED)
    provisional = _head(connection, gen, height, Finality.PROVISIONAL)
    if finality is Finality.FINALIZED:
        if finalized is not None and finalized.block_hash != candidate.block_hash:
            raise AdoptionConflict("finalized_hash_mismatch")
        current = finalized
    else:
        if finalized is not None:
            raise AdoptionConflict("height_already_finalized")
        current = provisional
    outcome = BlockOutcome.ADOPTED
    conflicts: frozenset[str] = frozenset()
    if current is not None and current.content_digest == candidate.content_digest:
        outcome = BlockOutcome.UNCHANGED
    elif current is not None and current.block_hash == candidate.block_hash:
        found, lost = _compare(connection, current, candidate)
        if found and finality is Finality.FINALIZED:
            candidate = _conflicted(connection, current, candidate, found)
            conflicts = _conflict_fields(candidate.evidence)
            outcome = BlockOutcome.CONFLICT
        elif lost and not found:
            outcome = BlockOutcome.KEPT
    replaced = outcome is BlockOutcome.ADOPTED or (
        outcome is BlockOutcome.CONFLICT
        and current is not None
        and current.content_digest != candidate.content_digest
    )
    if replaced:
        block_id = _block_id(connection, candidate, now_ms)
        revision_id = _insert_revision(connection, candidate, finality, block_id, run_id, now_ms)
        _set_head(connection, candidate, finality, block_id, revision_id)
        changes.append(
            HeadChange(
                height,
                finality,
                None if current is None else current.columns["timestamp_utc_ms"],  # type: ignore[arg-type]
                candidate.timestamp_utc_ms,
                None if current is None else current.block_hash,
                candidate.block_hash,
            )
        )
    if finality is Finality.FINALIZED and provisional is not None:
        connection.execute(
            "DELETE FROM block_heads WHERE generation_id = ? AND height = ? AND finality = ?",
            (gen, height, Finality.PROVISIONAL.value),
        )
        changes.append(
            HeadChange(
                height,
                Finality.PROVISIONAL,
                provisional.columns["timestamp_utc_ms"],  # type: ignore[arg-type]
                None,
                provisional.block_hash,
                None,
            )
        )
    return BlockAdoption(outcome, tuple(changes), conflicts)


def release_provisional(
    connection: sqlite3.Connection, generation_id: bytes, heights: Iterable[int]
) -> list[HeadChange]:
    """暫定headを外す（P後退・取消の確認時）。履歴の改訂は残す。"""
    changes: list[HeadChange] = []
    for height in sorted(set(heights)):
        head = _head(connection, generation_id, height, Finality.PROVISIONAL)
        if head is None:
            continue
        connection.execute(
            "DELETE FROM block_heads WHERE generation_id = ? AND height = ? AND finality = ?",
            (generation_id, height, Finality.PROVISIONAL.value),
        )
        changes.append(
            HeadChange(
                height,
                Finality.PROVISIONAL,
                head.columns["timestamp_utc_ms"],  # type: ignore[arg-type]
                None,
                head.block_hash,
                None,
            )
        )
    return changes


def finalized_hashes(
    connection: sqlite3.Connection, generation_id: bytes, start: int, end: int
) -> dict[int, bytes]:
    """保存済み確定hash（取得前照合 `ChunkInput.stored_hashes` 用）。"""
    return {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT h.height, b.block_hash FROM block_heads h JOIN blocks b ON b.block_id = h.block_id "
            "WHERE h.generation_id = ? AND h.finality = 'finalized' AND h.height BETWEEN ? AND ?",
            (generation_id, start, end),
        )
    }


def head_hash(
    connection: sqlite3.Connection, generation_id: bytes, height: int, finality: Finality
) -> bytes | None:
    head = _head(connection, generation_id, height, finality)
    return None if head is None else head.block_hash


# ---- 統計入力の読み出し ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeadView:
    """統計が読む採用headの集合。

    確定系列は確定headだけ（`finalized_ceiling=None`）。暫定系列は固定境界のF以下の確定headと
    F+1..Pの暫定headを重複なく合成する。
    """

    finalized_ceiling: int | None = None
    provisional_ceiling: int | None = None

    def __post_init__(self) -> None:
        if (self.finalized_ceiling is None) != (self.provisional_ceiling is None):
            raise ValueError("mixed view requires both F and P")

    @property
    def mixed(self) -> bool:
        return self.finalized_ceiling is not None

    def predicate(self) -> tuple[str, tuple[object, ...]]:
        if not self.mixed:
            return "h.finality = 'finalized'", ()
        return (
            "((h.finality = 'finalized' AND h.height <= ?) "
            "OR (h.finality = 'provisional' AND h.height > ? AND h.height <= ?))",
            (self.finalized_ceiling, self.finalized_ceiling, self.provisional_ceiling),
        )


_FACT_SELECT = (
    "SELECT h.height, b.block_hash, h.finality, r.block_revision_id, r.revision, "
    "r.timestamp_utc_ms, r.previous_block_hash, r.block_type, r.size, r.difficulty, "
    "r.fee_multiplier, r.total_fee, r.top_level_count, r.total_transaction_count, "
    "r.capacity_used, r.capacity_limit, r.evidence_json "
    "FROM block_heads h JOIN blocks b ON b.block_id = h.block_id "
    "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
)


def _fact(row: tuple) -> BlockFact:
    evidence = load_json(row[16])
    assert isinstance(evidence, dict)
    transactions = evidence["transactions"]
    return BlockFact(
        height=row[0],
        block_hash=row[1],
        finality=Finality(row[2]),
        block_revision_id=row[3],
        revision=row[4],
        timestamp_utc_ms=row[5],
        previous_block_hash=row[6],
        block_type=row[7],
        size=row[8],
        difficulty=u64_value(row[9]),
        fee_multiplier=row[10],
        total_fee=u64_value(row[11]),
        top_level_count=row[12],
        total_transaction_count=row[13],
        tx_counts_verified=transactions["counts_verified"],
        tx_stored=bool(transactions["stored"]),
        tx_fee_verified=transactions["fee_verified"],
        capacity_status=evidence["capacity"]["status"],
        capacity_used=row[14],
        capacity_limit=row[15],
        conflicts=_conflict_fields(evidence),
    )


def facts_in_time(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, start_ms: int, end_ms: int
) -> list[BlockFact]:
    where, params = view.predicate()
    rows = connection.execute(
        _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms >= ? "
        "AND r.timestamp_utc_ms < ? ORDER BY h.height",
        (generation_id, *params, start_ms, end_ms),
    ).fetchall()
    return [_fact(row) for row in rows]


def facts_in_heights(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, start: int, end: int
) -> list[BlockFact]:
    where, params = view.predicate()
    rows = connection.execute(
        _FACT_SELECT
        + f"WHERE h.generation_id = ? AND {where} AND h.height BETWEEN ? AND ? ORDER BY h.height",
        (generation_id, *params, start, end),
    ).fetchall()
    return [_fact(row) for row in rows]


def fact_at(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, height: int
) -> BlockFact | None:
    found = facts_in_heights(connection, generation_id, view, height, height)
    return found[0] if found else None


def fact_before_time(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, timestamp_ms: int
) -> BlockFact | None:
    where, params = view.predicate()
    row = connection.execute(
        _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms < ? "
        "ORDER BY r.timestamp_utc_ms DESC, h.height DESC LIMIT 1",
        (generation_id, *params, timestamp_ms),
    ).fetchone()
    return None if row is None else _fact(row)


def fact_at_or_after_time(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, timestamp_ms: int
) -> BlockFact | None:
    where, params = view.predicate()
    row = connection.execute(
        _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms >= ? "
        "ORDER BY r.timestamp_utc_ms, h.height LIMIT 1",
        (generation_id, *params, timestamp_ms),
    ).fetchone()
    return None if row is None else _fact(row)


def unassigned_heads(
    connection: sqlite3.Connection, generation_id: bytes, view: HeadView, start: int, end: int
) -> int:
    """高さ範囲内で、UTC時刻が不明なためどの窓にも帰属できないheadの数。"""
    where, params = view.predicate()
    return connection.execute(
        "SELECT count(*) FROM block_heads h "
        "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
        f"WHERE h.generation_id = ? AND {where} AND h.height BETWEEN ? AND ? "
        "AND r.timestamp_utc_ms IS NULL",
        (generation_id, *params, start, end),
    ).fetchone()[0]


def unassigned_heights(
    connection: sqlite3.Connection, generation_id: bytes, start: int, end: int
) -> set[int]:
    """高さ範囲内で、確定・暫定を問わず現行headのUTC時刻が不明な高さ。"""
    return {
        row[0]
        for row in connection.execute(
            "SELECT h.height FROM block_heads h "
            "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
            "WHERE h.generation_id = ? AND h.height BETWEEN ? AND ? AND r.timestamp_utc_ms IS NULL",
            (generation_id, start, end),
        )
    }


def transaction_facts(
    connection: sqlite3.Connection, blocks: Iterable[BlockFact]
) -> dict[int, tuple[TxFact, ...]]:
    """明細を保存したブロック改訂の取引（統計入力）。"""
    stored = {b.block_revision_id: b.height for b in blocks if b.tx_stored}
    result: dict[int, list[TxFact]] = {height: [] for height in stored.values()}
    ids = sorted(stored)
    for offset in range(0, len(ids), 500):
        chunk = ids[offset : offset + 500]
        marks = ", ".join("?" for _ in chunk)
        for row in connection.execute(
            "SELECT block_revision_id, embedded_index, transaction_type, actual_fee FROM transactions "
            f"WHERE block_revision_id IN ({marks}) ORDER BY block_revision_id, parent_index, "
            "embedded_index",
            chunk,
        ):
            height = stored[row[0]]
            result[height].append(
                TxFact(
                    height=height,
                    placement=TOP_LEVEL if row[1] == -1 else EMBEDDED,
                    transaction_type=row[2],
                    actual_fee=big_value(row[3]),
                )
            )
    return {height: tuple(items) for height, items in result.items()}
