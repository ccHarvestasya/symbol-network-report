"""Provisional node-first resource guard; thresholds follow the Phase 0 review."""

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from symbol_network_report.chain_identity import ChainCheckError

MIN_AVAILABLE_BYTES = 4 * 1024**3
MIN_FREE_RATIO = (1, 10)
MAX_IO_WAIT_RATIO = (1, 10)
IO_WAIT_SAMPLES = 3


class ResourceError(ChainCheckError):
    """Deferred until the host has spare capacity."""


@dataclass(frozen=True, slots=True)
class Probes:
    """Local, read-only host observations. No container or node access is used."""

    available_bytes: Callable[[], int]
    disk: Callable[[], tuple[int, int]]
    cpu_ticks: Callable[[], tuple[int, int]]
    sleep: Callable[[float], None] = time.sleep


def _available() -> int:
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise ValueError


def _ticks() -> tuple[int, int]:
    """Total and I/O wait ticks over all processors."""
    with Path("/proc/stat").open(encoding="ascii") as stream:
        fields = [int(value) for value in stream.readline().split()[1:9]]
    return sum(fields), fields[4]


def host_probes(data_root: Path) -> Probes:
    def disk() -> tuple[int, int]:
        usage = shutil.disk_usage(data_root.parent)
        return usage.total, usage.free

    return Probes(_available, disk, _ticks)


def _observe[T](probe: Callable[[], T]) -> T:
    try:
        return probe()
    except OSError, ValueError, IndexError:
        raise ResourceError("resource_unknown", "deferred") from None


def check_capacity(probes: Probes) -> None:
    """Cheap check repeated before every chunk."""
    if _observe(probes.available_bytes) < MIN_AVAILABLE_BYTES:
        raise ResourceError("memory_guard", "deferred")
    total, free = _observe(probes.disk)
    if total <= 0 or free * MIN_FREE_RATIO[1] < total * MIN_FREE_RATIO[0]:
        raise ResourceError("disk_guard", "deferred")


def check_start(probes: Probes) -> None:
    """Capacity plus sustained I/O wait, sampled once before any connection."""
    check_capacity(probes)
    for _ in range(IO_WAIT_SAMPLES):
        before = _observe(probes.cpu_ticks)
        probes.sleep(1.0)
        after = _observe(probes.cpu_ticks)
        total, waiting = after[0] - before[0], after[1] - before[1]
        if total <= 0:
            raise ResourceError("resource_unknown", "deferred")
        if waiting * MAX_IO_WAIT_RATIO[1] < total * MAX_IO_WAIT_RATIO[0]:
            return
    raise ResourceError("io_wait_guard", "deferred")
