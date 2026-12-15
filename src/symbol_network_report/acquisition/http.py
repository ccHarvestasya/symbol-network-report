"""HTTP共通取得契約（取得設計6.1）。

固定origin＋固定パス・固定パラメータのGETだけを行う。リダイレクト追従・環境変数プロキシ・
接続先の自動切替をしない。TLSは証明書検証必須、同時接続1。受信はストリームで容量上限と応答期限を
検査し、HTTP 200以外・想定外の圧縮・media type・JSONの重複キー・非有限数を区別して拒否する。
再試行は一時的な失敗に限り、初回を含め最大試行回数・実行予算の範囲で行う。生応答・URL・
資格情報をログ・例外へ残さない。
"""

import json
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from ..core.quality import Source
from ..core.timeutil import utc_ms_from_datetime
from .errors import SourceError
from .http_transport import DeadlineTransport, deadline_scope
from .runtime import AcquisitionLimits, Budget

RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
_AUTH_STATUS = frozenset({401, 403})
_MEDIA_TYPES = frozenset({"application/json"})


@dataclass(frozen=True, slots=True)
class HttpFetch:
    """1操作の取得メタデータと解析済みJSON。生応答は保持しない。"""

    value: Any
    started_at_ms: int
    finished_at_ms: int
    status: int
    attempts: int
    date_ms: int | None = None
    last_modified_ms: int | None = None
    age_seconds: int | None = None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("non-finite number")


def parse_json(body: bytes) -> Any:
    """重複キー・NaN/Infinity・不正UTF-8を拒否するJSON解析。"""
    return json.loads(
        body.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )


def _http_date_ms(text: str | None) -> int | None:
    if text is None or len(text) > 64:
        return None
    try:
        moment = parsedate_to_datetime(text)
    except TypeError, ValueError, IndexError:
        return None
    if moment.utcoffset() is None:
        return None
    return utc_ms_from_datetime(moment)


def retry_after_seconds(text: str | None, now_ms: int) -> float | None:
    """Retry-After（秒またはHTTP-date）を待機秒数へ変換する。不正値はNone。"""
    if text is None:
        return None
    text = text.strip()
    if text.isascii() and text.isdecimal() and len(text) <= 9:
        return float(int(text))
    moment = _http_date_ms(text)
    if moment is None:
        return None
    return max(0.0, (moment - now_ms) / 1000)


def _age(text: str | None) -> int | None:
    if text is None or not text.isascii() or not text.isdecimal() or len(text) > 12:
        return None
    return int(text)


def new_http_client(limits: AcquisitionLimits) -> httpx.Client:
    """固定の安全設定を持つHTTPクライアント。"""
    return httpx.Client(
        timeout=httpx.Timeout(
            limits.http_read_timeout_seconds,
            connect=limits.http_connect_timeout_seconds,
            pool=limits.http_connect_timeout_seconds,
        ),
        transport=DeadlineTransport(),  # TLS検証必須・同時接続1・総期限をソケット操作ごとに適用
        trust_env=False,
        follow_redirects=False,
        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
    )


