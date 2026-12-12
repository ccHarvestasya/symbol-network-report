import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from symbol_network_report.core.paths import (
    APP_NAME,
    UnsafePathError,
    ensure_private_directory,
)
from symbol_network_report.storage.locking import ensure_lock_files


@pytest.fixture
def common_umask() -> Iterator[None]:
    """一般的なumask 022の下で作成させる。"""
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.mark.usefixtures("common_umask")
def test_lock_files_create_every_missing_app_directory_private(report_paths):
    """ロック用ディレクトリの初回作成時に、欠けていたアプリ用の親も0700で作られること。"""
    ensure_lock_files(report_paths.locks_dir)
    assert report_paths.state_dir.name == APP_NAME
    assert mode(report_paths.state_dir) == 0o700
    assert mode(report_paths.locks_dir) == 0o700
    # アプリ用ディレクトリの外で新しく作った中間ディレクトリも広い権限にしない。
    assert mode(report_paths.state_dir.parent) == 0o700


@pytest.mark.usefixtures("common_umask")
def test_existing_open_app_parent_is_rejected(report_paths):
    """既存のアプリ用の親が0755なら、末端が安全でも拒否し、権限を勝手に変えないこと。"""
    report_paths.state_dir.mkdir(parents=True)
    os.chmod(report_paths.state_dir, 0o755)
    with pytest.raises(UnsafePathError):
        ensure_private_directory(report_paths.locks_dir)
    assert mode(report_paths.state_dir) == 0o755


def test_symlinked_app_directory_is_rejected(report_paths, tmp_path):
    """アプリ用ディレクトリがシンボリックリンクなら辿らず拒否すること。"""
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    report_paths.state_dir.parent.mkdir(parents=True)
    report_paths.state_dir.symlink_to(target)
    with pytest.raises(UnsafePathError):
        ensure_private_directory(report_paths.locks_dir)
    assert list(target.iterdir()) == []


def test_relative_path_is_rejected():
    with pytest.raises(UnsafePathError):
        ensure_private_directory(Path("relative") / APP_NAME)
