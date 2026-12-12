"""OSロックによる保守ゲート・共通writer排他・参照枠（保存設計2.4/7.3、運用設計4.1、参照設計5.4）。

ロック順序は常に「保守ゲート → writer排他または参照枠」とし、逆順に取得しない。

| 利用者 | 保守ゲート | 2番目のロック |
| --- | --- | --- |
| init・migrate・restore | 排他 | writer排他（同一処理が所有） |
| 収集・管理writer・バックアップ | 共有 | writer排他 |
| 参照・読み取りverify | 共有（非待機） | 参照枠（非待機、既定2枠） |

`flock` はオープンファイル記述ごとに働き、プロセス終了時にOSが解放する。ロックファイルは安定inodeとし
稼働中に削除しない。存在だけで稼働判定しない。
"""

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from ..core.paths import PRIVATE_FILE_MODE, check_private, ensure_private_directory
from .errors import LockBusy, LockUnavailable

MAINTENANCE_LOCK_NAME = "maintenance.lock"
WRITER_LOCK_NAME = "writer.lock"
MAX_READER_SLOTS = 2
_POLL_SECONDS = 0.05


def reader_lock_name(slot: int) -> str:
    return f"reader-{slot}.lock"


def lock_file_names() -> tuple[str, ...]:
    return (
        MAINTENANCE_LOCK_NAME,
        WRITER_LOCK_NAME,
        *(reader_lock_name(slot) for slot in range(MAX_READER_SLOTS)),
    )


def ensure_lock_files(locks_dir: Path) -> None:
    """導入・初期化時にロックディレクトリとファイルを所有者限定で用意する。既存ファイルは変更しない。"""
    ensure_private_directory(locks_dir)
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    for name in lock_file_names():
        descriptor = os.open(locks_dir / name, flags, PRIVATE_FILE_MODE)
        try:
            check_private(os.fstat(descriptor), directory=False)
        finally:
            os.close(descriptor)


class _FileLock:
    """1個のロックファイルに対する `flock`。取得できなければ記述子を閉じて例外を送出する。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._descriptor: int | None = None

    @property
    def held(self) -> bool:
        return self._descriptor is not None

    def acquire(self, *, shared: bool, timeout_seconds: float, busy_reason: str) -> None:
        if self._descriptor is not None:
            raise RuntimeError("lock already held")
        try:
            descriptor = os.open(self._path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            raise LockUnavailable("lock_file_missing") from None
        except OSError:
            raise LockUnavailable("lock_file_unusable") from None
        try:
            check_private(os.fstat(descriptor), directory=False)
        except PermissionError:
            os.close(descriptor)
            raise LockUnavailable("lock_file_unsafe") from None
        operation = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
        deadline = time.monotonic() + max(timeout_seconds, 0.0)
        while True:
            try:
                fcntl.flock(descriptor, operation)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    os.close(descriptor)
                    raise LockBusy(busy_reason) from None
                time.sleep(min(_POLL_SECONDS, remaining))
            except BaseException:
                os.close(descriptor)
                raise
        self._descriptor = descriptor

    def release(self) -> None:
        if self._descriptor is not None:
            descriptor, self._descriptor = self._descriptor, None
            os.close(descriptor)


class WriterLock:
    """共通writer排他を保持していることを示す。`open_writer` はこれを要求する。"""

    def __init__(self, lock: _FileLock) -> None:
        self._lock = lock

    @property
    def held(self) -> bool:
        return self._lock.held


class MaintenanceLock:
    """保守ゲート排他とwriter排他を同一処理が保持していることを示す（init・migrate・restore）。"""

    def __init__(self, gate: _FileLock, writer: WriterLock) -> None:
        self._gate = gate
        self.writer = writer

    @property
    def held(self) -> bool:
        return self._gate.held and self.writer.held


class ReaderSlot:
    """保守ゲート共有と参照枠1つを保持していることを示す。"""

    def __init__(self, gate: _FileLock, slot: _FileLock, index: int) -> None:
        self._gate = gate
        self._slot = slot
        self.index = index

    @property
    def held(self) -> bool:
        return self._gate.held and self._slot.held


@contextmanager
def maintenance_session(locks_dir: Path, timeout_seconds: float = 0.0) -> Iterator[MaintenanceLock]:
    """保守ゲート排他を取得し、続けてwriter排他を取得する。共有保持者が残る場合は `maintenance_blocked`。"""
    with ExitStack() as stack:
        gate = _FileLock(locks_dir / MAINTENANCE_LOCK_NAME)
        gate.acquire(
            shared=False, timeout_seconds=timeout_seconds, busy_reason="maintenance_blocked"
        )
        stack.callback(gate.release)
        writer = _FileLock(locks_dir / WRITER_LOCK_NAME)
        writer.acquire(shared=False, timeout_seconds=timeout_seconds, busy_reason="writer_busy")
        stack.callback(writer.release)
        yield MaintenanceLock(gate, WriterLock(writer))


@contextmanager
def writer_session(locks_dir: Path, timeout_seconds: float = 0.0) -> Iterator[WriterLock]:
    """保守ゲート共有とwriter排他を取得する。定期収集は `timeout_seconds=0` で重複起動を避ける。"""
    with ExitStack() as stack:
        gate = _FileLock(locks_dir / MAINTENANCE_LOCK_NAME)
        gate.acquire(shared=True, timeout_seconds=timeout_seconds, busy_reason="maintenance_active")
        stack.callback(gate.release)
        writer = _FileLock(locks_dir / WRITER_LOCK_NAME)
        writer.acquire(shared=False, timeout_seconds=timeout_seconds, busy_reason="writer_busy")
        stack.callback(writer.release)
        yield WriterLock(writer)


@contextmanager
def reader_session(locks_dir: Path, max_readers: int = MAX_READER_SLOTS) -> Iterator[ReaderSlot]:
    """保守ゲート共有と空き参照枠を非待機で取得する。保守中は `maintenance_active`、満杯は `reader_busy`。"""
    if type(max_readers) is not int or not 1 <= max_readers <= MAX_READER_SLOTS:
        raise ValueError("invalid max_readers")
    with ExitStack() as stack:
        gate = _FileLock(locks_dir / MAINTENANCE_LOCK_NAME)
        gate.acquire(shared=True, timeout_seconds=0.0, busy_reason="maintenance_active")
        stack.callback(gate.release)
        for index in range(max_readers):
            slot = _FileLock(locks_dir / reader_lock_name(index))
            try:
                slot.acquire(shared=False, timeout_seconds=0.0, busy_reason="reader_busy")
            except LockBusy:
                continue
            stack.callback(slot.release)
            yield ReaderSlot(gate, slot, index)
            return
        raise LockBusy("reader_busy")
