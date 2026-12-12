"""UTCミリ秒・Symbol時刻・RFC3339の変換（取得設計3.1/7.1、参照設計3.3）。

秒からミリ秒への変換・時刻差の計算は整数で行い、`float` を介さない。
"""

from datetime import UTC, datetime, timedelta

from .numeric import I64_MAX, NumericCodecError, require_int

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# `datetime` で表現できるUTCミリ秒の範囲（0001-01-01〜9999-12-31）。
MIN_UTC_MS = -62_135_596_800_000
MAX_UTC_MS = 253_402_300_799_999


def utc_ms_from_datetime(value: object) -> int:
    """timezone-awareな時刻を整数UTCミリ秒へ変換する（1ms未満は切り捨て）。"""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise NumericCodecError("aware_datetime_required")
    delta = value - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1000 + delta.microseconds // 1000


def datetime_from_utc_ms(value: object) -> datetime:
    milliseconds = require_int(value, MIN_UTC_MS, MAX_UTC_MS)
    return _EPOCH + timedelta(milliseconds=milliseconds)


def now_utc_ms() -> int:
    return utc_ms_from_datetime(datetime.now(UTC))


def symbol_timestamp_to_utc_ms(epoch_adjustment_seconds: object, timestamp_ms: object) -> int:
    """Symbol epochからのミリ秒を正規化UTCミリ秒へ変換する。

    適用epochが未確認の場合は呼び出さず、原時刻とNULL・理由を保持する（取得設計7.1）。
    """
    epoch = require_int(epoch_adjustment_seconds, 0, I64_MAX)
    timestamp = require_int(timestamp_ms, 0, I64_MAX)
    return require_int(epoch * 1000 + timestamp, 0, MAX_UTC_MS)


def format_rfc3339_ms(value: object) -> str:
    """UTCミリ秒を `YYYY-MM-DDTHH:MM:SS.mmmZ` 形式へ変換する。"""
    moment = datetime_from_utc_ms(value)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
