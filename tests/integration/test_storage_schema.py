import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from symbol_network_report.storage import schema as schema_module
from symbol_network_report.storage.connection import (
    check_sqlite_version,
    open_reader,
    open_writer,
)
from symbol_network_report.storage.errors import (
    DatabaseExists,
    DatabaseUnavailable,
    SchemaMismatch,
    SqliteVersionError,
    StorageError,
)
from symbol_network_report.storage.initialize import (
    initialize_database,
    reset_development_database,
)
from symbol_network_report.storage.locking import maintenance_session, writer_session
from symbol_network_report.storage.schema import (
    DEVELOPMENT_APPLICATION_ID,
    RELEASE_APPLICATION_ID,
    SchemaState,
    current_schema,
    inspect_schema,
)


def raw(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path, autocommit=True)


def test_initialized_database_is_identified_as_development(database):
    """初期化DBが開発application_id・開発版・DDLチェックサム・WALを持つこと。"""
    connection = raw(database)
    try:
        assert connection.execute("PRAGMA application_id").fetchone()[0] == (
            DEVELOPMENT_APPLICATION_ID
        )
        assert connection.execute("PRAGMA user_version").fetchone()[0] == current_schema().version
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        rows = connection.execute("SELECT version, migration_id, checksum FROM schema_migrations")
        definition = current_schema()
        assert rows.fetchall() == [
            (definition.version, definition.migration_id, definition.checksum)
        ]
        state = connection.execute(
            "SELECT incarnation, data_revision, last_change_seq FROM reference_state"
        )
        incarnation, revision, seq = state.fetchone()
        assert len(incarnation) == 36 and (revision, seq) == (0, 0)
        assert inspect_schema(connection) is SchemaState.CURRENT
    finally:
        connection.close()


def test_database_and_directory_are_owner_only(database):
    """DBファイルは0600、データディレクトリは0700で作られること。"""
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
    assert stat.S_IMODE(database.parent.stat().st_mode) == 0o700


def test_ddl_is_loaded_from_single_package_resource():
    """DDL正本がパッケージ内のSQLリソースから読み込まれ、STRICT表であること。"""
    definition = current_schema()
    assert [name for name, _ in definition.statements] == list(schema_module.DDL_RESOURCES)
    assert all("STRICT" in text for _, text in definition.statements)
    assert all("BEGIN" not in text and "COMMIT" not in text for _, text in definition.statements)


def test_initialize_refuses_existing_database(database, locks_dir):
    """既存DBを上書き初期化しないこと。"""
    before = database.read_bytes()
    with maintenance_session(locks_dir) as lock, pytest.raises(DatabaseExists):
        initialize_database(database, lock)
    assert database.read_bytes() == before


def test_initialize_refuses_foreign_file(report_paths, locks_dir):
    """Report以外のファイルや空ファイルが置かれていても上書きしないこと。"""
    path = report_paths.database_file
    path.parent.mkdir(mode=0o700, parents=True)
    other = raw(path)
    other.execute("CREATE TABLE other (x INTEGER)")
    other.close()
    with maintenance_session(locks_dir) as lock, pytest.raises(DatabaseExists):
        initialize_database(path, lock)
    assert inspect_schema(raw(path)) is SchemaState.FOREIGN


def test_initialize_refuses_stale_wal(report_paths, locks_dir):
    """別DBのWALが残る場所では初期化しないこと（WAL/SHMを混ぜない）。"""
    path = report_paths.database_file
    path.parent.mkdir(mode=0o700, parents=True)
    wal = path.with_name(path.name + "-wal")
    wal.write_bytes(b"stale")
    with maintenance_session(locks_dir) as lock, pytest.raises(DatabaseExists):
        initialize_database(path, lock)
    assert not path.exists() and wal.read_bytes() == b"stale"


def test_initialize_requires_maintenance_lock(report_paths, locks_dir):
    """保守ゲート排他なしでは初期化できず、writer排他だけでも不可であること。"""
    with writer_session(locks_dir) as writer_lock, pytest.raises(StorageError):
        initialize_database(report_paths.database_file, writer_lock)  # type: ignore[arg-type]
    assert not report_paths.database_file.exists()