class HttpJsonSource:
    """1つの固定originに対する読み取り。操作の選択は型付きReaderだけが行う。"""

    def __init__(
        self,
        client: httpx.Client,
        origin: str,
        source: Source,
        limits: AcquisitionLimits,
        budget: Budget,
    ) -> None:
        if source not in (Source.REST, Source.NODEWATCH):
            raise ValueError("http source required")
        self._client = client
        self._origin = origin.rstrip("/")
        self._source = source
        self._limits = limits
        self._budget = budget

    @property
    def clock(self) -> Any:
        return self._budget.clock

    def _error(self, code: str, operation: str, **kwargs: Any) -> SourceError:
        return SourceError(code, self._source, operation, **kwargs)

    def get(
        self,
        operation: str,
        path: str,
        params: dict[str, str] | None = None,
    ) -> HttpFetch:
        """固定GETを再試行付きで実行する。失敗は `SourceError`（最後の試行の理由）。"""
        if not path.startswith("/") or "?" in path or "#" in path:
            raise ValueError("fixed path required")
        clock = self._budget.clock
        started = clock.utc_ms()
        last: SourceError | None = None
        attempts = 0
        for attempt in range(self._limits.max_attempts):
            if attempt:
                assert last is not None
                delay = (
                    self._limits.retry_backoff_seconds[
                        min(attempt - 1, len(self._limits.retry_backoff_seconds) - 1)
                    ]
                    if self._limits.retry_backoff_seconds
                    else 0
                )
                if last.retry_after_seconds is not None:
                    if last.retry_after_seconds > self._limits.max_retry_after_seconds:
                        raise last
                    delay = max(delay, last.retry_after_seconds)
                remaining = self._budget.remaining()
                if remaining is not None and delay >= remaining:
                    raise last
                clock.sleep(delay)
            if self._budget.exhausted():
                if last is not None:
                    raise last
                raise self._error("budget_exhausted", operation)
            attempts += 1
            try:
                value, status, headers = self._attempt(operation, path, params)
            except SourceError as error:
                last = error
                if not error.retryable:
                    raise
                continue
            return HttpFetch(
                value=value,
                started_at_ms=started,
                finished_at_ms=clock.utc_ms(),
                status=status,
                attempts=attempts,
                date_ms=_http_date_ms(headers.get("date")),
                last_modified_ms=_http_date_ms(headers.get("last-modified")),
                age_seconds=_age(headers.get("age")),
            )
        assert last is not None
        raise last

    def _attempt(
        self, operation: str, path: str, params: dict[str, str] | None
    ) -> tuple[Any, int, httpx.Headers]:
        clock = self._budget.clock
        total = self._budget.cap(self._limits.http_total_timeout_seconds)
        if total <= 0:
            raise self._error("budget_exhausted", operation)
        deadline = clock.monotonic() + total
        timeout = httpx.Timeout(
            min(self._limits.http_read_timeout_seconds, total),
            connect=min(self._limits.http_connect_timeout_seconds, total),
            pool=min(self._limits.http_connect_timeout_seconds, total),
        )
        try:
            with (
                deadline_scope(total),
                self._client.stream(
                    "GET",
                    self._origin + path,
                    params=params,
                    follow_redirects=False,
                    timeout=timeout,
                ) as response,
            ):
                status = response.status_code
                if status != 200:
                    raise self._status_error(operation, response)
                headers = response.headers
                encoding = headers.get("content-encoding", "identity").strip().lower()
                if encoding != "identity":
                    raise self._error("invalid_response", operation)
                media = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if media not in _MEDIA_TYPES:
                    raise self._error("invalid_response", operation)
                length = headers.get("content-length")
                if length is not None:
                    if not length.isascii() or not length.isdecimal() or len(length) > 20:
                        raise self._error("invalid_response", operation)
                    if int(length) > self._limits.http_response_byte_limit:
                        raise self._error("byte_limit_exceeded", operation)
                body = bytearray()
                for chunk in response.iter_raw(65536):
                    if clock.monotonic() > deadline:
                        raise self._error("timeout", operation, retryable=True)
                    if len(body) + len(chunk) > self._limits.http_response_byte_limit:
                        raise self._error("byte_limit_exceeded", operation)
                    body.extend(chunk)
                if clock.monotonic() > deadline:
                    raise self._error("timeout", operation, retryable=True)
        except SourceError:
            raise
        except httpx.TimeoutException:
            raise self._error("timeout", operation, retryable=True) from None
        except httpx.TransportError:
            raise self._error("connection_failed", operation, retryable=True) from None
        except httpx.HTTPError:
            raise self._error("connection_failed", operation, retryable=True) from None
        try:
            value = parse_json(bytes(body))
        except ValueError, RecursionError:
            raise self._error("invalid_response", operation) from None
        return value, status, headers

    def _status_error(self, operation: str, response: httpx.Response) -> SourceError:
        status = response.status_code
        if status == 429:
            delay = retry_after_seconds(
                response.headers.get("retry-after"), self._budget.clock.utc_ms()
            )
            return self._error("rate_limited", operation, retryable=True, retry_after_seconds=delay)
        if status in RETRYABLE_STATUS:
            delay = retry_after_seconds(
                response.headers.get("retry-after"), self._budget.clock.utc_ms()
            )
            return self._error("http_error", operation, retryable=True, retry_after_seconds=delay)
        if status in _AUTH_STATUS:
            return self._error("authentication_failed", operation)
        if status == 404:
            return self._error("source_missing", operation)
        if status in (405, 501):
            return self._error("unsupported_operation", operation)
        return self._error("http_error", operation)
