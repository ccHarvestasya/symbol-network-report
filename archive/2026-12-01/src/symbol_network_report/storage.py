"""Local SQLite persistence: one writer, explicit commit boundaries, append-only history."""

import fcntl
import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from symbol_network_report.chain_identity import (
    ChainCheckError,
    ChainIdentity,
    FinalizationObservation,
    FinalizedAnchor,
    _hash,
)
from symbol_network_report.chain_registry import (
    Activation,
    ChainRegistry,
    Generation,
    approval_reference,
)
from symbol_network_report.chunks import BlockChunk, ChainPoint
from symbol_network_report.intermediate import (
    HOUR_MS,
    HourState,
    StateError,
    decode_state,
    encode_state,
    state_digest,
    summarize_chunk,
)
from symbol_network_report.models import MAINNET, TESTNET
from symbol_network_report.periods import from_unix_ms, to_unix_ms

type JobState = Literal["running", "deferred", "interrupted", "failed", "blocked", "completed"]

SCHEMA_VERSION = 1
NETWORK_NAMES = {MAINNET: "mainnet", TESTNET: "testnet"}


class StorageError(ChainCheckError):
    """Fixed reason code; no paths, SQL, or stored values."""


def _append_only(table: str) -> tuple[str, ...]:
    return tuple(
        f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table} "
        f"BEGIN SELECT RAISE(ABORT, 'append-only'); END"
        for action in ("UPDATE", "DELETE")
    )


_REGISTRY = (
    """CREATE TABLE generations (
    chain_id BLOB PRIMARY KEY CHECK (length(chain_id) = 32),
    network INTEGER NOT NULL CHECK (network IN (104, 152)),
    number INTEGER NOT NULL CHECK (number >= 1),
    seed BLOB NOT NULL CHECK (length(seed) = 32),
    nemesis_hash BLOB NOT NULL CHECK (length(nemesis_hash) = 32),
    epoch_adjustment_seconds INTEGER NOT NULL CHECK (epoch_adjustment_seconds >= 0),
    first_observed_ms INTEGER NOT NULL,
    registered_ms INTEGER NOT NULL,
    reference TEXT NOT NULL,
    UNIQUE (network, number)
) STRICT""",
    """CREATE TABLE activations (
    seq INTEGER PRIMARY KEY,
    network INTEGER NOT NULL,
    chain_id BLOB NOT NULL REFERENCES generations (chain_id),
    previous_chain_id BLOB REFERENCES generations (chain_id),
    activated_ms INTEGER NOT NULL,
    reference TEXT NOT NULL
) STRICT""",
    *_append_only("generations"),
    *_append_only("activations"),
)

