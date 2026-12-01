"""Tests never reach a real service: only loopback ports bound by the test itself."""

import socket
import threading
from collections.abc import Iterator

import pytest

LOOPBACK = ("127.0.0.1", "::1")


@pytest.fixture(autouse=True)
def refused_connections(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Refuse other connections, and fail the test even if the code under test hides it."""
    before = set(threading.enumerate())
    bound: set[int] = set()
    refused: list[str] = []
    real_bind = socket.socket.bind

    def bind(self: socket.socket, address: object) -> None:
        real_bind(self, address)
        if self.family in (socket.AF_INET, socket.AF_INET6):
            bound.add(self.getsockname()[1])

    def guarded(name: str):
        real = getattr(socket.socket, name)

        def connect(self: socket.socket, address: object):
            inet = self.family in (socket.AF_INET, socket.AF_INET6)
            if not inet or address[0] not in LOOPBACK or address[1] not in bound:
                refused.append("connection refused by the test guard")
                raise ConnectionRefusedError(refused[-1])
            return real(self, address)

        return connect

    real_lookup = socket.getaddrinfo

    def getaddrinfo(host: object, *args: object, **kwargs: object):
        if host in LOOPBACK:
            return real_lookup(host, *args, **kwargs)
        refused.append("name lookup refused by the test guard")
        raise socket.gaierror(refused[-1])

    monkeypatch.setattr(socket.socket, "bind", bind)
    for name in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, name, guarded(name))
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield refused
    # Driver threads may outlive close() briefly; keep their attempts inside this test.
    for thread in set(threading.enumerate()) - before:
        thread.join(5)
    assert refused == []
