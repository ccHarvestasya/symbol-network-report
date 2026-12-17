"""DDL正本・DB識別・スキーマ版判定（保存設計2.5）。

DDL・索引の正本はパッケージ内 `storage/sql/` の版管理済みSQLリソース集合だけとし、初期化・試験で同じ
正本を使う。正式リリース（Phase 08）までは開発専用application_idと開発スキーマ版でDBを識別し、
開発版同士の互換性は保証しない。

切替規則:
- 開発中に担当PhaseがDDLを追加・変更したら `DDL_RESOURCES` を更新し `DEVELOPMENT_SCHEMA_VERSION` を増やす。
  DDLチェックサムも照合するため、版の増やし忘れも非互換として検出する。開発DBは移行せず使い捨てで再初期化する。
- DDLが同じでも、保存する中間値等の形式に互換性がなくなる変更では版を増やす（チェックサムでは検出できない）。
- Phase 08で全DDL・チェックサムを確定し、正式application_id（0x534E5250）とuser_version=1の
  初期化へ切り替える。開発DBを正式DBへ暗黙昇格させない。以後は追記型の明示移行とする。
"""

import re
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import resources

from ..core.canonical import CanonicalContent
from .errors import SchemaMismatch

RELEASE_APPLICATION_ID = 0x534E5250  # "SNRP"
DEVELOPMENT_APPLICATION_ID = 0x534E5244  # "SNRD"
DEVELOPMENT_SCHEMA_VERSION = 6
DDL_RESOURCES: tuple[str, ...] = ("common.sql", "chain.sql", "aggregate.sql")


class SchemaState(StrEnum):
    EMPTY = "empty"
    """application_id・user_versionが0でスキーマオブジェクトがない新規ファイル。"""
    CURRENT = "current"
    """現行コードの開発スキーマ（版・チェックサム・オブジェクト定義が一致）。"""
    DEVELOPMENT_INCOMPATIBLE = "development_incompatible"
    """別版の開発DB。移行せず再初期化の対象。"""
    RELEASE_UNSUPPORTED = "release_unsupported"
    """正式application_idのDB。現行の開発コードは扱わない。"""
    FOREIGN = "foreign"
    """Report以外のDB、または識別できないDB。初期化し直さない。"""


# DDL正本に書いてはならない文。初期化の1トランザクションを途中で確定・離脱させるものを拒否する。
_FORBIDDEN_STATEMENT = re.compile(
    r"(?:BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE|ATTACH|DETACH|VACUUM|PRAGMA)\b",
    re.IGNORECASE,
)
_LEADING_COMMENTS = re.compile(r"(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.DOTALL)


def split_statements(text: str) -> tuple[str, ...]:
    """DDLリソースを1文ずつに分割する。

    `executescript()` は接続設定によって保留中のトランザクションを暗黙にコミットし、スクリプト内の
    トランザクション制御文もそのまま実行するため使わない。各文は呼出側のトランザクション内で
    `execute()` する。トランザクション制御・DB付替え・PRAGMAを含むDDLは `SchemaMismatch` で拒否する。
    """
    statements: list[str] = []
    *pieces, trailing = text.split(";")
    pending = ""
    for piece in pieces:
        pending += piece + ";"
        if not sqlite3.complete_statement(pending):
            continue
        body = pending[_LEADING_COMMENTS.match(pending).end() :]  # type: ignore[union-attr]
        if body.strip(" \t\r\n;"):
            if _FORBIDDEN_STATEMENT.match(body):
                raise SchemaMismatch("ddl_statement_forbidden")
            statements.append(body)
        pending = ""
    trailing = pending + trailing
    if trailing[_LEADING_COMMENTS.match(trailing).end() :].strip():  # type: ignore[union-attr]
        raise SchemaMismatch("ddl_statement_incomplete")
    return tuple(statements)


def apply_statements(connection: sqlite3.Connection, definition: SchemaDefinition) -> None:
    """DDL正本を呼出側の現在のトランザクション内で適用する。"""
    for _, text in definition.statements:
        for statement in split_statements(text):
            connection.execute(statement)


@dataclass(frozen=True, slots=True)
class SchemaDefinition:
    migration_id: str
    version: int
    checksum: bytes
    statements: tuple[tuple[str, str], ...]


@cache
def current_schema() -> SchemaDefinition:
    """パッケージ内のDDL正本を読み込み、版とチェックサムを求める。"""
    package = resources.files(__package__).joinpath("sql")
    statements = tuple(
        (name, package.joinpath(name).read_text(encoding="utf-8")) for name in DDL_RESOURCES
    )
    content = CanonicalContent.create(
        "schema",
        {
            "application_id": DEVELOPMENT_APPLICATION_ID,
            "version": DEVELOPMENT_SCHEMA_VERSION,
            "resources": [[name, text.encode("utf-8")] for name, text in statements],
        },
    )
    return SchemaDefinition(
        migration_id=f"development-{DEVELOPMENT_SCHEMA_VERSION}",
        version=DEVELOPMENT_SCHEMA_VERSION,
        checksum=content.digest,
        statements=statements,
    )


def _schema_objects(connection: sqlite3.Connection) -> frozenset[tuple[str, str, str, str]]:
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return frozenset((row[0], row[1], row[2], row[3] or "") for row in rows)


@cache
def expected_schema_objects() -> frozenset[tuple[str, str, str, str]]:
    """DDL正本を一時メモリDBへ適用して得たスキーマオブジェクト定義。"""
    connection = sqlite3.connect(":memory:", autocommit=True)
    try:
        apply_statements(connection, current_schema())
        return _schema_objects(connection)
    finally:
        connection.close()


def inspect_schema(connection: sqlite3.Connection) -> SchemaState:
    """DBの識別とスキーマ版を判定する。DBを変更しない。"""
    application_id = connection.execute("PRAGMA application_id").fetchone()[0]
    user_version = connection.execute("PRAGMA user_version").fetchone()[0]
    objects = _schema_objects(connection)
    if application_id == 0 and user_version == 0 and not objects:
        return SchemaState.EMPTY
    if application_id == RELEASE_APPLICATION_ID:
        return SchemaState.RELEASE_UNSUPPORTED
    if application_id != DEVELOPMENT_APPLICATION_ID:
        return SchemaState.FOREIGN
    definition = current_schema()
    if user_version != definition.version or objects != expected_schema_objects():
        return SchemaState.DEVELOPMENT_INCOMPATIBLE
    rows = connection.execute(
        "SELECT version, migration_id, checksum FROM schema_migrations ORDER BY version"
    ).fetchall()
    if rows != [(definition.version, definition.migration_id, definition.checksum)]:
        return SchemaState.DEVELOPMENT_INCOMPATIBLE
    return SchemaState.CURRENT


def require_current_schema(connection: sqlite3.Connection) -> None:
    state = inspect_schema(connection)
    if state is not SchemaState.CURRENT:
        raise SchemaMismatch(state.value)