_STATISTICS = (
    """CREATE TABLE storage_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT""",
    """CREATE TABLE streams (
    stream_id INTEGER PRIMARY KEY,
    definitions BLOB NOT NULL UNIQUE CHECK (length(definitions) = 32),
    coverage_start INTEGER NOT NULL CHECK (coverage_start >= 1),
    origin_hash BLOB CHECK (length(origin_hash) = 32),
    origin_timestamp_ms INTEGER CHECK (origin_timestamp_ms >= 0),
    origin_difficulty TEXT,
    created_ms INTEGER NOT NULL,
    reference TEXT NOT NULL,
    CHECK ((coverage_start = 1) = (origin_hash IS NULL)),
    CHECK ((origin_hash IS NULL) = (origin_timestamp_ms IS NULL)),
    CHECK ((origin_hash IS NULL) = (origin_difficulty IS NULL))
) STRICT""",
    """CREATE TABLE checkpoint_commits (
    stream_id INTEGER NOT NULL REFERENCES streams (stream_id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    first_height INTEGER NOT NULL CHECK (first_height >= 1),
    last_height INTEGER NOT NULL CHECK (last_height >= first_height),
    previous_hash BLOB CHECK (length(previous_hash) = 32),
    last_hash BLOB NOT NULL CHECK (length(last_hash) = 32),
    last_timestamp_ms INTEGER NOT NULL CHECK (last_timestamp_ms >= 0),
    last_difficulty TEXT NOT NULL,
    finalized_height INTEGER NOT NULL CHECK (finalized_height >= last_height),
    finalized_hash BLOB NOT NULL CHECK (length(finalized_hash) = 32),
    source_versions TEXT NOT NULL,
    job_id TEXT NOT NULL,
    committed_ms INTEGER NOT NULL,
    PRIMARY KEY (stream_id, seq),
    UNIQUE (stream_id, first_height)
) STRICT""",
    """CREATE TABLE cursors (
    stream_id INTEGER PRIMARY KEY REFERENCES streams (stream_id),
    seq INTEGER NOT NULL,
    height INTEGER NOT NULL,
    block_hash BLOB NOT NULL CHECK (length(block_hash) = 32),
    FOREIGN KEY (stream_id, seq) REFERENCES checkpoint_commits (stream_id, seq)
) STRICT""",
    """CREATE TABLE hour_states (
    stream_id INTEGER NOT NULL REFERENCES streams (stream_id),
    hour_ms INTEGER NOT NULL CHECK (hour_ms % 3600000 = 0),
    last_seq INTEGER NOT NULL,
    state TEXT NOT NULL,
    digest BLOB NOT NULL CHECK (length(digest) = 32),
    PRIMARY KEY (stream_id, hour_ms),
    FOREIGN KEY (stream_id, last_seq) REFERENCES checkpoint_commits (stream_id, seq)
) STRICT""",
    """CREATE TABLE finalization_observations (
    observation_id INTEGER PRIMARY KEY,
    observed_ms INTEGER NOT NULL,
    job_id TEXT NOT NULL,
    tip_height INTEGER NOT NULL,
    finalized_height INTEGER NOT NULL,
    finalized_hash BLOB NOT NULL CHECK (length(finalized_hash) = 32),
    epoch INTEGER NOT NULL,
    point INTEGER NOT NULL
) STRICT""",
    *_append_only("storage_metadata"),
    *_append_only("streams"),
    *_append_only("checkpoint_commits"),
    *_append_only("finalization_observations"),
)

_JOBS = (
    """CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    network INTEGER NOT NULL CHECK (network IN (104, 152)),
    chain_id BLOB CHECK (length(chain_id) = 32),
    state TEXT NOT NULL CHECK (
        state IN ('running', 'deferred', 'interrupted', 'failed', 'blocked', 'completed')
    ),
    started_ms INTEGER NOT NULL,
    ended_ms INTEGER,
    code TEXT,
    commits INTEGER NOT NULL DEFAULT 0,
    blocks INTEGER NOT NULL DEFAULT 0,
    unblocked_ms INTEGER,
    unblock_reference TEXT
) STRICT""",
    "CREATE INDEX jobs_by_network ON jobs (network, state)",
    """CREATE TRIGGER jobs_no_delete BEFORE DELETE ON jobs
    BEGIN SELECT RAISE(ABORT, 'append-only'); END""",
)

_APPLICATION = {
    "registry": (0x534E5252, _REGISTRY),
    "statistics": (0x534E5253, _STATISTICS),
    "jobs": (0x534E524A, _JOBS),
}