def test_failed_initialization_is_atomic_and_cleans_up(report_paths, locks_dir, monkeypatch):
    """DDL途中で失敗した初期化はロールバックされ、作成したファイルを残さないこと。"""
    definition = current_schema()
    broken = schema_module.SchemaDefinition(
        definition.migration_id,
        definition.version,
        definition.checksum,
        (*definition.statements, ("broken.sql", "CREATE TABLE broken (x NOPE) STRICT;")),
    )
    monkeypatch.setattr("symbol_network_report.storage.initialize.current_schema", lambda: broken)
    with maintenance_session(locks_dir) as lock, pytest.raises(DatabaseUnavailable):
        initialize_database(report_paths.database_file, lock)
    assert not report_paths.database_file.exists()
    assert list(report_paths.data_dir.iterdir()) == []


_CRASH_AFTER_DDL = """
import os
import sys
from pathlib import Path

from symbol_network_report.storage import initialize
from symbol_network_report.storage.locking import maintenance_session


def crash(*_args, **_kwargs):
    # DDL適用後・migration記録の前にプロセスが終了した状況を再現する（後始末も走らない）。
    os._exit(17)


initialize.now_utc_ms = crash
with maintenance_session(Path(sys.argv[2])) as lock:
    initialize.initialize_database(Path(sys.argv[1]), lock)
"""


