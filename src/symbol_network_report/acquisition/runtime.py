"""取得の時計・実行予算・上限（基本設計7.1、取得設計4.6/5.2/6.1、運用設計2.2）。

経過時間・予算は単調時計、取得時刻はUTCミリ秒で扱う。試験では `Clock` を差し替えて実時間待ちを避ける。
上限は設定可能な初期値であり、運用設定（Phase 07）から与える。
"""

import time
from dataclasses import dataclass

from ..core.config import CollectionSettings, TransportSettings
from ..core.numeric import require_int
from ..core.timeutil import now_utc_ms


class Clock:
    """実時計。`monotonic` は秒、`utc_ms` は整数UTCミリ秒。"""

    def monotonic(self) -> float:
        return time.monotonic()

    def utc_ms(self) -> int:
        return now_utc_ms()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class Budget:
    """実行全体の取得予算。期限は単調時計で判定し、期限後は新しい取得・再試行を開始しない。"""

    def __init__(self, clock: Clock, seconds: float | None) -> None:
        self._clock = clock
        self._deadline = None if seconds is None else clock.monotonic() + seconds

    @classmethod
    def unlimited(cls, clock: Clock | None = None) -> Budget:
        return cls(clock or Clock(), None)

    @property
    def clock(self) -> Clock:
        return self._clock

    def remaining(self) -> float | None:
        """残り秒数（無制限はNone、期限後は0以下）。"""
        if self._deadline is None:
            return None
        return self._deadline - self._clock.monotonic()

    def exhausted(self) -> bool:
        remaining = self.remaining()
        return remaining is not None and remaining <= 0

    def cap(self, seconds: float) -> float:
        """指定秒数と残り予算の小さい方。"""
        remaining = self.remaining()
        return seconds if remaining is None else min(seconds, remaining)


@dataclass(frozen=True, slots=True)
class AcquisitionLimits:
    """取得上限。初期値は取得設計4.6/5.2/6.1、運用設計2.2の設定可能な初期値。"""

    chunk_size: int = 500
    min_chunk_size: int = 50
    mongo_max_time_ms: int = 10_000
    mongo_batch_size: int = 500
    transaction_row_limit: int = 20_000
    transaction_byte_limit: int = 32 * 1024 * 1024
    statement_document_limit: int = 20_000
    statement_element_limit: int = 100_000
    statement_byte_limit: int = 32 * 1024 * 1024
    http_connect_timeout_seconds: int = 5
    http_read_timeout_seconds: int = 15
    http_total_timeout_seconds: int = 30
    http_response_byte_limit: int = 16 * 1024 * 1024
    nodewatch_row_limit: int = 20_000
    max_attempts: int = 3
    retry_backoff_seconds: tuple[int, ...] = (1, 2)
    max_retry_after_seconds: int = 60
    provisional_height_limit: int = 2000
    finalized_height_limit: int = 4000

    def __post_init__(self) -> None:
        for name in (
            "chunk_size",
            "min_chunk_size",
            "mongo_max_time_ms",
            "mongo_batch_size",
            "transaction_row_limit",
            "transaction_byte_limit",
            "statement_document_limit",
            "statement_element_limit",
            "statement_byte_limit",
            "http_connect_timeout_seconds",
            "http_read_timeout_seconds",
            "http_total_timeout_seconds",
            "http_response_byte_limit",
            "nodewatch_row_limit",
            "max_attempts",
            "max_retry_after_seconds",
            "provisional_height_limit",
            "finalized_height_limit",
        ):
            require_int(getattr(self, name), 1)
        if self.min_chunk_size > self.chunk_size:
            raise ValueError("min_chunk_size must not exceed chunk_size")
        for delay in self.retry_backoff_seconds:
            require_int(delay, 0)

    @classmethod
    def from_settings(
        cls, collection: CollectionSettings, transport: TransportSettings
    ) -> AcquisitionLimits:
        """運用設定の該当項目を反映する。取引・Statement・HTTP容量上限は取得設計の初期値。"""
        return cls(
            chunk_size=collection.chunk_size,
            min_chunk_size=collection.min_chunk_size,
            mongo_max_time_ms=transport.mongo_max_time_ms,
            http_connect_timeout_seconds=transport.http_connect_timeout_seconds,
            http_read_timeout_seconds=transport.http_read_timeout_seconds,
            http_total_timeout_seconds=transport.http_total_timeout_seconds,
            max_attempts=transport.max_attempts,
            provisional_height_limit=collection.provisional_height_limit,
            finalized_height_limit=collection.finalized_height_limit,
        )
