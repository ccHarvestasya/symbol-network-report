"""ユーザー単位の固定配置と所有者限定の権限検査（運用設計3.1、保存設計2.4）。

HOMEはOSユーザー情報から解決し、環境変数・参照要求では変更しない。
"""

import os
import pwd
import stat
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "symbol-network-report"
DATABASE_FILE_NAME = "report.sqlite3"
RESTRICTIVE_UMASK = 0o077
PRIVATE_DIRECTORY_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


class UnsafePathError(PermissionError):
    """所有者・種別・権限が所有者限定の条件を満たさないパス。パスそのものはメッセージに含めない。"""


@dataclass(frozen=True, slots=True)
class ReportPaths:
    """固定配置。バックアップ・静的出力先は管理設定で変更できるため既定値だけを持つ。"""

    config_file: Path
    secrets_file: Path
    data_dir: Path
    database_file: Path
    default_backup_dir: Path
    default_export_dir: Path
    state_dir: Path
    locks_dir: Path
    logs_dir: Path

    @classmethod
    def for_home(cls, home: Path) -> ReportPaths:
        if not home.is_absolute():
            raise UnsafePathError("home_not_absolute")
        config = home / ".config" / APP_NAME
        data = home / ".local" / "share" / APP_NAME
        state = home / ".local" / "state" / APP_NAME
        return cls(
            config_file=config / "config.toml",
            secrets_file=config / "secrets.toml",
            data_dir=data,
            database_file=data / DATABASE_FILE_NAME,
            default_backup_dir=data / "backups",
            default_export_dir=data / "exports",
            state_dir=state,
            locks_dir=state / "locks",
            logs_dir=state / "logs",
        )


def default_paths() -> ReportPaths:
    """実効ユーザーのホームディレクトリから固定配置を求める。"""
    return ReportPaths.for_home(Path(pwd.getpwuid(os.geteuid()).pw_dir))


def check_private(info: os.stat_result, *, directory: bool) -> None:
    """実効ユーザー所有で、グループ・その他の権限を持たない通常ファイルまたはディレクトリか確認する。"""
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode):
        raise UnsafePathError("unexpected_file_type")
    if info.st_uid != os.geteuid():
        raise UnsafePathError("unexpected_owner")
    if info.st_mode & 0o077:
        raise UnsafePathError("permissions_too_open")


def check_private_file(path: Path) -> None:
    """シンボリックリンクを辿らずに所有者限定の通常ファイルか確認する。"""
    check_private(path.lstat(), directory=False)


def _create_private_directory(path: Path) -> None:
    """1階層だけ作成し、umaskに依らず0700へ揃える。既存なら何もしない（検査は呼出側）。"""
    if os.path.lexists(path):
        return
    try:
        os.mkdir(path, PRIVATE_DIRECTORY_MODE)
    except FileExistsError:
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fchmod(descriptor, PRIVATE_DIRECTORY_MODE)
    finally:
        os.close(descriptor)


def ensure_private_directory(path: Path) -> None:
    """所有者限定ディレクトリを用意する。

    欠けている中間ディレクトリも1階層ずつ0700で作成する（`mkdir(parents=True)` は中間を既定modeで作る）。
    アプリ用ディレクトリ（名前が `APP_NAME` の階層）から末端までは、既存・新規を問わず所有者限定であることを
    検査する。既存ディレクトリの権限は変更せず検査だけ行う。アプリ用ディレクトリの外にある既存の祖先
    （HOMEや `~/.local` 等）は検査しない。
    """
    if not path.is_absolute():
        raise UnsafePathError("path_not_absolute")
    lineage = [*reversed(path.parents), path]
    app_roots = [index for index, directory in enumerate(lineage) if directory.name == APP_NAME]
    start = app_roots[0] if app_roots else len(lineage) - 1
    for index, directory in enumerate(lineage[1:], start=1):
        _create_private_directory(directory)
        if index >= start:
            # 子を作る前に検査し、リンク先や他者のディレクトリの中へ作成しない。
            check_private(directory.lstat(), directory=True)
