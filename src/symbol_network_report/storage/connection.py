"""SQLite接続モード（保存設計2.4/2.5、参照設計5.4）。

writerは `mode=rw`（作成しない）でWAL・`synchronous=FULL`・`foreign_keys=ON` を設定して確認する。
readerは `mode=ro`・`query_only=ON` で開き、DB作成・モード変更・チェックポイントを行わない。
`immutable=1` は使わない。接続は `autocommit=True` とし、トランザクションは `storage.transaction` で明示する。
"""

import sqlite3
from pathlib import Path

from .errors import DatabaseUnavailable, SqliteVersionError, StorageError
from .locking import WriterLock
from .schema import require_current_schema

MIN_SQLITE_VERSION = (3, 37, 0)
DEFAULT_BUSY_TIMEOUT_MS = 5000
READER_MAX_BUSY_TIMEOUT_MS = 1000
WAL_AUTOCHECKPOINT_PAGES = 1000


def check_sqlite_version(version: tuple[int, int, int] = sqlite3.sqlite_version_info) -> None:
    """STRICTテーブルに必要なSQLite 3.37以上か確認する。"""
    if tuple(version) < MIN_SQLITE_VERSION:
        raise SqliteVersionError("sqlite_version_unsupported")


def database_uri(path: Path, mode: str) -> str:
    """パスをURIへ安全に変換する（`?`・`#` 等は百分率符号化される）。"""
    if mode not in ("ro", "rw"):
        raise ValueError("unsupported mode")
    return f"{path.absolute().as_uri()}?mode={mode}"


def connect_file(path: Path, mode: str) -> sqlite3.Connection:
    """設定・スキーマ検証前の接続。初期化・再初期化以外は `open_writer`・`open_reader` を使う。"""
    check_sqlite_version()
    try:
        connection = sqlite3.connect(database_uri(path, mode), uri=True, autocommit=True, timeout=0)
    except sqlite3.Error:
        raise DatabaseUnavailable("database_open_failed") from None
    if hasattr(connection, "enable_load_extension"):
        connection.enable_load_extension(False)
    return connection


def _pragma(connection: sqlite3.Connection, name: str) -> object:
    row = connection.execute(f"PRAGMA {name}").fetchone()
    return None if row is None else row[0]


def _set_and_verify(
    connection: sqlite3.Connection, name: str, value: int, expected: object
) -> None:
    connection.execute(f"PRAGMA {name} = {int(value)}")
    if _pragma(connection, name) != expected:
        raise DatabaseUnavailable(f"pragma_not_applied:{name}")


def configure_writer(connection: sqlite3.Connection, busy_timeout_ms: int) -> None:
    """writer接続の設定を適用し、読み戻して確認する。WALは初期化時に設定済みであることを確認する。"""
    if str(_pragma(connection, "journal_mode")).lower() != "wal":
        raise DatabaseUnavailable("journal_mode_not_wal")
    _set_and_verify(connection, "synchronous", 2, 2)  # 2 = FULL
    _set_and_verify(connection, "foreign_keys", 1, 1)
    _set_and_verify(connection, "trusted_schema", 0, 0)
    _set_and_verify(connection, "busy_timeout", busy_timeout_ms, busy_timeout_ms)
    _set_and_verify(
        connection, "wal_autocheckpoint", WAL_AUTOCHECKPOINT_PAGES, WAL_AUTOCHECKPOINT_PAGES
    )


def _busy_timeout(value: int, maximum: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid busy timeout")
    return min(value, maximum)


def open_writer(
    path: Path, lock: WriterLock, busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS
) -> sqlite3.Connection:
    """共通writer排他の保持を前提に、現行スキーマの既存DBを書込み用に開く。

    `busy_timeout_ms` は実行予算の残り時間で呼出側が抑える。DBが無い場合は作成しない。
    """
    if type(lock) is not WriterLock or not lock.held:
        raise StorageError("writer_lock_required")
    busy = _busy_timeout(busy_timeout_ms, DEFAULT_BUSY_TIMEOUT_MS)
    connection = connect_file(path, "rw")
    try:
        require_current_schema(connection)
        configure_writer(connection, busy)
    except sqlite3.DatabaseError:
        connection.close()
        raise DatabaseUnavailable("database_unreadable") from None
    except BaseException:
        connection.close()
        raise
    return connection


def open_reader(
    path: Path, busy_timeout_ms: int = READER_MAX_BUSY_TIMEOUT_MS
) -> sqlite3.Connection:
    """読取り専用接続を開く。参照CLIは事前に `reader_session` で保守ゲートと参照枠を取得する。

    busy待機は最大1秒かつ呼出側の残予算以内（参照設計5.2）。
    """
    busy = _busy_timeout(busy_timeout_ms, READER_MAX_BUSY_TIMEOUT_MS)
    connection = connect_file(path, "ro")
    try:
        _set_and_verify(connection, "query_only", 1, 1)
        _set_and_verify(connection, "foreign_keys", 1, 1)
        _set_and_verify(connection, "trusted_schema", 0, 0)
        _set_and_verify(connection, "busy_timeout", busy, busy)
        require_current_schema(connection)
    except sqlite3.DatabaseError:
        connection.close()
        raise DatabaseUnavailable("database_unreadable") from None
    except BaseException:
        connection.close()
        raise
    return connection