def _objects(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
    return {row[0] for row in rows}


def _connect(path: Path, kind: str) -> sqlite3.Connection:
    """Open or create one private database file and verify its exact schema."""
    application, ddl = _APPLICATION[kind]
    try:
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(path, flags, 0o600)
        try:
            _private(os.fstat(descriptor), stat.S_ISREG)
        finally:
            os.close(descriptor)
        connection = sqlite3.connect(path, autocommit=True, timeout=0)
    except OSError, sqlite3.Error:
        raise StorageError("storage_unavailable") from None
    try:
        # Rollback journal with full flushing; WAL is not adopted in this phase.
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("PRAGMA synchronous = EXTRA")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
        if connection.execute("PRAGMA foreign_keys").fetchone() != (1,):
            raise StorageError("storage_unavailable")
        found = connection.execute("PRAGMA application_id").fetchone()[0]
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if (found, version) == (0, 0) and not _objects(connection):
            with _transaction(connection):
                for statement in ddl:
                    connection.execute(statement)
                connection.execute(f"PRAGMA application_id = {application}")
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        elif (found, version) != (application, SCHEMA_VERSION) or _objects(connection) != set(ddl):
            raise StorageError("unsupported_storage_schema")
        if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise StorageError("storage_corrupted")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise StorageError("storage_corrupted")
    except sqlite3.DatabaseError:
        connection.close()
        raise StorageError("storage_corrupted") from None
    except BaseException:
        connection.close()
        raise
    return connection


@contextmanager
def _transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Single immediate transaction; any exception leaves the previous commit intact."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _private(info: os.stat_result, kind: Callable[[int], bool]) -> None:
    if not kind(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise StorageError("unsafe_storage_path")


def _directory(path: Path) -> None:
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        _private(path.lstat(), stat.S_ISDIR)
    except OSError:
        raise StorageError("storage_unavailable") from None


def _utc_ms(now: datetime) -> int:
    """Wall clock metadata is stored in whole milliseconds."""
    now = now.astimezone(UTC)
    return to_unix_ms(now.replace(microsecond=now.microsecond // 1000 * 1000))


def _uint(text: object) -> int:
    if type(text) is not str or not text.isascii() or not text.isdecimal() or len(text) > 20:
        raise StorageError("storage_corrupted")
    if text != str(int(text)):
        raise StorageError("storage_corrupted")
    return int(text)


class RegistryStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def load(self) -> ChainRegistry:
        rows = self._db.execute(
            "SELECT chain_id, network, number, seed, nemesis_hash, epoch_adjustment_seconds,"
            " first_observed_ms, registered_ms, reference FROM generations ORDER BY rowid"
        ).fetchall()
        generations = []
        for chain, network, number, seed, nemesis, epoch, observed, registered, label in rows:
            identity = ChainIdentity(network, seed, nemesis)
            if identity.chain_id != chain:
                raise StorageError("storage_corrupted")
            times = (from_unix_ms(observed), from_unix_ms(registered))
            generations.append(Generation(identity, number, epoch, *times, label))
        activations = tuple(
            Activation(network, chain, previous, from_unix_ms(at), label)
            for network, chain, previous, at, label in self._db.execute(
                "SELECT network, chain_id, previous_chain_id, activated_ms, reference"
                " FROM activations ORDER BY seq"
            )
        )
        return ChainRegistry(tuple(generations), activations)

    def save(self, registry: ChainRegistry, *, expected: ChainRegistry) -> None:
        """Append only. The stored history must be exactly what the change was based on."""
        try:
            with _transaction(self._db):
                current = self.load()
                if current != expected:
                    raise StorageError("registry_changed")
                count, length = len(current.generations), len(current.activations)
                if (
                    registry.generations[:count] != current.generations
                    or registry.activations[:length] != current.activations
                ):
                    raise StorageError("registry_history_rewrite")
                for item in registry.generations[count:]:
                    identity = item.identity
                    self._db.execute(
                        "INSERT INTO generations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            identity.chain_id,
                            identity.network_identifier,
                            item.number,
                            identity.generation_hash_seed,
                            identity.nemesis_hash,
                            item.epoch_adjustment_seconds,
                            _utc_ms(item.first_observed_at),
                            _utc_ms(item.registered_at),
                            item.reference,
                        ),
                    )
                for entry in registry.activations[length:]:
                    self._db.execute(
                        "INSERT INTO activations (network, chain_id, previous_chain_id,"
                        " activated_ms, reference) VALUES (?, ?, ?, ?, ?)",
                        (
                            entry.network_identifier,
                            entry.chain_id,
                            entry.previous,
                            _utc_ms(entry.activated_at),
                            entry.reference,
                        ),
                    )
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None


@dataclass(frozen=True, slots=True, repr=False)
class Stream:
    """One definition set with contiguous coverage and its committed position."""

    stream_id: int
    chain_id: bytes
    definitions: bytes
    coverage_start: int
    origin: ChainPoint | None
    seq: int
    cursor: ChainPoint | None

    @property
    def next_height(self) -> int:
        return self.cursor.height + 1 if self.cursor else self.coverage_start

    @property
    def position(self) -> ChainPoint | None:
        return self.cursor or self.origin

    @property
    def anchors(self) -> tuple[FinalizedAnchor, ...]:
        return tuple(
            FinalizedAnchor(self.chain_id, point.height, point.block_hash)
            for point in (self.origin, self.cursor)
            if point is not None
        )


class StatisticsStore:
    """Statistics of exactly one chain generation."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        chain_id: bytes,
        network: int,
        *,
        fault: Callable[[str], None] | None = None,
    ) -> None:
        self._db = connection
        self._chain_id = _hash(chain_id)
        self._fault = fault or (lambda _stage: None)
        expected = {"chain_id": chain_id.hex(), "network": str(network)}
        try:
            stored = dict(connection.execute("SELECT key, value FROM storage_metadata"))
            if not stored:
                with _transaction(connection):
                    connection.executemany(
                        "INSERT INTO storage_metadata VALUES (?, ?)", expected.items()
                    )
            elif stored != expected:
                raise StorageError("storage_chain_mismatch")
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None

    def stream(self, definitions: bytes) -> Stream | None:
        row = self._db.execute(
            "SELECT stream_id, coverage_start, origin_hash, origin_timestamp_ms,"
            " origin_difficulty FROM streams WHERE definitions = ?",
            (_hash(definitions),),
        ).fetchone()
        if row is None:
            return None
        stream_id, start, origin_hash, origin_time, origin_difficulty = row
        origin = None
        if origin_hash is not None:
            origin = ChainPoint(start - 1, origin_hash, origin_time, _uint(origin_difficulty))
        last = self._db.execute(
            "SELECT seq, last_height, last_hash, last_timestamp_ms, last_difficulty"
            " FROM checkpoint_commits WHERE stream_id = ? ORDER BY seq DESC LIMIT 1",
            (stream_id,),
        ).fetchone()
        cursor = self._db.execute(
            "SELECT seq, height, block_hash FROM cursors WHERE stream_id = ?", (stream_id,)
        ).fetchone()
        if (last[:3] if last else None) != cursor:
            raise StorageError("cursor_commit_mismatch")
        point = ChainPoint(*last[1:4], _uint(last[4])) if last else None
        return Stream(
            stream_id, self._chain_id, definitions, start, origin, last[0] if last else 0, point
        )

    def has_streams(self) -> bool:
        return self._db.execute("SELECT 1 FROM streams LIMIT 1").fetchone() is not None

    def create_stream(
        self,
        definitions: bytes,
        coverage_start: int,
        origin: ChainPoint | None,
        *,
        reference: str,
        now: datetime,
    ) -> Stream:
        """Administrator-selected start. Earlier heights are never implied to be covered."""
        if (origin is None) != (coverage_start == 1):
            raise StorageError("invalid_coverage_start")
        if origin is not None and origin.height != coverage_start - 1:
            raise StorageError("invalid_coverage_start")
        try:
            with _transaction(self._db):
                if self.stream(definitions) is not None:
                    raise StorageError("stream_exists")
                self._db.execute(
                    "INSERT INTO streams (definitions, coverage_start, origin_hash,"
                    " origin_timestamp_ms, origin_difficulty, created_ms, reference)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        _hash(definitions),
                        coverage_start,
                        origin.block_hash if origin else None,
                        origin.timestamp_ms if origin else None,
                        str(origin.difficulty) if origin else None,
                        _utc_ms(now),
                        approval_reference(reference),
                    ),
                )
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None
        created = self.stream(definitions)
        assert created is not None
        return created

    def _state(self, stream_id: int, hour: int) -> HourState | None:
        row = self._db.execute(
            "SELECT state, digest FROM hour_states WHERE stream_id = ? AND hour_ms = ?",
            (stream_id, hour),
        ).fetchone()
        return self._decode(*row) if row else None

    @staticmethod
    def _decode(text: str, digest: bytes) -> HourState:
        try:
            if state_digest(text) != digest:
                raise StorageError("intermediate_state_corrupted")
            return decode_state(text)
        except StateError, UnicodeEncodeError:
            raise StorageError("intermediate_state_corrupted") from None

    def commit_chunk(
        self,
        stream: Stream,
        chunk: BlockChunk,
        finalization: FinalizationObservation,
        *,
        epoch_adjustment_seconds: int,
        source_versions: tuple[str, ...],
        job_id: str,
        now: datetime,
    ) -> Stream:
        """Advance the cursor and all hour states of a verified chunk in one transaction."""
        if chunk.chain_id != self._chain_id or finalization.anchor.chain_id != self._chain_id:
            raise StorageError("storage_chain_mismatch")
        if chunk.high > finalization.anchor.height:
            raise StorageError("height_not_finalized", "deferred")
        contributions = summarize_chunk(chunk, epoch_adjustment_seconds)
        last = chunk.last
        try:
            with _transaction(self._db):
                current = self.stream(stream.definitions)
                if current != stream:
                    raise StorageError("cursor_changed")
                if chunk.low != stream.next_height or chunk.previous != stream.position:
                    raise StorageError("chunk_not_adjacent")
                seq = stream.seq + 1
                self._db.execute(
                    "INSERT INTO checkpoint_commits VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        stream.stream_id,
                        seq,
                        chunk.low,
                        chunk.high,
                        chunk.previous.block_hash if chunk.previous else None,
                        last.block_hash,
                        last.timestamp_ms,
                        str(last.difficulty),
                        finalization.anchor.height,
                        finalization.anchor.block_hash,
                        " ".join(source_versions),
                        job_id,
                        _utc_ms(now),
                    ),
                )
                self._fault("commit_row")
                for hour, addition in sorted(contributions.items()):
                    state = self._state(stream.stream_id, hour) or HourState()
                    try:
                        state.merge(addition)
                        text = encode_state(state)
                    except StateError:
                        raise StorageError("intermediate_state_conflict") from None
                    self._db.execute(
                        "INSERT INTO hour_states VALUES (?, ?, ?, ?, ?)"
                        " ON CONFLICT (stream_id, hour_ms) DO UPDATE SET"
                        " last_seq = excluded.last_seq, state = excluded.state,"
                        " digest = excluded.digest",
                        (stream.stream_id, hour, seq, text, state_digest(text)),
                    )
                    self._fault("hour_state")
                self._db.execute(
                    "INSERT INTO cursors VALUES (?, ?, ?, ?)"
                    " ON CONFLICT (stream_id) DO UPDATE SET seq = excluded.seq,"
                    " height = excluded.height, block_hash = excluded.block_hash",
                    (stream.stream_id, seq, last.height, last.block_hash),
                )
                self._fault("cursor")
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None
        self._fault("committed")
        updated = self.stream(stream.definitions)
        assert updated is not None
        return updated

    def record_finalization(self, observation: FinalizationObservation, job_id: str) -> None:
        """Immutable observation at its real time; it is not a finalization timestamp."""
        if observation.anchor.chain_id != self._chain_id:
            raise StorageError("storage_chain_mismatch")
        try:
            with _transaction(self._db):
                self._db.execute(
                    "INSERT INTO finalization_observations (observed_ms, job_id, tip_height,"
                    " finalized_height, finalized_hash, epoch, point)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        _utc_ms(observation.observed_at),
                        job_id,
                        observation.tip_height,
                        observation.anchor.height,
                        observation.anchor.block_hash,
                        observation.epoch,
                        observation.point,
                    ),
                )
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None

    def last_observed_anchor(self) -> FinalizedAnchor | None:
        """Highest finalized block this generation has ever been observed with."""
        row = self._db.execute(
            "SELECT finalized_height, finalized_hash FROM finalization_observations"
            " ORDER BY finalized_height DESC, observation_id DESC LIMIT 1"
        ).fetchone()
        return FinalizedAnchor(self._chain_id, *row) if row else None

    def states(self, stream: Stream) -> Iterator[tuple[int, HourState]]:
        for hour, text, digest in self._db.execute(
            "SELECT hour_ms, state, digest FROM hour_states WHERE stream_id = ? ORDER BY hour_ms",
            (stream.stream_id,),
        ):
            yield hour, self._decode(text, digest)

    def verify(self, stream: Stream) -> None:
        """Recompute continuity of commits and states before a run may resume."""
        height, block_hash = stream.coverage_start - 1, None
        if stream.origin is not None:
            block_hash = stream.origin.block_hash
        seq = 0
        for number, first, last, previous, last_hash in self._db.execute(
            "SELECT seq, first_height, last_height, previous_hash, last_hash"
            " FROM checkpoint_commits WHERE stream_id = ? ORDER BY seq",
            (stream.stream_id,),
        ):
            if (number, first, previous) != (seq + 1, height + 1, block_hash):
                raise StorageError("commit_history_mismatch")
            seq, height, block_hash = number, last, last_hash
        if (seq, height) != (stream.seq, stream.next_height - 1):
            raise StorageError("commit_history_mismatch")
        merged = HourState()
        for _hour, state in self.states(stream):
            try:
                merged.merge(state)
            except StateError:
                raise StorageError("intermediate_state_conflict") from None
        if merged.blocks != stream.next_height - stream.coverage_start:
            raise StorageError("intermediate_state_conflict")
        if merged.blocks and merged.first_height != stream.coverage_start:
            raise StorageError("intermediate_state_conflict")

    def closed_total(
        self, stream: Stream, start_ms: int, end_ms: int, *, epoch_adjustment_seconds: int
    ) -> HourState:
        """Merge whole UTC hours whose blocks are completely covered; otherwise defer."""
        if start_ms % HOUR_MS or end_ms % HOUR_MS or start_ms >= end_ms:
            raise StorageError("unaligned_period")
        offset = epoch_adjustment_seconds * 1000
        if stream.cursor is None or stream.cursor.timestamp_ms + offset < end_ms:
            raise StorageError("period_not_covered", "deferred")
        if stream.origin is not None and stream.origin.timestamp_ms + offset >= start_ms:
            raise StorageError("period_not_covered")
        result = HourState()
        for text, digest in self._db.execute(
            "SELECT state, digest FROM hour_states"
            " WHERE stream_id = ? AND hour_ms >= ? AND hour_ms < ? ORDER BY hour_ms",
            (stream.stream_id, start_ms, end_ms),
        ).fetchall():
            try:
                result.merge(self._decode(text, digest))
            except StateError:
                raise StorageError("intermediate_state_conflict") from None
        if stream.origin is not None and result.weighted_ms != end_ms - start_ms:
            raise StorageError("intermediate_state_conflict")
        return result


class JobStore:
    """Run index only; checkpoint commits remain the source of truth for progress."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def start(self, job_id: str, network: int, *, now: datetime) -> int:
        """Record a run, mark abandoned runs, and refuse to run past an unresolved block."""
        try:
            with _transaction(self._db):
                abandoned = self._db.execute(
                    "UPDATE jobs SET state = 'interrupted', ended_ms = ?, code = 'abandoned'"
                    " WHERE state = 'running'",
                    (_utc_ms(now),),
                ).rowcount
                blocked = self._db.execute(
                    "SELECT 1 FROM jobs WHERE network = ? AND state = 'blocked'"
                    " AND unblocked_ms IS NULL LIMIT 1",
                    (network,),
                ).fetchone()
                if blocked is None:
                    self._db.execute(
                        "INSERT INTO jobs (job_id, network, state, started_ms)"
                        " VALUES (?, ?, 'running', ?)",
                        (job_id, network, _utc_ms(now)),
                    )
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None
        if blocked is not None:
            raise StorageError("unresolved_blocked_job")
        return abandoned

    def progress(self, job_id: str, *, chain_id: bytes, commits: int, blocks: int) -> None:
        self._update(
            "UPDATE jobs SET chain_id = ?, commits = ?, blocks = ? WHERE job_id = ?",
            (chain_id, commits, blocks, job_id),
        )

    def finish(self, job_id: str, state: JobState, code: str | None, *, now: datetime) -> None:
        self._update(
            "UPDATE jobs SET state = ?, code = ?, ended_ms = ?"
            " WHERE job_id = ? AND state = 'running'",
            (state, code, _utc_ms(now), job_id),
        )

    def unblock(self, job_id: str, *, reference: str, now: datetime) -> None:
        """Permit a new verified attempt; no check is skipped by this record."""
        self._update(
            "UPDATE jobs SET unblocked_ms = ?, unblock_reference = ?"
            " WHERE job_id = ? AND state = 'blocked' AND unblocked_ms IS NULL",
            (_utc_ms(now), approval_reference(reference), job_id),
        )

    def _update(self, statement: str, values: tuple) -> None:
        try:
            with _transaction(self._db):
                if self._db.execute(statement, values).rowcount != 1:
                    raise StorageError("job_not_found")
        except sqlite3.Error:
            raise StorageError("storage_failed", "deferred") from None

    def rows(self) -> list[dict]:
        names = ("job_id", "network", "state", "code", "commits", "blocks", "unblocked_ms")
        query = f"SELECT {', '.join(names)} FROM jobs ORDER BY rowid"
        return [dict(zip(names, row, strict=True)) for row in self._db.execute(query)]


class DataRoot:
    """Private data directory held under one exclusive process lock."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._connections: list[sqlite3.Connection] = []
        self._lock: int | None = None
        self._jobs: JobStore | None = None

    def __enter__(self) -> DataRoot:
        _directory(self._path)
        try:
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
            descriptor = os.open(self._path / "lock", flags, 0o600)
        except OSError:
            raise StorageError("storage_unavailable") from None
        try:
            # Released by the kernel even if this process is killed.
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            raise StorageError("storage_locked", "deferred") from None
        self._lock = descriptor
        return self

    def __exit__(self, *_: object) -> None:
        for connection in self._connections:
            connection.close()
        self._connections.clear()
        self._jobs = None
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    def _open(self, path: Path, kind: str) -> sqlite3.Connection:
        if self._lock is None:
            raise StorageError("storage_not_locked")
        connection = _connect(path, kind)
        self._connections.append(connection)
        return connection

    def registry(self) -> RegistryStore:
        return RegistryStore(self._open(self._path / "registry.sqlite3", "registry"))

    def jobs(self) -> JobStore:
        if self._jobs is None:
            self._jobs = JobStore(self._open(self._path / "jobs.sqlite3", "jobs"))
        return self._jobs

    def statistics(
        self, generation: Generation, *, fault: Callable[[str], None] | None = None
    ) -> StatisticsStore:
        identity = generation.identity
        folder = self._path
        parts = ("chains", NETWORK_NAMES[identity.network_identifier], identity.chain_id.hex())
        for part in parts:
            folder = folder / part
            _directory(folder)
        connection = self._open(folder / "statistics.sqlite3", "statistics")
        return StatisticsStore(
            connection, identity.chain_id, identity.network_identifier, fault=fault
        )