def test_initialization_crash_after_ddl_commits_nothing(report_paths, locks_dir):
    """DDL適用後・初期化完了前にプロセスが終了しても、DDL・DB識別が確定しないこと。

    executescript()の暗黙コミットがあれば、残ったファイルが部分スキーマを持ち、再初期化できなくなる。
    """
    path = report_paths.database_file
    result = subprocess.run(
        [sys.executable, "-c", _CRASH_AFTER_DDL, str(path), str(locks_dir)],
        check=False,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 17, result.stderr
    assert path.exists()
    connection = raw(path)
    try:
        assert inspect_schema(connection) is SchemaState.EMPTY
        assert connection.execute("PRAGMA application_id").fetchone()[0] == 0
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()[0] == 0
    finally:
        connection.close()


def test_ddl_is_applied_inside_caller_transaction(report_paths, locks_dir, monkeypatch):
    """DDLの各文が初期化トランザクション内で実行され、途中で確定しないこと。"""
    from symbol_network_report.storage import initialize as initialize_module

    observed: list[bool] = []
    original = initialize_module.apply_statements

    def checked(connection, definition):
        observed.append(connection.in_transaction)
        original(connection, definition)
        observed.append(connection.in_transaction)
        raise RuntimeError("stop_after_ddl")

    monkeypatch.setattr(initialize_module, "apply_statements", checked)
    with maintenance_session(locks_dir) as lock, pytest.raises(RuntimeError):
        initialize_database(report_paths.database_file, lock)
    assert observed == [True, True]
    assert not report_paths.database_file.exists()


def test_reader_does_not_create_missing_database(report_paths):
    """参照接続は不存在DBを作成しないこと。"""
    with pytest.raises(DatabaseUnavailable):
        open_reader(report_paths.database_file)
    assert not report_paths.database_file.exists()


def test_reader_is_query_only(database):
    """参照接続ではquery_only・foreign_keysが有効で、書込みが拒否されること。"""
    connection = open_reader(database)
    try:
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("UPDATE reference_state SET data_revision = 1")
        # query_onlyを外してもmode=roのため書き込めない（二重の機能境界）。
        connection.execute("PRAGMA query_only = 0")
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("UPDATE reference_state SET data_revision = 1")
    finally:
        connection.close()


def test_reader_busy_timeout_is_capped(database):
    """参照接続のbusy待機は最大1秒に抑えられること。"""
    connection = open_reader(database, busy_timeout_ms=60_000)
    try:
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 1000
    finally:
        connection.close()


def test_writer_settings(writer):
    """writer接続がWAL・synchronous=FULL・foreign_keys=ON・busy_timeout=5000で開かれること。"""
    pragmas = {
        name: writer.execute(f"PRAGMA {name}").fetchone()[0]
        for name in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout")
    }
    assert pragmas == {
        "journal_mode": "wal",
        "synchronous": 2,
        "foreign_keys": 1,
        "busy_timeout": 5000,
    }


def test_writer_requires_held_writer_lock(database, locks_dir):
    """writer排他を保持していない・解放済みのトークンでは書込み接続を開けないこと。"""
    with writer_session(locks_dir) as lock:
        pass
    with pytest.raises(StorageError):
        open_writer(database, lock)
    with pytest.raises(StorageError):
        open_writer(database, object())  # type: ignore[arg-type]


def test_strict_tables_reject_wrong_types(writer):
    """STRICT表が型違いの値（INTEGER列への文字列）を拒否すること。"""
    with pytest.raises(sqlite3.IntegrityError):
        writer.execute("INSERT INTO schema_migrations VALUES ('x', 'id', zeroblob(32), 0)")


@pytest.mark.parametrize(
    ("mutate", "state"),
    [
        (f"PRAGMA application_id = {RELEASE_APPLICATION_ID}", SchemaState.RELEASE_UNSUPPORTED),
        ("PRAGMA application_id = 1234", SchemaState.FOREIGN),
        ("PRAGMA user_version = 999", SchemaState.DEVELOPMENT_INCOMPATIBLE),
        (
            "UPDATE schema_migrations SET checksum = zeroblob(32)",
            SchemaState.DEVELOPMENT_INCOMPATIBLE,
        ),
        ("CREATE TABLE extra (x INTEGER) STRICT", SchemaState.DEVELOPMENT_INCOMPATIBLE),
        ("DROP TABLE reference_state", SchemaState.DEVELOPMENT_INCOMPATIBLE),
    ],
)
def test_schema_mismatch_blocks_reader_and_writer(database, locks_dir, mutate, state):
    """正式DB・未知DB・版/チェックサム/表定義が異なる開発DBを参照・書込みとも拒否すること。"""
    connection = raw(database)
    connection.execute(mutate)
    connection.close()
    with pytest.raises(SchemaMismatch) as caught:
        open_reader(database)
    assert caught.value.state == state.value
    with writer_session(locks_dir) as lock, pytest.raises(SchemaMismatch):
        open_writer(database, lock)


@pytest.mark.parametrize("version", [2, 3, 4, 5, 6])
def test_previous_development_version_is_incompatible(
    report_paths, locks_dir, monkeypatch, version
):
    """保存形式変更前の開発DB（版2〜6）を、DDLが同じでも版だけで非互換として拒否すること。"""
    path = report_paths.database_file
    current_schema.cache_clear()
    try:
        with monkeypatch.context() as patch, maintenance_session(locks_dir) as lock:
            patch.setattr(schema_module, "DEVELOPMENT_SCHEMA_VERSION", version)
            initialize_database(path, lock)
    finally:
        current_schema.cache_clear()
    before = path.read_bytes()
    connection = raw(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == version
        # 表・索引の定義は現行と同じなので、版だけが保存形式の違いを示す。
        assert schema_module._schema_objects(connection) == schema_module.expected_schema_objects()
        assert inspect_schema(connection) is SchemaState.DEVELOPMENT_INCOMPATIBLE
    finally:
        connection.close()
    with pytest.raises(SchemaMismatch) as caught:
        open_reader(path)
    assert caught.value.state == SchemaState.DEVELOPMENT_INCOMPATIBLE.value
    with writer_session(locks_dir) as lock, pytest.raises(SchemaMismatch) as caught:
        open_writer(path, lock)
    assert caught.value.state == SchemaState.DEVELOPMENT_INCOMPATIBLE.value
    assert path.read_bytes() == before  # 判定だけで、削除・再初期化・移行をしない


def test_checksum_covers_ddl_text(monkeypatch):
    """DDL本文が変われば開発スキーマのチェックサムも変わること。"""
    original = current_schema().checksum
    current_schema.cache_clear()
    try:
        monkeypatch.setattr(schema_module, "DDL_RESOURCES", ("common.sql", "common.sql"))
        assert current_schema().checksum != original
    finally:
        current_schema.cache_clear()


def test_reset_development_database(database, locks_dir):
    """開発DBは保守排他下で再初期化でき、incarnationが新しくなること。"""
    before = raw(database).execute("SELECT incarnation FROM reference_state").fetchone()[0]
    with maintenance_session(locks_dir) as lock:
        after = reset_development_database(database, lock)
    assert after != before
    assert inspect_schema(raw(database)) is SchemaState.CURRENT


@pytest.mark.parametrize("application_id", [RELEASE_APPLICATION_ID, 0x12345678])
def test_reset_refuses_release_and_foreign_databases(database, locks_dir, application_id):
    """正式DB・未知DBは開発用の再初期化で上書きしないこと。"""
    connection = raw(database)
    connection.execute(f"PRAGMA application_id = {application_id}")
    connection.close()
    before = database.read_bytes()
    with maintenance_session(locks_dir) as lock, pytest.raises(SchemaMismatch):
        reset_development_database(database, lock)
    assert database.read_bytes() == before


def test_sqlite_version_requirement():
    """SQLite 3.37未満を拒否し、実行環境は要件を満たすこと。"""
    check_sqlite_version()
    with pytest.raises(SqliteVersionError):
        check_sqlite_version((3, 36, 9))
