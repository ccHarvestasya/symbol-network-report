"""共通fixture。SQLiteは一時ディレクトリ内の実DB、ロックは一時ディレクトリ内の実ファイルを使う。"""

import os
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from symbol_network_report.core.paths import ReportPaths
from symbol_network_report.storage.connection import open_writer
from symbol_network_report.storage.initialize import initialize_database
from symbol_network_report.storage.locking import (
    ensure_lock_files,
    maintenance_session,
    writer_session,
)


@pytest.fixture
def report_paths(tmp_path: Path) -> ReportPaths:
    """一時HOME配下の固定配置。実ユーザーのHOMEには触れない。"""
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    return ReportPaths.for_home(home)


@pytest.fixture
def locks_dir(report_paths: ReportPaths) -> Path:
    ensure_lock_files(report_paths.locks_dir)
    return report_paths.locks_dir


@pytest.fixture
def database(report_paths: ReportPaths, locks_dir: Path) -> Path:
    """現行の開発スキーマで初期化済みの一時DB。"""
    with maintenance_session(locks_dir) as lock:
        initialize_database(report_paths.database_file, lock)
    return report_paths.database_file


@pytest.fixture
def writer(database: Path, locks_dir: Path) -> Iterator[sqlite3.Connection]:
    """writer排他を保持した書込み接続。"""
    with writer_session(locks_dir) as lock:
        connection = open_writer(database, lock)
        try:
            yield connection
        finally:
            connection.close()


@pytest.fixture
def write_file(tmp_path: Path) -> Callable[..., Path]:
    """指定権限でテキストファイルを作成する。"""

    def write(name: str, text: str, mode: int = 0o600) -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)
        return path

    return write
