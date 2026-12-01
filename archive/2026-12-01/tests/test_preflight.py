"""Resource guards with injected observations; thresholds favour the node."""

from pathlib import Path

import pytest

from symbol_network_report.preflight import (
    Probes,
    ResourceError,
    check_capacity,
    check_start,
    host_probes,
)

GIB = 1024**3


def probes(memory: int = 8 * GIB, disk: tuple = (100, 50), ticks: list | None = None) -> Probes:
    samples = iter(ticks or [(0, 0), (100, 0)])
    return Probes(lambda: memory, lambda: disk, lambda: next(samples), lambda _s: None)


def test_normal_host_passes() -> None:
    check_start(probes())
    check_capacity(probes(memory=4 * GIB, disk=(100, 10)))


@pytest.mark.parametrize(
    ("values", "code"),
    [
        (probes(memory=4 * GIB - 1), "memory_guard"),
        (probes(disk=(100, 9)), "disk_guard"),
        (probes(disk=(0, 0)), "disk_guard"),
        (probes(ticks=[(0, 0), (100, 10)] * 3), "io_wait_guard"),
        (probes(ticks=[(5, 0), (5, 0)]), "resource_unknown"),
    ],
)
def test_guards_defer(values: Probes, code: str) -> None:
    with pytest.raises(ResourceError, match=code) as exc:
        check_start(values)
    assert exc.value.disposition == "deferred"


def test_only_sustained_io_wait_defers() -> None:
    check_start(probes(ticks=[(0, 0), (100, 90), (100, 90), (200, 95)]))


@pytest.mark.parametrize("error", [OSError, ValueError, IndexError])
def test_unknown_resources_never_pass(error: type[Exception]) -> None:
    def fail() -> int:
        raise error("secret-value")

    values = Probes(fail, lambda: (100, 50), lambda: (0, 0), lambda _s: None)
    with pytest.raises(ResourceError, match="resource_unknown"):
        check_capacity(values)


def test_host_observation_is_readable(tmp_path: Path) -> None:
    values = host_probes(tmp_path / "data")
    assert values.available_bytes() > 0
    total, free = values.disk()
    assert 0 <= free <= total
    assert all(value >= 0 for value in values.cpu_ticks())
