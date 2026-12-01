"""Temporary databases only: atomicity, resume, isolation, locking, and corruption."""

import errno
import os
import signal
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sim_chain import SimChain, digest
from symbol_network_report.chain_identity import ChainCheckError
from symbol_network_report.chain_registry import ChainRegistry
from symbol_network_report.chunks import BlockChunk, ChainPoint
from symbol_network_report.gate import RunContext
from symbol_network_report.intermediate import HOUR_MS, HourState, encode_state
from symbol_network_report.metrics import compute_metrics
from symbol_network_report.storage import DataRoot, StatisticsStore, StorageError, Stream
from test_chunks import verify
from test_gate import gate, registered

NOW = datetime(2026, 11, 29, tzinfo=UTC)
DEFINITIONS = b"d" * 32


class Harness:
    def __init__(self, path: Path, chain: SimChain | None = None) -> None:
        self.path = path
        self.chain = chain or SimChain()
        self.context: RunContext = gate(self.chain)

    def chunk(self, low: int, high: int) -> BlockChunk:
        return verify(self.chain, low, high, chain_id=self.context.chain_id)

    def open(self, root: DataRoot, fault: Callable[[str], None] | None = None) -> StatisticsStore:
        return root.statistics(self.context.generation, fault=fault)

    def stream(self, store: StatisticsStore, start: int = 2) -> Stream:
        found = store.stream(DEFINITIONS)
        if found:
            return found
        origin = ChainPoint.of(self.chain.mongo().blocks(start - 1, start - 1)[0])
        return store.create_stream(DEFINITIONS, start, origin, reference="ticket", now=NOW)

    def commit(self, store: StatisticsStore, stream: Stream, high: int, **changes) -> Stream:
        arguments = {
            "epoch_adjustment_seconds": self.chain.epoch,
            "source_versions": self.context.versions,
            "job_id": "job-1",
            "now": NOW,
            **changes,
        }
        chunk = arguments.pop("chunk", None) or self.chunk(stream.next_height, high)
        return store.commit_chunk(stream, chunk, self.context.finalization, **arguments)

    def file(self) -> Path:
        return next(self.path.glob("chains/*/*/statistics.sqlite3"))


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path / "data")


@pytest.fixture
def root(harness: Harness) -> Iterator[DataRoot]:
    with DataRoot(harness.path) as opened:
        yield opened


def states(store: StatisticsStore, stream: Stream) -> dict[int, str]:
    return {hour: encode_state(state) for hour, state in store.states(stream)}


def test_commit_resume_and_permissions(harness: Harness) -> None:
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        stream = harness.commit(store, harness.stream(store), 20)
        assert (stream.seq, stream.next_height) == (1, 21)
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        stream = harness.stream(store)
        assert stream.cursor == ChainPoint.of(harness.chain.mongo().blocks(20, 20)[0])
        store.verify(stream)
        stream = harness.commit(store, stream, 50)
        store.verify(stream)
        assert stream.next_height == 51
    for path in harness.path.rglob("*"):
        assert path.stat().st_mode & 0o077 == 0


def test_incremental_equals_single_commit(tmp_path: Path) -> None:
    whole, parts = Harness(tmp_path / "a"), Harness(tmp_path / "b")
    with DataRoot(whole.path) as first, DataRoot(parts.path) as second:
        store = whole.open(first)
        stream = whole.commit(store, whole.stream(store), 50)
        other = parts.open(second)
        current = parts.stream(other)
        for high in (2, 3, 17, 18, 49, 50):
            current = parts.commit(other, current, high)
        assert states(store, stream) == states(other, current)
        assert current.cursor == stream.cursor


