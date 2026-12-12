"""HTTP応答の総期限をソケット操作ごとに守ること（取得設計6.1、独立レビュー指摘）。"""

import socket
import threading
import time

import pytest

from symbol_network_report.acquisition.errors import SourceError
from symbol_network_report.acquisition.http import HttpJsonSource, new_http_client
from symbol_network_report.acquisition.http_transport import deadline_scope
from symbol_network_report.acquisition.runtime import AcquisitionLimits, Budget
from symbol_network_report.core.quality import Source

STALL_HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{"


class StallingServer:
    """指定のバイト列を送った後、接続を閉じずに無通信になるloopbackサーバー。"""

    def __init__(self, payload: bytes, drip: int = 0, interval: float = 0.0) -> None:
        self._payload = payload
        self._drip = drip
        self._interval = interval
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._release = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        connection, _ = self._listener.accept()
        with connection:
            connection.recv(65536)
            if self._payload:
                connection.sendall(self._payload)
            for _ in range(self._drip):  # 期限直前まで少しずつ送り、その後無通信になる
                if self._release.wait(self._interval):
                    return
                connection.sendall(b" ")
            self._release.wait(30)

    def close(self) -> None:
        self._release.set()
        self._thread.join(5)
        self._listener.close()


@pytest.fixture
def stalling():
    servers: list[StallingServer] = []

    def make(payload: bytes, drip: int = 0, interval: float = 0.0) -> StallingServer:
        server = StallingServer(payload, drip, interval)
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.close()


def fetch(port: int, total: int = 1) -> tuple[SourceError, float]:
    limits = AcquisitionLimits(
        http_connect_timeout_seconds=5,
        http_read_timeout_seconds=10,
        http_total_timeout_seconds=total,
        max_attempts=1,
    )
    client = new_http_client(limits)
    source = HttpJsonSource(
        client, f"http://127.0.0.1:{port}", Source.REST, limits, Budget.unlimited()
    )
    started = time.monotonic()
    with client, pytest.raises(SourceError) as error:
        source.get("rest_node_info", "/node/info")
    return error.value, time.monotonic() - started


@pytest.mark.parametrize("payload", [STALL_HEAD, b"", b"HTTP/1.1 200 OK\r\n"])
def test_stall_is_cut_at_total_deadline(stalling, payload):
    # 本文途中・ヘッダ前・ヘッダ途中のどこで無通信になっても、読み取りタイムアウト(10秒)ではなく
    # 総期限(1秒)で打ち切る。
    error, elapsed = fetch(stalling(payload).port)
    assert error.code == "timeout" and error.retryable
    assert elapsed < 3


def test_stall_after_trickle_does_not_extend_deadline(stalling):
    # 各受信は読み取りタイムアウト内に届くが、期限直前から無通信になる。受信ごとに残り時間を
    # 反映しなければ、総期限(2秒)を読み取りタイムアウト分まで超えて待つ。
    error, elapsed = fetch(stalling(STALL_HEAD, drip=3, interval=0.6).port, total=2)
    assert error.code == "timeout"
    assert elapsed < 2.6


def test_deadline_scope_requires_positive_and_restores():
    with pytest.raises(ValueError):
        with deadline_scope(0):
            pass
    from symbol_network_report.acquisition import http_transport

    with deadline_scope(5):
        assert http_transport._DEADLINE.get() is not None
    assert http_transport._DEADLINE.get() is None
