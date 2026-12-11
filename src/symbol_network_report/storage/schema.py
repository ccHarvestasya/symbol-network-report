"""DDL正本・DB識別・スキーマ版判定（保存設計2.5）。

DDL・索引の正本はパッケージ内 `storage/sql/` の版管理済みSQLリソース集合だけとし、初期化・試験で同じ
正本を使う。正式リリース（Phase 08）までは開発専用application_idと開発スキーマ版でDBを識別し、
開発版同士の互換性は保証しない。

切替規則:
- 開発中に担当PhaseがDDLを追加・変更したら `DDL_RESOURCES` を更新し `DEVELOPMENT_SCHEMA_VERSION` を増やす。
  DDLチェックサムも照合するため、版の増やし忘れも非互換として検出する。開発DBは移行せず使い捨てで再初期化する。
- Phase 08で全DDL・チェックサムを確定し、正式application_id（0x534E5250）とuser_version=1の
  初期化へ切り替える。開発DBを正式DBへ暗黙昇格させない。以後は追記型の明示移行とする。
"""

import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import resources

from ..core.canonical import CanonicalContent
from .errors import SchemaMismatch

RELEASE_APPLICATION_ID = 0x534E5250  # "SNRP"
DEVELOPMENT_APPLICATION_ID = 0x534E5244  # "SNRD"
DEVELOPMENT_SCHEMA_VERSION = 1
DDL_RESOURCES: tuple[str, ...] = ("common.sql",)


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
        for _, text in current_schema().statements:
            connection.executescript(text)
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
