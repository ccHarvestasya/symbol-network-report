"""新規DBの初期化と開発DBの再初期化（保存設計2.5、運用設計4.1）。

初期化は保守ゲート排他の下で、新規ファイルだけを対象に行う。既存のDB・WAL・SHMは上書きしない。
現行コードは開発スキーマだけを作成し、正式application_idのDBは作らない（Phase 08で切り替える）。
"""

import os
import sqlite3
from pathlib import Path

from ..core.identifiers import new_uuid
from ..core.paths import PRIVATE_FILE_MODE, ensure_private_directory
from ..core.timeutil import now_utc_ms
from .connection import DEFAULT_BUSY_TIMEOUT_MS, configure_writer, connect_file
from .errors import DatabaseExists, DatabaseUnavailable, SchemaMismatch, StorageError
from .locking import MaintenanceLock
from .schema import (
    DEVELOPMENT_APPLICATION_ID,
    SchemaState,
    apply_statements,
    current_schema,
    inspect_schema,
)
from .transaction import write_transaction

_COMPANION_SUFFIXES = ("-wal", "-shm", "-journal")


def _companions(path: Path) -> tuple[Path, ...]:
    return tuple(path.with_name(path.name + suffix) for suffix in _COMPANION_SUFFIXES)


def _require_maintenance(lock: MaintenanceLock) -> None:
    if type(lock) is not MaintenanceLock or not lock.held:
        raise StorageError("maintenance_lock_required")


def initialize_database(path: Path, lock: MaintenanceLock) -> str:
    """新規の開発DBを作成し、DDL正本・DB識別・スキーマ版・incarnationを1トランザクションで適用する。

    戻り値は生成したincarnation。失敗時はこの呼出しで作成したファイルだけを削除する。
    """
    _require_maintenance(lock)
    ensure_private_directory(path.parent)
    if any(companion.exists() for companion in _companions(path)):
        raise DatabaseExists("database_companion_exists")
    try:
        descriptor = os.open(
            path,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            PRIVATE_FILE_MODE,
        )
    except FileExistsError:
        raise DatabaseExists("database_exists") from None
    os.close(descriptor)
    try:
        return _initialize_created_file(path)
    except BaseException:
        for created in (path, *_companions(path)):
            created.unlink(missing_ok=True)
        raise


def _initialize_created_file(path: Path) -> str:
    definition = current_schema()
    incarnation = new_uuid()
    connection = connect_file(path, "rw")
    try:
        mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            raise DatabaseUnavailable("journal_mode_not_wal")
        configure_writer(connection, DEFAULT_BUSY_TIMEOUT_MS)
        if inspect_schema(connection) is not SchemaState.EMPTY:
            raise SchemaMismatch(SchemaState.FOREIGN.value)
        with write_transaction(connection):
            connection.execute(f"PRAGMA application_id = {DEVELOPMENT_APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version = {definition.version}")
            # executescript()は保留中のトランザクションを暗黙にコミットし得るため、1文ずつ実行する。
            apply_statements(connection, definition)
            if not connection.in_transaction:
                raise DatabaseUnavailable("initialization_transaction_lost")
            connection.execute(
                "INSERT INTO schema_migrations (version, migration_id, checksum, applied_at_ms) "
                "VALUES (?, ?, ?, ?)",
                (definition.version, definition.migration_id, definition.checksum, now_utc_ms()),
            )
            connection.execute(
                "INSERT INTO reference_state (singleton, incarnation, data_revision, last_change_seq)"
                " VALUES (1, ?, 0, 0)",
                (incarnation,),
            )
        if inspect_schema(connection) is not SchemaState.CURRENT:
            raise DatabaseUnavailable("initialization_not_verified")
    except sqlite3.Error:
        raise DatabaseUnavailable("initialization_failed") from None
    finally:
        connection.close()
    return incarnation


def reset_development_database(path: Path, lock: MaintenanceLock) -> str:
    """使い捨ての開発DBを削除して現行DDLで再初期化する。

    開発application_idのDBだけを対象とし、正式DB・未知DB・空でない非Report DBは拒否する。
    """
    _require_maintenance(lock)
    connection = connect_file(path, "rw")
    try:
        state = inspect_schema(connection)
        if state not in (SchemaState.CURRENT, SchemaState.DEVELOPMENT_INCOMPATIBLE):
            raise SchemaMismatch(state.value)
        application_id = connection.execute("PRAGMA application_id").fetchone()[0]
        if application_id != DEVELOPMENT_APPLICATION_ID:
            raise SchemaMismatch(SchemaState.FOREIGN.value)
        # 他の接続がないことは保守ゲート排他で保証済み。WALを本体へ反映してから一式を削除する。
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.Error:
        raise DatabaseUnavailable("database_unreadable") from None
    finally:
        connection.close()
    for target in (path, *_companions(path)):
        target.unlink(missing_ok=True)
    return initialize_database(path, lock)
