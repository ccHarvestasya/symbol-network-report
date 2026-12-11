import os
import subprocess
import sys
import threading
import time

import pytest

from symbol_network_report.storage.errors import LockBusy, LockUnavailable
from symbol_network_report.storage.locking import (
    MAINTENANCE_LOCK_NAME,
    ensure_lock_files,
    lock_file_names,
    maintenance_session,
    reader_session,
    writer_session,
)


def reason(callable_):
    with pytest.raises(LockBusy) as caught:
        callable_()
    return caught.value.reason


def enter(session):
    with session:
        pass


def test_lock_files_are_owner_only_and_stable(locks_dir):
    """ロックファイルが0600で作られ、再作成時もinodeが変わらないこと。"""
    before = {name: (locks_dir / name).stat().st_ino for name in lock_file_names()}
    ensure_lock_files(locks_dir)
    for name in lock_file_names():
        info = (locks_dir / name).stat()
        assert info.st_mode & 0o777 == 0o600 and info.st_ino == before[name]


def test_writers_are_mutually_exclusive(locks_dir):
    """同時に複数writerを動かさないこと。"""
    with writer_session(locks_dir):
        assert reason(lambda: enter(writer_session(locks_dir))) == "writer_busy"
    enter(writer_session(locks_dir))


def test_writer_and_reader_run_concurrently(locks_dir):
    """通常の収集writerと参照は並行できること。"""
    with writer_session(locks_dir), reader_session(locks_dir) as slot:
        assert slot.held


def test_reader_slots_are_limited(locks_dir):
    """参照枠は既定2つで、満杯ならreader_busy、max_readers=1なら1つに制限されること。"""
    with reader_session(locks_dir) as first, reader_session(locks_dir) as second:
        assert {first.index, second.index} == {0, 1}
        assert reason(lambda: enter(reader_session(locks_dir))) == "reader_busy"
    with reader_session(locks_dir, max_readers=1):
        assert reason(lambda: enter(reader_session(locks_dir, max_readers=1))) == "reader_busy"


def test_maintenance_blocks_new_writers_and_readers(locks_dir):
    """保守ゲート排他中は新規のwriterと参照がmaintenance_activeで拒否されること。"""
    with maintenance_session(locks_dir) as lock:
        assert lock.held and lock.writer.held
        assert reason(lambda: enter(writer_session(locks_dir))) == "maintenance_active"
        assert reason(lambda: enter(reader_session(locks_dir))) == "maintenance_active"
    enter(reader_session(locks_dir))


@pytest.mark.parametrize("session", [writer_session, reader_session])
def test_maintenance_waits_for_active_users(locks_dir, session):
    """writerや参照が残る間は保守（復元等）を開始しないこと。"""
    with session(locks_dir):
        assert reason(lambda: enter(maintenance_session(locks_dir))) == "maintenance_blocked"


def test_locks_are_released_after_exception(locks_dir):
    """本体が例外で終わってもロックが解放されること。"""
    with pytest.raises(RuntimeError), writer_session(locks_dir):
        raise RuntimeError("boom")
    enter(maintenance_session(locks_dir))


def test_bounded_wait_acquires_after_release(locks_dir):
    """有限待機を指定した場合、期限内に解放されれば取得できること。"""
    holder = writer_session(locks_dir)
    holder.__enter__()
    timer = threading.Timer(0.1, holder.__exit__, args=(None, None, None))
    timer.start()
    started = time.monotonic()
    with writer_session(locks_dir, timeout_seconds=5):
        assert time.monotonic() - started < 5
    timer.join()


def test_missing_lock_files_are_not_created_implicitly(tmp_path):
    """ロックファイルがない場合は暗黙に作成せずLockUnavailableとすること。"""
    locks = tmp_path / "locks"
    locks.mkdir(mode=0o700)
    with pytest.raises(LockUnavailable):
        enter(reader_session(locks))
    assert list(locks.iterdir()) == []


def test_unsafe_lock_file_rejected(locks_dir):
    """権限が緩いロックファイルは利用しないこと。"""
    os.chmod(locks_dir / MAINTENANCE_LOCK_NAME, 0o644)
    with pytest.raises(LockUnavailable):
        enter(writer_session(locks_dir))


def test_lock_is_exclusive_across_processes(locks_dir):
    """別プロセスが保持するwriter排他を取得できないこと（OSロック）。"""
    script = (
        "import sys; from pathlib import Path\n"
        "from symbol_network_report.storage.locking import writer_session\n"
        "with writer_session(Path(sys.argv[1])):\n"
        "    print('held', flush=True); sys.stdin.readline()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(locks_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline().strip() == "held"
        assert reason(lambda: enter(writer_session(locks_dir))) == "writer_busy"
        assert reason(lambda: enter(maintenance_session(locks_dir))) == "maintenance_blocked"
    finally:
        process.communicate("\n", timeout=10)
    enter(writer_session(locks_dir))
