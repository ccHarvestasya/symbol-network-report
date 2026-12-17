"""ブロック改訂・採用head・取引明細の保存と統計入力の読み出し（P03-01/08、保存設計3.2〜3.4）。

採用済み改訂は不変で、同一内容なら改訂を増やさない。確定headのhash矛盾は拒否（停止）し、確定採用と
同じ高さの暫定head解除を同一トランザクションで行う。同じhashのheadを、既知の項目が欠けた候補で置換しない
（一時取得失敗による格下げの防止）。確定headの既知の値と矛盾する候補は、値を訂正せず（訂正は管理者承認）、
矛盾した項目を根拠に記録した改訂にして依存指標を不一致にする（統計設計7.5）。取引明細は、その高さの
取引照合が完全な場合だけ改訂単位で保存し、欠損した取引集合を空として保存しない。

採用は2段階で行う。`plan_block` は現行headとの比較から採用内容を決める（読取りだけ）。`apply_block` は
書込みトランザクション内で、計画時のheadが変わっていないことを照合して保存する。統計の候補計算は、計画した
headを重ねた `HeadReader` から入力を読む。
"""

import sqlite3
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from heapq import merge
from itertools import accumulate, islice
from typing import Any

from ..acquisition.blocks import (
    BLOCK_IMPORTANCE,
    BLOCK_NEMESIS,
    BLOCK_NORMAL,
    KNOWN_BLOCK_VERSIONS,
    KNOWN_TRANSACTION_VERSIONS,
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
from ..core.ranges import HeightRange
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

FIXED_FINALIZED_REVISION = 0
"""時刻順の矛盾の根拠にした固定Fの改訂番号（採用した改訂は1から始まる）。"""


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


def _deep_count_known(row: TransactionRow) -> bool:
    """容量計数での数え方を確認できる取引か。種別・版の欠損、未知の種別、対応版以外の版は確認できない。"""
    if row.transaction_type is None:
        return False
    return row.version in KNOWN_TRANSACTION_VERSIONS.get(row.transaction_type, ())


def _capacity(
    record: BlockRecord,
    check: BlockTransactionCheck | None,
    rows: tuple[TransactionRow, ...] | None,
    applied: AppliedSettings | None,
) -> tuple[str, int | None, int | None, list[str]]:
    """容量計数 D_b と適用上限 C_b（統計設計3.7）。採用できない場合は理由を返す。"""
    if record.block_type == BLOCK_NEMESIS:
        return CAPACITY_NOT_APPLICABLE, None, None, []
    codes: list[str] = []
    used = None
    if record.block_type not in (BLOCK_NORMAL, BLOCK_IMPORTANCE):
        codes.append("unknown_type" if record.block_type is not None else "field_missing")
    elif record.version not in KNOWN_BLOCK_VERSIONS:
        codes.append("unsupported_version" if record.version is not None else "field_missing")
    elif (
        check is not None
        and check.counts_verified is True
        and check.structure_verified
        and rows is not None
        and all(_deep_count_known(row) for row in rows)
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
    capacity_status, used, limit, capacity_codes = _capacity(record, check, rows, applied)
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

    @property
    def assignment_changed(self) -> bool:
        """時刻不明のheadかどうかが変わったか（headの追加・取消を含む）。"""
        before = self.old_hash is not None and self.old_timestamp_utc_ms is None
        after = self.new_hash is not None and self.new_timestamp_utc_ms is None
        return before != after


class BlockOutcome(StrEnum):
    ADOPTED = "adopted"
    UNCHANGED = "unchanged"
    KEPT = "kept"
    """同じhashの既知の項目が欠けた候補を採用せず、現行headの値・明細を維持した。"""
    CONFLICT = "conflict"
    """現行headの値・明細を維持し、矛盾した項目を記録した（訂正・再照合待ち）。"""


@dataclass(frozen=True, slots=True)
class BlockPlan:
    """1ブロックの採用計画。`candidate` は実際に採用する内容で、`replaces` が偽なら改訂しない。"""

    candidate: BlockCandidate
    finality: Finality
    outcome: BlockOutcome
    conflicts: frozenset[str]
    resolved: frozenset[str]
    """同じブロックの現行headにあった矛盾のうち、読み直して採用値と一致し、解消した項目。"""
    incomplete: frozenset[str]
    """候補で既知の項目が欠け、採用値との一致を確認できなかった明細（`transactions`）。"""
    replaces: bool
    finalized_revision_id: int | None
    provisional_revision_id: int | None
    """計画時の確定・暫定headの改訂。書込み開始後の照合に使う。"""
    revision: int
    reused_revision_id: int | None
    """headがない高で、同じブロックの最新改訂と内容が同じなら、その改訂を再び採用先にする。"""
    changes: tuple[HeadChange, ...]

    @property
    def height(self) -> int:
        return self.candidate.height

    def holds_details(self, data_kind: str) -> bool:
        """採用後の改訂が、照合の揃った明細（`transactions` / `statements`）を持つか。"""
        details = self.candidate.evidence[data_kind]
        assert isinstance(details, dict)
        return details["stored" if data_kind == "transactions" else "complete"] is True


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


@dataclass(frozen=True, slots=True)
class _Comparison:
    """同じhashの現行headと候補の比較結果。"""

    conflicts: frozenset[str]
    lost: bool
    """現行headで既知の項目が候補で欠けている。"""
    rows_lost: bool
    """取引集合は揃っているが、現行headで既知の行の項目が欠けている。"""


def _compare(connection: sqlite3.Connection, old: _Head, candidate: BlockCandidate) -> _Comparison:
    """同じhashの現行headと候補を比較する。

    矛盾は、双方で読めた値が異なる場合と、読めた行だけで件数・構造の照合が成立しない場合だけ。欠損・
    不正な行のため照合できない候補は、一時的な取得失敗と同じく欠落として扱う。手数料の照合結果は、値の採否とは
    別に `plan_block` で判定する。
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
    rows_lost = False
    before, after = old.evidence["transactions"], candidate.evidence["transactions"]
    assert isinstance(before, dict) and isinstance(after, dict)
    if before["stored"]:
        if candidate.transactions is not None:
            if bytes.fromhex(before["digest"]) != after["digest"]:
                conflict, rows_lost = _compare_rows(
                    _stored_rows(connection, old.block_revision_id), candidate.transactions
                )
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
    return _Comparison(frozenset(conflicts), lost or rows_lost, rows_lost)


def _fee_verified(evidence: Mapping[str, object]) -> bool | None:
    transactions = evidence["transactions"]
    assert isinstance(transactions, dict)
    return transactions["fee_verified"]


def _fee_mismatched(evidence: Mapping[str, object]) -> bool:
    """手数料照合の不一致が判明しているか（改訂の値そのもの、または再取得での確認）。"""
    return _fee_verified(evidence) is False or FEE_RECONCILIATION in _conflict_fields(evidence)


def _verified_again(name: str, candidate: BlockCandidate) -> bool:
    """以前に矛盾した項目を、候補が読み直せたか（矛盾がなければ解消とみなせる）。

    手数料の照合は、候補で判定できたか。再び不一致なら、呼出側が改めて不一致として扱う。
    """
    if name == "transactions":
        return candidate.transactions is not None
    if name == "statements":
        statements = candidate.evidence["statements"]
        return isinstance(statements, dict) and statements["complete"] is True
    if name == FEE_RECONCILIATION:
        return _fee_verified(candidate.evidence) is not None
    return candidate.columns[name] is not None


def _unresolved(old: _Head, candidate: BlockCandidate, compared: _Comparison) -> frozenset[str]:
    """候補で読み直せず、解消を確認できない以前の矛盾。行の項目が欠けた取引集合では解消しない。"""
    return frozenset(
        name
        for name in old.conflicts
        if not _verified_again(name, candidate) or (name == "transactions" and compared.rows_lost)
    )


def _observed(evidence: Mapping[str, object], names: Iterable[str]) -> dict[str, object]:
    conflict = evidence.get("conflict")
    if not isinstance(conflict, dict):
        return {}
    return {name: conflict["observed"][name] for name in names if name in conflict["observed"]}


def _with_conflict(
    candidate: BlockCandidate, fields: Iterable[str], observed: Mapping[str, object]
) -> BlockCandidate:
    """候補の値・明細を変えず、矛盾の記録だけを加えた（なくした）候補。"""
    evidence = {name: value for name, value in candidate.evidence.items() if name != "conflict"}
    names = sorted(set(fields))
    if names:
        evidence["conflict"] = {"fields": names, "observed": dict(observed)}
    return _candidate(
        candidate.generation_id,
        candidate.height,
        candidate.block_hash,
        candidate.settings_version,
        candidate.columns,
        candidate.transactions,
        candidate.quality,
        evidence,
    )


def _kept_candidate(
    connection: sqlite3.Connection, old: _Head, candidate: BlockCandidate
) -> BlockCandidate:
    """現行headの値・明細・根拠をそのまま持つ候補。"""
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
        old.evidence,
    )


def _conflicted(
    connection: sqlite3.Connection,
    old: _Head,
    candidate: BlockCandidate,
    found: frozenset[str],
    pending: frozenset[str],
) -> BlockCandidate:
    """現行headの値・明細を維持し、矛盾した項目と観測値を根拠に加えた改訂候補を作る。

    `pending` は以前の矛盾のうち、候補で解消を確認できない項目。記録をそのまま引き継ぐ。
    """
    observed = _observed(old.evidence, pending)
    for name in found & candidate.columns.keys():
        observed[name] = candidate.columns[name]
    for name in found & {"transactions", "statements"}:
        observed[name] = candidate.evidence[name]
    if FEE_RECONCILIATION in found:
        observed[FEE_RECONCILIATION] = False
    return _with_conflict(_kept_candidate(connection, old, candidate), found | pending, observed)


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
    run_id: str,
) -> None:
    connection.execute(
        "INSERT INTO block_heads (generation_id, height, finality, block_id, block_revision_id, "
        "verified_run_id) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (generation_id, height, finality) DO UPDATE SET "
        "block_id = excluded.block_id, block_revision_id = excluded.block_revision_id, "
        "verified_run_id = excluded.verified_run_id",
        (candidate.generation_id, candidate.height, finality.value, block_id, revision_id, run_id),
    )


def mark_verified(
    connection: sqlite3.Connection,
    generation_id: bytes,
    finality: Finality,
    heights: Iterable[int],
    run_id: str,
) -> None:
    """採用headのhashを、この実行で取得元と照合したことを記録する。"""
    connection.executemany(
        "UPDATE block_heads SET verified_run_id = ? "
        "WHERE generation_id = ? AND height = ? AND finality = ?",
        [(run_id, generation_id, height, finality.value) for height in heights],
    )


def _insert_revision(
    connection: sqlite3.Connection,
    candidate: BlockCandidate,
    finality: Finality,
    block_id: int,
    revision: int,
    run_id: str,
    now_ms: int,
) -> int:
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


@dataclass(frozen=True, slots=True)
class _Latest:
    """同じブロック（高・hash）の最新改訂。headから外れていても履歴として残る。"""

    block_revision_id: int
    revision: int
    finality: str
    content_digest: bytes
    evidence: dict[str, object]


def _latest_revision(connection: sqlite3.Connection, candidate: BlockCandidate) -> _Latest | None:
    row = connection.execute(
        "SELECT r.block_revision_id, r.revision, r.finality, r.content_digest, r.evidence_json "
        "FROM blocks b JOIN block_revisions r ON r.block_id = b.block_id "
        "WHERE b.generation_id = ? AND b.height = ? AND b.block_hash = ? "
        "ORDER BY r.revision DESC LIMIT 1",
        (candidate.generation_id, candidate.height, candidate.block_hash),
    ).fetchone()
    if row is None:
        return None
    evidence = load_json(row[4])
    assert isinstance(evidence, dict)
    return _Latest(row[0], row[1], row[2], row[3], evidence)


def _decide(
    connection: sqlite3.Connection,
    current: _Head | None,
    latest: _Latest | None,
    candidate: BlockCandidate,
    finality: Finality,
) -> tuple[BlockOutcome, BlockCandidate, frozenset[str]]:
    """候補の採否、実際に採用する内容、既知の項目が欠けて一致を確認できなかった明細を決める。

    手数料の照合は値の採否と分けて判定する。候補が不一致を示せば、値を採用しない場合でも記録する。一致を
    確認できない候補では、判明している不一致を解除しない。既知の項目が欠けて採用しない候補でも、読み直せて
    採用値と一致した項目の矛盾は解消する（欠けた項目の矛盾は残す）。
    """
    if current is not None and current.content_digest == candidate.content_digest:
        return BlockOutcome.UNCHANGED, candidate, frozenset()
    incomplete: frozenset[str] = frozenset()
    carried: set[str] = set()
    observed: dict[str, object] = {}
    if current is not None and current.block_hash == candidate.block_hash:
        compared = _compare(connection, current, candidate)
        found, unresolved = compared.conflicts, _unresolved(current, candidate, compared)
        if compared.rows_lost:
            incomplete = frozenset({"transactions"})
        fee = _fee_verified(candidate.evidence)
        broken = fee is False and _fee_verified(current.evidence) is not False
        if found and finality is Finality.FINALIZED:
            if broken:
                found |= {FEE_RECONCILIATION}
            adopted = _conflicted(connection, current, candidate, found, unresolved)
            return BlockOutcome.CONFLICT, adopted, incomplete
        if compared.lost and not found:
            if broken:
                found = frozenset({FEE_RECONCILIATION})
                adopted = _conflicted(connection, current, candidate, found, unresolved)
                return BlockOutcome.CONFLICT, adopted, incomplete
            kept = _kept_candidate(connection, current, candidate)
            if unresolved != current.conflicts:
                kept = _with_conflict(kept, unresolved, _observed(current.evidence, unresolved))
            return BlockOutcome.KEPT, kept, incomplete
        carried = set(unresolved)
        observed = _observed(current.evidence, carried)
    if (
        latest is not None
        and _fee_verified(candidate.evidence) is None
        and _fee_mismatched(latest.evidence)
    ):
        carried.add(FEE_RECONCILIATION)
        observed[FEE_RECONCILIATION] = False
    if carried:
        candidate = _with_conflict(candidate, carried, observed)
    return BlockOutcome.ADOPTED, candidate, incomplete


def plan_block(
    connection: sqlite3.Connection, candidate: BlockCandidate, finality: Finality
) -> BlockPlan:
    """1ブロックの候補を現行headと比較し、採用計画を作る（読取りだけ）。同一内容・格下げなら改訂しない。

    - 確定: 既存の確定headとhashが異なれば `AdoptionConflict`（停止、置換しない）。同じ高さの暫定headを
      同じトランザクションで外す。同じhashで既知の値が矛盾すれば、値を維持して矛盾を記録する。保存済みの値と
      すべて一致する候補を再取得できれば、矛盾の記録を解消する。
    - 暫定: 同じ高さに確定headがあれば `AdoptionConflict`（暫定で確定を上書きしない）。hashが変われば
      新しいブロックの改訂をheadにする（旧改訂は履歴に残る）。同じhashの矛盾は最新の見え方で置換する。
    - 手数料照合の不一致は、同じブロックで照合の一致を確認するまで引き継ぐ（確定・暫定とも）。
    """
    if finality not in _ADOPTABLE:
        raise ValueError("finality must be finalized or provisional")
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
    latest = _latest_revision(connection, candidate)
    outcome, adopted, incomplete = _decide(connection, current, latest, candidate, finality)
    replaces = current is None or current.content_digest != adopted.content_digest
    if not replaces and outcome is BlockOutcome.ADOPTED:
        outcome = BlockOutcome.UNCHANGED
    reused = (
        latest.block_revision_id
        if current is None
        and latest is not None
        and latest.finality == finality.value
        and latest.content_digest == adopted.content_digest
        else None
    )
    changes: list[HeadChange] = []
    if replaces:
        changes.append(
            HeadChange(
                height,
                finality,
                None if current is None else current.columns["timestamp_utc_ms"],  # type: ignore[arg-type]
                adopted.timestamp_utc_ms,
                None if current is None else current.block_hash,
                adopted.block_hash,
            )
        )
    if finality is Finality.FINALIZED and provisional is not None:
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
    if latest is None:
        revision = 1
    else:
        revision = latest.revision if reused is not None else latest.revision + 1
    return BlockPlan(
        candidate=adopted,
        finality=finality,
        outcome=outcome,
        conflicts=_conflict_fields(adopted.evidence)
        if outcome is BlockOutcome.CONFLICT
        else frozenset(),
        resolved=current.conflicts - _conflict_fields(adopted.evidence)
        if current is not None and current.block_hash == adopted.block_hash
        else frozenset(),
        incomplete=incomplete,
        replaces=replaces,
        finalized_revision_id=None if finalized is None else finalized.block_revision_id,
        provisional_revision_id=None if provisional is None else provisional.block_revision_id,
        revision=revision,
        reused_revision_id=reused,
        changes=tuple(changes),
    )


def head_revision_id(
    connection: sqlite3.Connection, generation_id: bytes, height: int, finality: Finality
) -> int | None:
    row = connection.execute(
        "SELECT block_revision_id FROM block_heads WHERE generation_id = ? AND height = ? "
        "AND finality = ?",
        (generation_id, height, finality.value),
    ).fetchone()
    return None if row is None else row[0]


def apply_block(connection: sqlite3.Connection, plan: BlockPlan, run_id: str, now_ms: int) -> None:
    """計画時のheadが現在も採用先であることを照合し、改訂・明細・headを保存する。"""
    if not connection.in_transaction:
        raise RuntimeError("write transaction required")
    require_int(now_ms, 0)
    candidate, finality = plan.candidate, plan.finality
    gen, height = candidate.generation_id, candidate.height
    if (
        head_revision_id(connection, gen, height, Finality.FINALIZED) != plan.finalized_revision_id
        or head_revision_id(connection, gen, height, Finality.PROVISIONAL)
        != plan.provisional_revision_id
    ):
        raise AdoptionConflict("input_changed")
    if plan.replaces:
        block_id = _block_id(connection, candidate, now_ms)
        revision_id = plan.reused_revision_id
        if revision_id is None:
            revision_id = _insert_revision(
                connection, candidate, finality, block_id, plan.revision, run_id, now_ms
            )
        _set_head(connection, candidate, finality, block_id, revision_id, run_id)
    else:
        mark_verified(connection, gen, finality, (height,), run_id)
    if finality is Finality.FINALIZED and plan.provisional_revision_id is not None:
        release_provisional(connection, gen, (height,))


def provisional_heights_above(
    connection: sqlite3.Connection, generation_id: bytes, height: int
) -> tuple[int, ...]:
    return tuple(
        row[0]
        for row in connection.execute(
            "SELECT height FROM block_heads WHERE generation_id = ? AND finality = 'provisional' "
            "AND height > ? ORDER BY height",
            (generation_id, height),
        )
    )


def release_provisional(
    connection: sqlite3.Connection, generation_id: bytes, heights: Iterable[int]
) -> None:
    """暫定headを外す（確定採用・P後退時）。改訂は履歴に残り、再取得で再び採用先にできる。"""
    for height in heights:
        connection.execute(
            "DELETE FROM block_heads WHERE generation_id = ? AND height = ? AND finality = ?",
            (generation_id, height, Finality.PROVISIONAL.value),
        )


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

    確定系列は確定headだけ（`finalized_ceiling=None`）。暫定系列は固定境界のmin(F,P)以下の確定headと
    F+1..Pの暫定headを重複なく合成する。F>Pでも、確定部分を含めてPを上限とする（統計設計2.3）。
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
            (
                min(self.finalized_ceiling, self.provisional_ceiling),  # type: ignore[type-var]
                self.finalized_ceiling,
                self.provisional_ceiling,
            ),
        )

    def includes(self, height: int, finality: Finality) -> bool:
        if self.finalized_ceiling is None or self.provisional_ceiling is None:
            return finality is Finality.FINALIZED
        if height > self.provisional_ceiling:
            return False
        return (height <= self.finalized_ceiling) is (finality is Finality.FINALIZED)


_FACT_COLUMNS = (
    "timestamp_utc_ms",
    "previous_block_hash",
    "block_type",
    "size",
    "difficulty",
    "fee_multiplier",
    "total_fee",
    "top_level_count",
    "total_transaction_count",
    "capacity_used",
    "capacity_limit",
)
_FACT_SELECT = (
    "SELECT h.height, b.block_hash, h.finality, r.block_revision_id, r.revision, r.evidence_json, "
    + ", ".join(f"r.{name}" for name in _FACT_COLUMNS)
    + " FROM block_heads h JOIN blocks b ON b.block_id = h.block_id "
    "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
)


def _build_fact(
    height: int,
    block_hash: bytes,
    finality: Finality,
    revision_id: int,
    revision: int,
    columns: Mapping[str, Any],
    evidence: Mapping[str, Any],
) -> BlockFact:
    transactions = evidence["transactions"]
    return BlockFact(
        height=height,
        block_hash=block_hash,
        finality=finality,
        block_revision_id=revision_id,
        revision=revision,
        timestamp_utc_ms=columns["timestamp_utc_ms"],
        previous_block_hash=columns["previous_block_hash"],
        block_type=columns["block_type"],
        size=columns["size"],
        difficulty=u64_value(columns["difficulty"]),
        fee_multiplier=columns["fee_multiplier"],
        total_fee=u64_value(columns["total_fee"]),
        top_level_count=columns["top_level_count"],
        total_transaction_count=columns["total_transaction_count"],
        tx_counts_verified=transactions["counts_verified"],
        tx_stored=bool(transactions["stored"]),
        tx_fee_verified=transactions["fee_verified"],
        capacity_status=evidence["capacity"]["status"],
        capacity_used=columns["capacity_used"],
        capacity_limit=columns["capacity_limit"],
        conflicts=_conflict_fields(evidence),
    )


def _fact(row: tuple) -> BlockFact:
    evidence = load_json(row[5])
    assert isinstance(evidence, dict)
    columns = dict(zip(_FACT_COLUMNS, row[6:], strict=True))
    return _build_fact(row[0], row[1], Finality(row[2]), row[3], row[4], columns, evidence)


@dataclass(frozen=True, slots=True)
class _PlannedHead:
    fact: BlockFact
    transactions: tuple[TxFact, ...]


def _planned_head(plan: BlockPlan) -> _PlannedHead:
    candidate = plan.candidate
    fact = _build_fact(
        candidate.height,
        candidate.block_hash,
        plan.finality,
        0,  # 保存前なので改訂IDはない（統計の入力根拠は高・hash・改訂番号で記録する）
        plan.revision,
        candidate.columns,
        candidate.evidence,
    )
    transactions = tuple(
        TxFact(
            height=candidate.height,
            placement=TOP_LEVEL if row.embedded_index == -1 else EMBEDDED,
            transaction_type=row.transaction_type,
            actual_fee=row.actual_fee,
        )
        for row in candidate.transactions or ()
    )
    return _PlannedHead(fact, transactions)


def fixed_finalized_fact(height: int, block_hash: bytes, timestamp_utc_ms: int) -> BlockFact:
    """実行開始時に照合した固定F。採用した明細とは別の根拠なので、改訂は0とする。"""
    return BlockFact(
        height=height,
        block_hash=block_hash,
        finality=Finality.FINALIZED,
        block_revision_id=0,
        revision=FIXED_FINALIZED_REVISION,
        timestamp_utc_ms=timestamp_utc_ms,
        previous_block_hash=None,
        block_type=None,
        size=None,
        difficulty=None,
        fee_multiplier=None,
        total_fee=None,
        top_level_count=None,
        total_transaction_count=None,
        tx_counts_verified=None,
        tx_stored=False,
        tx_fee_verified=None,
        capacity_status=CAPACITY_UNVERIFIED,
        capacity_used=None,
        capacity_limit=None,
    )


class _TimeOrder:
    """headの時刻を高さ順に並べ、ある高より低い高の最も遅い時刻と、高い高の最も早い時刻を引く索引。"""

    def __init__(self, items: Iterable[tuple[int, int]]) -> None:
        self.heights, self.times = array("q"), array("q")
        for height, time in items:
            self.heights.append(height)
            self.times.append(time)
        self._latest = array("q", accumulate(self.times, max))
        self._earliest = array("q", accumulate(reversed(self.times), min))
        self._earliest.reverse()

    def lowest_late(self, below: int, start_ms: int) -> int | None:
        """`below` より低く、時刻が `start_ms` 以後の最も低い高。"""
        index = bisect_left(self._latest, start_ms)
        if index < len(self.heights) and self.heights[index] < below:
            return self.heights[index]
        return None

    def lowest_early(self, above: int, end_ms: int) -> int | None:
        """`above` より高く、時刻が `end_ms` より前の最も低い高。"""
        index = bisect_right(self.heights, above)
        if index == len(self.heights) or self._earliest[index] >= end_ms:
            return None
        while self.times[index] >= end_ms:
            index += 1
        return self.heights[index]

    def extremes(self, start: int, end: int) -> set[int]:
        """`start` 以上の高の最も早い時刻と、`end` 以下の高の最も遅い時刻。"""
        first, last = bisect_left(self.heights, start), bisect_right(self.heights, end)
        result = set()
        if first < len(self.heights):
            result.add(self._earliest[first])
        if last:
            result.add(self._latest[last - 1])
        return result


class HeadReader:
    """採用headから統計入力を読む。採用を計画したheadを、保存前に重ねて読むことができる。

    `used` は読み出した保存済みheadの改訂で、書込み開始後に入力が変わっていないことの照合に使う。
    `unverified` は、実行 `run_id` で取得元と照合していない暫定headの高さ。`fixed` は、この実行で照合した
    固定F。高Fの確定headで同じ時刻を確認できるまで、時刻順の照合に加える（窓のブロックや境界には使わない）。
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        generation_id: bytes,
        run_id: str,
        fixed: BlockFact | None = None,
    ) -> None:
        self.connection = connection
        self.generation_id = generation_id
        self.used: dict[tuple[int, Finality], int] = {}
        self.unverified: set[int] = {
            row[0]
            for row in connection.execute(
                "SELECT height FROM block_heads WHERE generation_id = ? "
                "AND finality = 'provisional' AND verified_run_id <> ?",
                (generation_id, run_id),
            )
        }
        self._planned: dict[tuple[int, Finality], _PlannedHead | None] = {}
        self._fixed = fixed
        self._orders: dict[HeadView, _TimeOrder] = {}
        self._ordered: set[HeadView] = set()

    def _planned_changed(self) -> None:
        self._orders.clear()
        self._ordered.clear()

    def plan(self, plan: BlockPlan) -> None:
        self._planned_changed()
        if plan.finality is Finality.PROVISIONAL:
            self.unverified.discard(plan.height)
        if plan.replaces:
            self._planned[(plan.height, plan.finality)] = _planned_head(plan)
        if plan.finality is Finality.FINALIZED and plan.provisional_revision_id is not None:
            self.release(plan.height)

    def release(self, height: int) -> None:
        self._planned_changed()
        self.unverified.discard(height)
        self._planned[(height, Finality.PROVISIONAL)] = None

    def unverified_in(self, view: HeadView, start: int, end: int) -> list[int]:
        """高さ範囲内で `view` に含まれる、この実行で未照合の暫定headの高さ（昇順）。"""
        return sorted(
            height
            for height in self.unverified
            if start <= height <= end and view.includes(height, Finality.PROVISIONAL)
        )

    def _planned_facts(self, view: HeadView) -> list[BlockFact]:
        return [
            item.fact
            for (height, finality), item in self._planned.items()
            if item is not None and view.includes(height, finality)
        ]

    def _stored(self, rows: Iterable[tuple]) -> Iterator[BlockFact]:
        """計画で置き換える・外すheadを除いた保存済みhead。"""
        for row in rows:
            if (row[0], Finality(row[2])) in self._planned:
                continue
            fact = _fact(row)
            self.used[(fact.height, fact.finality)] = fact.block_revision_id
            yield fact

    def in_time(self, view: HeadView, start_ms: int, end_ms: int) -> list[BlockFact]:
        where, params = view.predicate()
        rows = self.connection.execute(
            _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms >= ? "
            "AND r.timestamp_utc_ms < ?",
            (self.generation_id, *params, start_ms, end_ms),
        )
        planned = (
            fact
            for fact in self._planned_facts(view)
            if fact.timestamp_utc_ms is not None and start_ms <= fact.timestamp_utc_ms < end_ms
        )
        return sorted((*self._stored(rows), *planned), key=lambda fact: fact.height)

    def in_heights(self, view: HeadView, start: int, end: int) -> list[BlockFact]:
        where, params = view.predicate()
        rows = self.connection.execute(
            _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND h.height BETWEEN ? AND ?",
            (self.generation_id, *params, start, end),
        )
        planned = (fact for fact in self._planned_facts(view) if start <= fact.height <= end)
        return sorted((*self._stored(rows), *planned), key=lambda fact: fact.height)

    def at(self, view: HeadView, height: int) -> BlockFact | None:
        found = self.in_heights(view, height, height)
        return found[0] if found else None

    def before_time(self, view: HeadView, timestamp_ms: int) -> BlockFact | None:
        """時刻が `timestamp_ms` より前の最後のhead。"""
        where, params = view.predicate()
        rows = self.connection.execute(
            _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms < ? "
            "ORDER BY r.timestamp_utc_ms DESC, h.height DESC",
            (self.generation_id, *params, timestamp_ms),
        )
        found = [
            fact
            for fact in self._planned_facts(view)
            if fact.timestamp_utc_ms is not None and fact.timestamp_utc_ms < timestamp_ms
        ]
        found.extend(islice(self._stored(rows), 1))
        return max(found, key=_time_order, default=None)

    def at_or_after_time(self, view: HeadView, timestamp_ms: int) -> BlockFact | None:
        """時刻が `timestamp_ms` 以後の最初のhead。"""
        where, params = view.predicate()
        rows = self.connection.execute(
            _FACT_SELECT + f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms >= ? "
            "ORDER BY r.timestamp_utc_ms, h.height",
            (self.generation_id, *params, timestamp_ms),
        )
        found = [
            fact
            for fact in self._planned_facts(view)
            if fact.timestamp_utc_ms is not None and fact.timestamp_utc_ms >= timestamp_ms
        ]
        found.extend(islice(self._stored(rows), 1))
        return min(found, key=_time_order, default=None)

    def transactions(self, blocks: Iterable[BlockFact]) -> dict[int, tuple[TxFact, ...]]:
        """明細を保存したブロック改訂の取引（統計入力）。"""
        result: dict[int, tuple[TxFact, ...]] = {}
        stored: dict[int, int] = {}
        for block in blocks:
            if not block.tx_stored:
                continue
            planned = self._planned.get((block.height, block.finality))
            if planned is not None:
                result[block.height] = planned.transactions
            else:
                stored[block.block_revision_id] = block.height
        return {**result, **_stored_transactions(self.connection, stored)}

    def head_times(self, start: int, end: int) -> dict[int, set[int]]:
        """高さ範囲のheadのUTC時刻。確定・暫定、計画の前後を問わない（影響する窓の決定用）。"""
        result: dict[int, set[int]] = {}
        for height, timestamp in self.connection.execute(
            "SELECT h.height, r.timestamp_utc_ms FROM block_heads h "
            "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
            "WHERE h.generation_id = ? AND h.height BETWEEN ? AND ? "
            "AND r.timestamp_utc_ms IS NOT NULL",
            (self.generation_id, start, end),
        ):
            result.setdefault(height, set()).add(timestamp)
        for (height, _), item in self._planned.items():
            if item is None or not start <= height <= end or item.fact.timestamp_utc_ms is None:
                continue
            result.setdefault(height, set()).add(item.fact.timestamp_utc_ms)
        return result

    def fixed(self, view: HeadView) -> BlockFact | None:
        """`view` の範囲にあり、同じ時刻の確定headをまだ採用していない固定F。

        高Fを採用しても時刻が不明か異なれば、明細の時刻だけで固定Fとの矛盾を打ち消さない。
        """
        fixed = self._fixed
        if fixed is None or not view.includes(fixed.height, Finality.FINALIZED):
            return None
        head = self.at(view, fixed.height)
        return fixed if head is None or head.timestamp_utc_ms != fixed.timestamp_utc_ms else None

    def _time_order(self, view: HeadView) -> _TimeOrder:
        """`view` の全headの時刻の索引。計画したheadを含む。計画が変わるまで使い回す。"""
        order = self._orders.get(view)
        if order is None:
            where, params = view.predicate()
            stored = (
                (row[0], row[1])
                for row in self.connection.execute(
                    "SELECT h.height, r.timestamp_utc_ms, h.finality FROM block_heads h "
                    "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
                    f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms IS NOT NULL "
                    "ORDER BY h.height",
                    (self.generation_id, *params),
                )
                if (row[0], Finality(row[2])) not in self._planned
            )
            planned = sorted(
                (fact.height, fact.timestamp_utc_ms)
                for fact in self._planned_facts(view)
                if fact.timestamp_utc_ms is not None
            )
            order = self._orders[view] = _TimeOrder(merge(stored, planned))
        return order

    def mark_ordered(self, view: HeadView) -> None:
        """`view` の全headの時刻が高さ順に増えていると確認できた。以後の照合で全headを読まない。"""
        self._ordered.add(view)

    def out_of_order(
        self, view: HeadView, low: int, high: int, start_ms: int, end_ms: int
    ) -> tuple[BlockFact, ...]:
        """窓（高 `low`〜`high`）より低いのに時刻が窓の後のhead、高いのに窓の前のhead。

        それぞれ最も低い高の1件。どちらもなければ、固定Fと、窓の時刻境界を挟んで順序が逆転する
        headの組を返す（なければ空）。固定Fは、逆転がなければ窓の中の時刻でも矛盾ではない（未取得の高）。
        高Fのheadの時刻が固定Fと異なり、その間に境界がある場合も、境界の前後を決められないので矛盾とする。
        """
        if view in self._ordered:
            return ()
        order = self._time_order(view)
        heights = {order.lowest_late(low, end_ms), order.lowest_early(high, start_ms)} - {None}
        fixed = self.fixed(view)
        if heights or fixed is None:
            return self._facts_at(view, heights)
        time = _time_order(fixed)[0]
        for boundary_ms in (start_ms, end_ms):
            other = (
                order.lowest_late(fixed.height + 1, boundary_ms)
                if time < boundary_ms
                else order.lowest_early(fixed.height - 1, boundary_ms)
            )
            if other is not None:
                return (*self._facts_at(view, (other,)), fixed)
        return ()

    def _facts_at(self, view: HeadView, heights: Iterable[int | None]) -> tuple[BlockFact, ...]:
        facts = (self.at(view, height) for height in heights if height is not None)
        return tuple(sorted((f for f in facts if f is not None), key=lambda fact: fact.height))

    def fixed_in_order(self, view: HeadView) -> bool:
        """固定Fの時刻が、高Fの明細と食い違わず、高さで前後のheadの時刻の間にあるか。

        固定Fを除く順序は別に確かめる。
        """
        fixed = self.fixed(view)
        if fixed is None:
            return True
        head = self.at(view, fixed.height)
        if head is not None and head.timestamp_utc_ms is not None:
            return False
        before, after = self.surrounding_times(view, fixed.height, fixed.height)
        time = _time_order(fixed)[0]
        return (
            (before is None or before < time)
            and (after is None or time < after)
            and all(
                fact.timestamp_utc_ms is None
                or (fact.height < fixed.height) is (fact.timestamp_utc_ms < time)
                for fact in self._planned_facts(view)
            )
        )

    def ordered(self, view: HeadView, start: int, end: int) -> bool:
        """高さ範囲と、その外側で最も近い高のheadの時刻が、高さ順に増えているか。"""
        before, after = self.surrounding_times(view, start, end)
        times = [
            fact.timestamp_utc_ms
            for fact in self.in_heights(view, start, end)
            if fact.timestamp_utc_ms is not None
        ]
        sequence = [t for t in (before, *times, after) if t is not None]
        return all(a < b for a, b in zip(sequence, sequence[1:], strict=False))

    def reversed_times(self, view: HeadView, start: int, end: int) -> set[int]:
        """`start` 以上の高の最も早い時刻と、`end` 以下の高の最も遅い時刻。照合に使う固定Fの時刻も含む。"""
        fixed = self.fixed(view)
        times = self._time_order(view).extremes(start, end)
        return times if fixed is None else times | {_time_order(fixed)[0]}

    def spans_crossing(
        self, view: HeadView, ranges: Iterable[HeightRange]
    ) -> list[tuple[int | None, int | None]]:
        """高さ範囲を挟む、時刻順で隣り合うhead同士の時刻の区間（連続する区間は結合、Noneは無制限）。

        最初のheadの前は高1から、最後のheadの後はそのheadの高さまでとする。時刻順と高さ順が一致すれば範囲の
        前後の区間だけになるが、逆転していれば離れた区間も含む。全headを時刻順に読む。
        """
        targets = tuple(ranges)
        if not targets:
            return []
        where, params = view.predicate()
        stored = (
            (row[0], row[1])
            for row in self.connection.execute(
                "SELECT r.timestamp_utc_ms, h.height, h.finality FROM block_heads h "
                "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
                f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms IS NOT NULL "
                "ORDER BY r.timestamp_utc_ms, h.height",
                (self.generation_id, *params),
            )
            if (row[1], Finality(row[2])) not in self._planned
        )
        planned = sorted(
            (fact.timestamp_utc_ms, fact.height)
            for fact in self._planned_facts(view)
            if fact.timestamp_utc_ms is not None
        )
        result: list[tuple[int | None, int | None]] = []
        time: int | None = None
        height = 1
        for next_time, next_height in (*merge(stored, planned), (None, None)):
            other = height if next_height is None else next_height
            low, high = min(height, other), max(height, other)
            if any(low <= item.end and item.start <= high for item in targets):
                if result and time is not None and result[-1][1] == time:
                    result[-1] = (result[-1][0], next_time)
                else:
                    result.append((time, next_time))
            time, height = next_time, other
        return result

    def surrounding_times(
        self, view: HeadView, start: int, end: int
    ) -> tuple[int | None, int | None]:
        """`view` に含まれ、高さ範囲の外側で最も近い、UTC時刻が既知のheadの時刻（前、後）。"""
        where, params = view.predicate()
        times: list[int | None] = []
        for condition, height in (
            ("h.height < ? ORDER BY h.height DESC", start),
            ("h.height > ? ORDER BY h.height", end),
        ):
            row = self.connection.execute(
                "SELECT r.timestamp_utc_ms FROM block_heads h "
                "JOIN block_revisions r ON r.block_revision_id = h.block_revision_id "
                f"WHERE h.generation_id = ? AND {where} AND r.timestamp_utc_ms IS NOT NULL "
                f"AND {condition} LIMIT 1",
                (self.generation_id, *params, height),
            ).fetchone()
            times.append(None if row is None else row[0])
        return times[0], times[1]


def _time_order(fact: BlockFact) -> tuple[int, int]:
    assert fact.timestamp_utc_ms is not None
    return fact.timestamp_utc_ms, fact.height


def verify_heads(
    connection: sqlite3.Connection,
    generation_id: bytes,
    used: Mapping[tuple[int, Finality], int],
) -> None:
    """統計入力に使った改訂が、現在も採用headであることを照合する。"""
    for (height, finality), revision_id in used.items():
        if head_revision_id(connection, generation_id, height, finality) != revision_id:
            raise AdoptionConflict("input_changed")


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


def _stored_transactions(
    connection: sqlite3.Connection, stored: Mapping[int, int]
) -> dict[int, tuple[TxFact, ...]]:
    """改訂ID→高さの対応から、保存済み明細を高さ別に読む。"""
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