def test_duplicate_gap_and_stale_commits_rejected(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    start = harness.stream(store)
    stream = harness.commit(store, start, 20)
    before = states(store, stream)
    for attempt, chunk in (
        (start, harness.chunk(2, 20)),
        (stream, harness.chunk(2, 20)),
        (stream, harness.chunk(22, 30)),
        (stream, harness.chunk(20, 30)),
    ):
        with pytest.raises(StorageError, match="cursor_changed|chunk_not_adjacent"):
            harness.commit(store, attempt, 0, chunk=chunk)
    wrong = replace(
        harness.chunk(21, 30), previous=replace(stream.cursor, block_hash=digest("other"))
    )
    with pytest.raises(StorageError, match="chunk_not_adjacent"):
        harness.commit(store, stream, 0, chunk=wrong)
    assert states(store, stream) == before
    assert store.stream(DEFINITIONS) == stream


@pytest.mark.parametrize("stage", ["commit_row", "hour_state", "cursor"])
def test_failure_before_commit_rolls_everything_back(harness: Harness, stage: str) -> None:
    def fail(current: str) -> None:
        if current == stage:
            raise RuntimeError("injected")

    with DataRoot(harness.path) as root:
        store = harness.open(root)
        stream = harness.commit(store, harness.stream(store), 20)
        before = states(store, stream)
    with DataRoot(harness.path) as root:
        store = harness.open(root, fail)
        with pytest.raises(RuntimeError):
            harness.commit(store, harness.stream(store), 40)
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        assert store.stream(DEFINITIONS) == stream
        assert states(store, stream) == before
        resumed = harness.commit(store, stream, 40)
        store.verify(resumed)


@pytest.mark.parametrize("stage", ["commit_row", "hour_state", "cursor", "committed"])
def test_killed_process_never_leaves_a_partial_commit(harness: Harness, stage: str) -> None:
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        harness.commit(store, harness.stream(store), 20)

    def kill(current: str) -> None:
        if current == stage:
            os.kill(os.getpid(), signal.SIGKILL)

    child = os.fork()
    if child == 0:
        try:
            with DataRoot(harness.path) as root:
                store = harness.open(root, kill)
                harness.commit(store, harness.stream(store), 40)
        finally:
            os._exit(1)
    assert os.WTERMSIG(os.waitpid(child, 0)[1]) == signal.SIGKILL
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        stream = harness.stream(store)
        store.verify(stream)
        # Once committed, the same heights must not be added again.
        assert stream.next_height == (41 if stage == "committed" else 21)
        stream = harness.commit(store, stream, 50)
        store.verify(stream)
        assert sum(state.blocks for _hour, state in store.states(stream)) == 49


def test_disk_full_preserves_previous_commit(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    stream = harness.commit(store, harness.stream(store), 5)
    before = states(store, stream)
    pages = store._db.execute("PRAGMA page_count").fetchone()[0]
    store._db.execute(f"PRAGMA max_page_count = {pages}")
    with pytest.raises(StorageError, match="storage_failed") as exc:
        harness.commit(store, stream, 50)
    assert exc.value.disposition == "deferred"
    assert store.stream(DEFINITIONS) == stream
    assert states(store, stream) == before
    store._db.execute("PRAGMA max_page_count = 1000000")
    store.verify(harness.commit(store, stream, 50))


def test_lock_excludes_other_holders(harness: Harness) -> None:
    with DataRoot(harness.path):
        with pytest.raises(StorageError, match="storage_locked") as exc:
            with DataRoot(harness.path):
                pytest.fail("second writer")
        assert exc.value.disposition == "deferred"
    with DataRoot(harness.path):
        pass
    with pytest.raises(StorageError, match="not_locked"):
        DataRoot(harness.path).registry()


def test_lock_is_released_when_holder_is_killed(harness: Harness) -> None:
    ready, notify = os.pipe()
    child = os.fork()
    if child == 0:
        with DataRoot(harness.path):
            os.write(notify, b"x")
            signal.pause()
        os._exit(1)
    assert os.read(ready, 1) == b"x"
    with pytest.raises(StorageError, match="locked"), DataRoot(harness.path):
        pytest.fail("second writer")
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)
    with DataRoot(harness.path):
        pass


def test_generations_use_separate_databases(tmp_path: Path) -> None:
    path = tmp_path / "data"
    one, two = Harness(path), Harness(path, SimChain(tag="b"))
    with DataRoot(path) as root:
        first, second = one.open(root), two.open(root)
        stream = one.commit(first, one.stream(first), 20)
        assert second.stream(DEFINITIONS) is None
        with pytest.raises(StorageError, match="chain_mismatch"):
            one.commit(second, stream, 30)
    assert len(list(path.glob("chains/testnet/*/statistics.sqlite3"))) == 2
    # A database copied under another chain's name is not accepted.
    files = sorted(path.glob("chains/testnet/*/statistics.sqlite3"))
    files[0].write_bytes(files[1].read_bytes())
    with DataRoot(path) as root:
        with pytest.raises(StorageError, match="chain_mismatch"):
            for item in (one, two):
                item.open(root)


def test_definition_streams_are_independent(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    old = harness.commit(store, harness.stream(store), 20)
    assert store.stream(b"e" * 32) is None
    assert store.has_streams()
    origin = ChainPoint.of(harness.chain.mongo().blocks(9, 9)[0])
    new = store.create_stream(b"e" * 32, 10, origin, reference="ticket", now=NOW)
    assert (new.next_height, new.seq) == (10, 0)
    assert store.stream(DEFINITIONS) == old
    with pytest.raises(StorageError, match="stream_exists"):
        store.create_stream(DEFINITIONS, 10, origin, reference="ticket", now=NOW)


def test_coverage_start_is_explicit(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    origin = ChainPoint.of(harness.chain.mongo().blocks(9, 9)[0])
    for start, point in ((1, origin), (10, None), (11, origin), (9, origin)):
        with pytest.raises(StorageError, match="coverage_start"):
            store.create_stream(DEFINITIONS, start, point, reference="t", now=NOW)
    genesis = store.create_stream(DEFINITIONS, 1, None, reference="t", now=NOW)
    stream = harness.commit(store, genesis, 30)
    store.verify(stream)


def test_unfinalized_or_foreign_chunks_rejected(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    stream = harness.stream(store)
    with pytest.raises(StorageError, match="not_finalized"):
        harness.commit(store, stream, 51)
    foreign = replace(harness.chunk(2, 5), chain_id=b"z" * 32)
    with pytest.raises(StorageError, match="chain_mismatch"):
        harness.commit(store, stream, 0, chunk=foreign)


def raw(path: Path, *statements: str) -> None:
    """Deliberate damage to a temporary database only."""
    with sqlite3.connect(path) as connection:
        for statement in statements:
            connection.execute(statement)
    connection.close()


@pytest.mark.parametrize(
    ("statement", "code"),
    [
        ("UPDATE hour_states SET state = replace(state, 'blocks', 'blockz')", "corrupted"),
        ("UPDATE hour_states SET digest = zeroblob(32)", "corrupted"),
        ("DELETE FROM hour_states WHERE hour_ms = (SELECT max(hour_ms) FROM hour_states)", "conf"),
        ("UPDATE cursors SET height = height + 1", "cursor_commit_mismatch"),
        ("UPDATE cursors SET block_hash = zeroblob(32)", "cursor_commit_mismatch"),
        ("DELETE FROM cursors", "cursor_commit_mismatch"),
    ],
)
def test_tampered_rows_are_detected(harness: Harness, statement: str, code: str) -> None:
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        harness.commit(store, harness.commit(store, harness.stream(store), 20), 50)
    raw(harness.file(), statement)
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        with pytest.raises(StorageError, match=code) as exc:
            store.verify(store.stream(DEFINITIONS))
    assert exc.value.disposition == "blocked"


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE checkpoint_commits SET last_height = last_height + 1",
        "DELETE FROM checkpoint_commits",
        "UPDATE streams SET coverage_start = 5",
        "DELETE FROM finalization_observations",
        "UPDATE storage_metadata SET value = '0'",
    ],
)
def test_history_is_append_only(harness: Harness, statement: str) -> None:
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        harness.commit(store, harness.stream(store), 20)
        store.record_finalization(harness.context.finalization, "job-1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        raw(harness.file(), statement)


@pytest.mark.parametrize(
    ("statement", "code"),
    [
        ("DROP TRIGGER streams_no_update", "unsupported_storage_schema"),
        ("CREATE TABLE extra (x)", "unsupported_storage_schema"),
        ("PRAGMA user_version = 2", "unsupported_storage_schema"),
        ("PRAGMA application_id = 1", "unsupported_storage_schema"),
    ],
)
def test_unknown_schema_is_never_rewritten(harness: Harness, statement: str, code: str) -> None:
    with DataRoot(harness.path) as root:
        harness.open(root)
    raw(harness.file(), statement)
    before = harness.file().read_bytes()
    with DataRoot(harness.path) as root, pytest.raises(StorageError, match=code):
        harness.open(root)
    assert harness.file().read_bytes() == before


def test_damaged_file_is_rejected(harness: Harness) -> None:
    with DataRoot(harness.path) as root:
        store = harness.open(root)
        harness.commit(store, harness.stream(store), 50)
    content = bytearray(harness.file().read_bytes())
    content[4096:8192] = b"\xff" * 4096
    harness.file().write_bytes(content)
    with DataRoot(harness.path) as root, pytest.raises(StorageError):
        harness.open(root)
    harness.file().write_bytes(b"not a database, secret-value" * 100)
    with DataRoot(harness.path) as root:
        with pytest.raises(StorageError, match="corrupted") as exc:
            harness.open(root)
    assert "secret" not in str(exc.value)


def test_unsafe_paths_rejected(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    with pytest.raises(StorageError, match="unsafe"), DataRoot(shared):
        pytest.fail("shared directory")
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(StorageError, match="unsafe"), DataRoot(link):
        pytest.fail("symbolic link")
    (target / "registry.sqlite3").symlink_to(tmp_path / "elsewhere")
    with DataRoot(target) as root, pytest.raises(StorageError, match="unavailable"):
        root.registry()
    assert not (tmp_path / "elsewhere").exists()
    with pytest.raises(StorageError, match="unavailable"), DataRoot(tmp_path / "a" / "b"):
        pytest.fail("missing parent")


def test_registry_round_trip(tmp_path: Path) -> None:
    old, new = SimChain(tag="old"), SimChain(tag="new")
    first = registered(old)
    with DataRoot(tmp_path / "d") as root:
        store = root.registry()
        assert store.load() == ChainRegistry()
        store.save(first, expected=ChainRegistry())
    second = registered(new, first)
    with DataRoot(tmp_path / "d") as root:
        store = root.registry()
        assert store.load() == first
        with pytest.raises(StorageError, match="registry_changed"):
            store.save(second, expected=ChainRegistry())
        store.save(second, expected=first)
        assert store.load() == second
        with pytest.raises(StorageError, match="rewrite"):
            store.save(first, expected=second)
    for statement in ("DELETE FROM activations", "UPDATE generations SET number = 9"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw(tmp_path / "d" / "registry.sqlite3", statement)


def test_registry_identity_is_rechecked(tmp_path: Path) -> None:
    with DataRoot(tmp_path / "d") as root:
        root.registry().save(registered(SimChain()), expected=ChainRegistry())
    path = tmp_path / "d" / "registry.sqlite3"
    trigger = "CREATE TRIGGER generations_no_update BEFORE UPDATE ON generations "
    raw(
        path,
        "DROP TRIGGER generations_no_update",
        "UPDATE generations SET seed = zeroblob(32)",
        trigger + "BEGIN SELECT RAISE(ABORT, 'append-only'); END",
    )
    with DataRoot(tmp_path / "d") as root, pytest.raises(ChainCheckError, match="corrupted"):
        root.registry().load()


def test_jobs_track_interruptions_and_blocks(tmp_path: Path) -> None:
    with DataRoot(tmp_path / "d") as root:
        jobs = root.jobs()
        assert jobs.start("a", 152, now=NOW) == 0
        assert jobs.start("b", 152, now=NOW + timedelta(minutes=1)) == 1
        jobs.progress("b", chain_id=b"c" * 32, commits=2, blocks=30)
        jobs.finish("b", "blocked", "seed_mismatch", now=NOW)
        with pytest.raises(StorageError, match="unresolved_blocked_job") as exc:
            jobs.start("c", 152, now=NOW)
        assert exc.value.disposition == "blocked"
        jobs.start("other-network", 104, now=NOW)
        jobs.finish("other-network", "completed", None, now=NOW)
        with pytest.raises(StorageError, match="job_not_found"):
            jobs.unblock("a", reference="ticket", now=NOW)
        jobs.unblock("b", reference="ticket", now=NOW)
        jobs.start("c", 152, now=NOW)
        jobs.finish("c", "deferred", "source_unavailable", now=NOW)
        with pytest.raises(StorageError, match="job_not_found"):
            jobs.finish("c", "completed", None, now=NOW)
        rows = {row["job_id"]: row for row in jobs.rows()}
    assert rows["a"]["state"] == "interrupted"
    assert (rows["b"]["state"], rows["b"]["blocks"]) == ("blocked", 30)
    assert set(rows) == {"a", "b", "c", "other-network"}


def test_finalization_observations(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    assert store.last_observed_anchor() is None
    store.record_finalization(harness.context.finalization, "job-1")
    assert store.last_observed_anchor() == harness.context.finalization.anchor
    foreign = replace(
        harness.context.finalization,
        anchor=replace(harness.context.finalization.anchor, chain_id=b"z" * 32),
    )
    with pytest.raises(StorageError, match="chain_mismatch"):
        store.record_finalization(foreign, "job-1")


def test_closed_hours_only(harness: Harness, root: DataRoot) -> None:
    store = harness.open(root)
    stream = harness.commit(store, harness.stream(store), 50)
    epoch = harness.chain.epoch
    hours = [hour for hour, _state in store.states(stream)]
    start, end = hours[1], hours[-1]
    total = store.closed_total(stream, start, end, epoch_adjustment_seconds=epoch)
    offset = epoch * 1000
    inside = [
        row for row in harness.chain.blocks if start <= row["block"]["timestamp"] + offset < end
    ]
    values = compute_metrics(total)
    assert values["block.count"] == len(inside)
    assert total.weighted_ms == end - start
    parts = HourState()
    for low in range(start, end, HOUR_MS):
        parts.merge(store.closed_total(stream, low, low + HOUR_MS, epoch_adjustment_seconds=epoch))
    assert encode_state(parts) == encode_state(total)
    for low, high, disposition in (
        (start, end + HOUR_MS, "deferred"),
        (hours[0], end, "blocked"),
        (start + 1, end, "blocked"),
        (end, start, "blocked"),
    ):
        with pytest.raises(StorageError) as exc:
            store.closed_total(stream, low, high, epoch_adjustment_seconds=epoch)
        assert exc.value.disposition == disposition


def test_enospc_like_errors_are_sanitized(harness: Harness, root: DataRoot) -> None:
    def fail(_stage: str) -> None:
        raise sqlite3.OperationalError(f"{errno.ENOSPC} /secret/path")

    store = harness.open(root, fail)
    with pytest.raises(StorageError, match="storage_failed") as exc:
        harness.commit(store, harness.stream(store), 20)
    assert "secret" not in str(exc.value)
