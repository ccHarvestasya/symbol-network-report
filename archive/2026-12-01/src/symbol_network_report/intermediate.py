"""Exact mergeable hour statistics. Results never depend on chunk width or restarts."""

import json
from collections import Counter
from dataclasses import dataclass, field, fields
from hashlib import sha256

from symbol_network_report.chunks import BlockChunk, ChainPoint

STATE_VERSION = "1"
HOUR_MS = 3_600_000


class StateError(ValueError):
    """Invalid or incompatible intermediate state; no stored values in messages."""


@dataclass(slots=True)
class Moments:
    """Integer count, sum, square sum, minimum, and maximum."""

    count: int = 0
    total: int = 0
    squares: int = 0
    minimum: int | None = None
    maximum: int | None = None

    def add(self, value: int) -> None:
        self.merge(Moments(1, value, value * value, value, value))

    def merge(self, other: Moments) -> None:
        self.count += other.count
        self.total += other.total
        self.squares += other.squares
        for name, choose in (("minimum", min), ("maximum", max)):
            values = [v for v in (getattr(self, name), getattr(other, name)) if v is not None]
            setattr(self, name, choose(values) if values else None)

    def check(self) -> None:
        empty = self.minimum is None and self.maximum is None
        if self.count < 0 or (self.count == 0) != empty:
            raise StateError("invalid moments")
        if empty:
            if self.total or self.squares:
                raise StateError("invalid moments")
            return
        if not (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum <= self.maximum
            and self.count * self.minimum <= self.total <= self.count * self.maximum
            and self.count * self.squares >= self.total * self.total
        ):
            raise StateError("invalid moments")


@dataclass(slots=True)
class HourState:
    """Statistics of finalized blocks whose timestamp lies in one UTC hour."""

    first_height: int | None = None
    last_height: int | None = None
    first_difficulty: int | None = None
    last_difficulty: int | None = None
    blocks: int = 0
    empty_blocks: int = 0
    standalone: int = 0
    aggregates: int = 0
    embedded: int = 0
    total_fee: int = 0
    weighted_difficulty: int = 0
    weighted_ms: int = 0
    interval: Moments = field(default_factory=Moments)
    difficulty: Moments = field(default_factory=Moments)
    block_size: Moments = field(default_factory=Moments)
    block_top_level: Moments = field(default_factory=Moments)
    aggregate_inner: Moments = field(default_factory=Moments)
    top_types: Counter = field(default_factory=Counter)
    embedded_types: Counter = field(default_factory=Counter)

    def check(self) -> None:
        top = self.standalone + self.aggregates
        edges = (
            self.first_height,
            self.last_height,
            self.first_difficulty,
            self.last_difficulty,
        )
        if (self.blocks == 0) != all(edge is None for edge in edges):
            raise StateError("invalid hour range")
        if self.blocks:
            if any(edge is None for edge in edges):
                raise StateError("invalid hour range")
            if self.last_height - self.first_height + 1 != self.blocks:
                raise StateError("invalid hour range")
        counters = (
            self.empty_blocks,
            self.standalone,
            self.aggregates,
            self.embedded,
            self.total_fee,
            self.weighted_difficulty,
            self.weighted_ms,
            *self.top_types.values(),
            *self.embedded_types.values(),
        )
        for moments in (
            self.interval,
            self.difficulty,
            self.block_size,
            self.block_top_level,
            self.aggregate_inner,
        ):
            moments.check()
        if (
            any(value < 0 for value in counters)
            or self.empty_blocks > self.blocks
            or self.interval.count not in (self.blocks, self.blocks - 1)
            or any(
                moments.count != self.blocks
                for moments in (self.difficulty, self.block_size, self.block_top_level)
            )
            or self.block_top_level.total != top
            or self.aggregate_inner.count != self.aggregates
            or self.aggregate_inner.total != self.embedded
            or sum(self.top_types.values()) != top
            or sum(self.embedded_types.values()) != self.embedded
            or not 0 <= self.weighted_ms
        ):
            raise StateError("inconsistent hour state")

    def merge(self, other: HourState) -> None:
        """Append a later adjacent state. Height order is mandatory."""
        if self.blocks and other.blocks:
            if self.last_height + 1 != other.first_height:
                raise StateError("non-adjacent hour states")
        if other.blocks:
            if not self.blocks:
                self.first_height = other.first_height
                self.first_difficulty = other.first_difficulty
            self.last_height = other.last_height
            self.last_difficulty = other.last_difficulty
        for item in fields(self):
            mine, theirs = getattr(self, item.name), getattr(other, item.name)
            if isinstance(mine, Moments):
                mine.merge(theirs)
            elif isinstance(mine, Counter):
                mine.update(theirs)
            elif item.name not in _EDGES:
                setattr(self, item.name, mine + theirs)


