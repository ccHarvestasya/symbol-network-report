"""共通fixture。SQLiteは一時ディレクトリ内の実DB、ロックは一時ディレクトリ内の実ファイルを使う。"""

import os
from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture
def write_file(tmp_path: Path) -> Callable[..., Path]:
    """指定権限でテキストファイルを作成する。"""

    def write(name: str, text: str, mode: int = 0o600) -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)
        return path

    return write