_EDGES = ("first_height", "last_height", "first_difficulty", "last_difficulty")


def _hour(timestamp_ms: int, epoch_ms: int) -> int:
    unix = timestamp_ms + epoch_ms
    return unix - unix % HOUR_MS


def summarize_chunk(chunk: BlockChunk, epoch_adjustment_seconds: int) -> dict[int, HourState]:
    """Per UTC hour contributions of a verified chunk, keyed by Unix milliseconds."""
    epoch_ms = epoch_adjustment_seconds * 1000
    result: dict[int, HourState] = {}
    previous = chunk.previous
    for item in chunk.blocks:
        block = item.block
        state = result.setdefault(_hour(block.timestamp_ms, epoch_ms), HourState())
        one = HourState(
            first_height=block.height,
            last_height=block.height,
            first_difficulty=block.difficulty,
            last_difficulty=block.difficulty,
            blocks=1,
            empty_blocks=int(block.transaction_count == 0),
            standalone=item.standalone,
            aggregates=item.aggregates,
            embedded=item.embedded,
            total_fee=block.total_fee,
            top_types=Counter(dict(item.top_types)),
            embedded_types=Counter(dict(item.embedded_types)),
        )
        one.difficulty.add(block.difficulty)
        one.block_size.add(block.size)
        one.block_top_level.add(block.transaction_count)
        for count in item.inner_counts:
            one.aggregate_inner.add(count)
        if previous is not None:
            # The whole interval belongs to the later block; difficulty weight is split by hour.
            one.interval.add(block.timestamp_ms - previous.timestamp_ms)
            start, end = previous.timestamp_ms + epoch_ms, block.timestamp_ms + epoch_ms
            while start < end:
                hour = start - start % HOUR_MS
                stop = min(end, hour + HOUR_MS)
                weighted = result.setdefault(hour, HourState())
                weighted.weighted_ms += stop - start
                weighted.weighted_difficulty += previous.difficulty * (stop - start)
                start = stop
        state.merge(one)
        previous = ChainPoint.of(block)
    return result


_INTEGER_LIMIT = 4096


def encode_state(state: HourState) -> str:
    """Canonical JSON with decimal strings, so no reader can lose integer precision."""
    state.check()
    document: dict[str, object] = {"state_version": STATE_VERSION}
    for item in fields(state):
        value = getattr(state, item.name)
        if isinstance(value, Moments):
            document[item.name] = [_text(getattr(value, part.name)) for part in fields(value)]
        elif isinstance(value, Counter):
            document[item.name] = {
                str(code): str(count) for code, count in sorted(value.items()) if count
            }
        else:
            document[item.name] = _text(value)
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def _text(value: int | None) -> str | None:
    return None if value is None else str(value)


def _number(value: object) -> int:
    if type(value) is not str or len(value) > _INTEGER_LIMIT or not value.isascii():
        raise StateError("invalid integer text")
    if not value.isdecimal() or (value[0] == "0" and value != "0"):
        raise StateError("invalid integer text")
    return int(value)


def _optional(value: object) -> int | None:
    return None if value is None else _number(value)


def decode_state(text: str) -> HourState:
    try:
        document = json.loads(text)
    except ValueError, RecursionError:
        raise StateError("invalid state document") from None
    names = {item.name for item in fields(HourState)}
    if type(document) is not dict or set(document) != names | {"state_version"}:
        raise StateError("invalid state document")
    if document["state_version"] != STATE_VERSION:
        raise StateError("unsupported state version")
    state = HourState()
    for name in names:
        current, value = getattr(state, name), document[name]
        if isinstance(current, Moments):
            if type(value) is not list or len(value) != 5:
                raise StateError("invalid state document")
            numbers = [_number(part) for part in value[:3]]
            setattr(state, name, Moments(*numbers, _optional(value[3]), _optional(value[4])))
        elif isinstance(current, Counter):
            if type(value) is not dict:
                raise StateError("invalid state document")
            counts = {_number(code): _number(count) for code, count in value.items()}
            setattr(state, name, Counter(counts))
        elif name in _EDGES:
            setattr(state, name, _optional(value))
        else:
            setattr(state, name, _number(value))
    state.check()
    if encode_state(state) != text:
        raise StateError("non-canonical state document")
    return state


def state_digest(text: str) -> bytes:
    return sha256(text.encode("ascii")).digest()
