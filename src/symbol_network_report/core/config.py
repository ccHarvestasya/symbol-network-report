"""TOML運用設定の読み込み・検証と秘密情報の分離（運用設計3.2〜3.4）。

未知キー・型不一致・範囲外・重複・非有限値を拒否し、暗黙の型変換や環境変数展開をしない。
構造・共通設定の不正は設定全体を拒否する。network固有の接続設定（REST origin・MongoDB接続・認証方式）の
内容不備は当該networkの `connection_problems` に局所化し、他networkとNodewatchの設定は利用可能とする
（運用設計3.4）。
秘密情報は `secrets.toml` だけから読み、運用設定・digest・エラーメッセージ・reprへ含めない。
参照CLIは `load_reference_settings` だけを使い、秘密ファイルを読まない。
"""

import ipaddress
import os
import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from .canonical import CanonicalContent
from .identifiers import NetworkIdentifier
from .numeric import I64_MAX
from .paths import check_private

CONFIG_VERSION = 1
_MAX_CONFIG_BYTES = 1024 * 1024
# 整数設定の上限は、SQLiteのINTEGER（符号付き64bit、保存設計2.2）に保存でき、ミリ秒・バイトへ
# 換算しても同じ範囲に収まる値とする。運用上の上限は設計に従い個別に定める。
_MINUTES_MAX = I64_MAX // 60_000
_SECONDS_MAX = I64_MAX // 1000
_DAYS_MAX = I64_MAX // 86_400_000
_MIB_MAX = I64_MAX // (1024 * 1024)
_LOG_LEVELS = frozenset({"debug", "info", "warning", "error"})
_AUTH_MODES = frozenset({"none", "password"})
_DNS_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_DATABASE_NAME = re.compile(r"[A-Za-z0-9_-]{1,63}")
_TIME_OF_DAY = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_LOOPBACK_NAMES = frozenset({"localhost"})


class ConfigError(ValueError):
    """設定・秘密ファイルの不備。キーの位置と理由だけを持ち、入力値を含めない。"""

    def __init__(self, location: str, reason: str) -> None:
        super().__init__(f"{location}: {reason}")
        self.location = location
        self.reason = reason


# ---- 値の検証部品 -----------------------------------------------------------------------------


def _int(minimum: int, maximum: int = I64_MAX) -> Callable[[str, object], int]:
    def check(location: str, value: object) -> int:
        if type(value) is not int:
            raise ConfigError(location, "integer_required")
        if not minimum <= value <= maximum:
            raise ConfigError(location, "out_of_range")
        return value

    return check


def _bool(location: str, value: object) -> bool:
    if type(value) is not bool:
        raise ConfigError(location, "boolean_required")
    return value


def _choice(choices: frozenset[str]) -> Callable[[str, object], str]:
    def check(location: str, value: object) -> str:
        if type(value) is not str or value not in choices:
            raise ConfigError(location, "unsupported_value")
        return value

    return check


def _pattern(pattern: re.Pattern[str]) -> Callable[[str, object], str]:
    def check(location: str, value: object) -> str:
        if type(value) is not str or not pattern.fullmatch(value):
            raise ConfigError(location, "invalid_format")
        return value

    return check


def _optional(check: Callable[[str, object], Any]) -> Callable[[str, object], Any]:
    """TOMLにnullはないため、省略時の既定値 `None` だけを未指定として扱う。"""

    def wrapped(location: str, value: object) -> Any:
        return None if value is None else check(location, value)

    return wrapped


def _absolute_path(location: str, value: object) -> Path:
    if type(value) is not str or not value or "\x00" in value:
        raise ConfigError(location, "path_required")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ConfigError(location, "absolute_path_required")
    return path


def _rest_origin(location: str, value: object) -> str:
    """資格情報・query・fragment・任意pathを持たないHTTP(S) originへ正規化する。"""
    if type(value) is not str or not value.isascii() or not value.isprintable() or " " in value:
        raise ConfigError(location, "invalid_origin")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ConfigError(location, "invalid_origin") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(location, "invalid_origin")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ConfigError(location, "credentials_not_allowed")
    if parts.query or parts.fragment or value.endswith(("?", "#")) or parts.path not in ("", "/"):
        raise ConfigError(location, "origin_only")
    host = _host(location, parts.hostname)
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")


def _host(location: str, value: object) -> str:
    if type(value) is not str or not value:
        raise ConfigError(location, "invalid_host")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        if not _DNS_NAME.fullmatch(value) or ".." in value:
            raise ConfigError(location, "invalid_host") from None
        return value.lower()
    if address.is_unspecified or address.is_multicast or "%" in value:
        raise ConfigError(location, "invalid_host")
    return str(address)


def _is_loopback(host: str) -> bool:
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# ---- 設定モデル -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConfigProblem:
    """network固有の接続設定の不備1件。キーの位置と理由だけを持ち、入力値を含めない。"""

    location: str
    reason: str

    def to_error(self) -> ConfigError:
        return ConfigError(self.location, self.reason)


@dataclass(frozen=True, slots=True)
class NetworkSettings:
    """network別の希望設定。不正な接続項目は `None` とし、理由を `connection_problems` に持つ。"""

    chain_enabled: bool = False
    nodewatch_enabled: bool = False
    chain_period_minutes: int = 30
    chain_phase_minutes: int = 23
    nodewatch_period_minutes: int = 30
    nodewatch_phase_minutes: int = 23
    rest_origin: str | None = None
    mongo_host: str | None = None
    mongo_port: int | None = None
    mongo_database: str | None = "catapult"
    mongo_auth_mode: str | None = None
    connection_problems: tuple[ConfigProblem, ...] = ()


@dataclass(frozen=True, slots=True)
class CollectionSettings:
    provisional_height_limit: int = 2000
    finalized_height_limit: int = 4000
    repair_height_limit: int = 2000
    chunk_size: int = 500
    min_chunk_size: int = 50
    chunk_interval_ms: int = 100
    acquisition_deadline_seconds: int = 300
    finish_target_seconds: int = 540
    hard_deadline_seconds: int = 600


@dataclass(frozen=True, slots=True)
class TransportSettings:
    mongo_max_time_ms: int = 10_000
    http_connect_timeout_seconds: int = 5
    http_read_timeout_seconds: int = 15
    http_total_timeout_seconds: int = 30
    max_attempts: int = 3


@dataclass(frozen=True, slots=True)
class LoadSettings:
    min_available_memory_mib: int = 4096
    max_iowait_percent: int = 10
    max_source_block_age_seconds: int = 600
    history_min_free_percent: int = 10
    write_min_free_percent: int = 5


@dataclass(frozen=True, slots=True)
class HistorySettings:
    initial_history_days: int = 120
    transaction_guarantee_days: int = 120
    superseded_provisional_days: int = 120


@dataclass(frozen=True, slots=True)
class BackupSettings:
    enabled: bool = True
    directory: Path | None = None
    daily_time_jst: str = "03:10"
    retain_successful: int = 7
    retry_interval_minutes: int = 30
    deadline_seconds: int = 1500


@dataclass(frozen=True, slots=True)
class ReferenceSettings:
    """参照上限。初期値は上限であり、管理設定では安全側（小さい値）にだけ変更できる（参照設計5.2）。"""

    max_request_bytes: int = 64 * 1024
    max_response_bytes: int = 4 * 1024 * 1024
    max_metrics: int = 8
    default_page_size: int = 100
    max_page_size: int = 500
    max_period_days: int = 366
    max_detail_days: int = 31
    max_windows: int = 10_000
    max_input_elements: int = 1_000_000
    max_change_scan: int = 10_000
    deadline_seconds: int = 10
    max_readers: int = 2


@dataclass(frozen=True, slots=True)
class ExportSettings:
    enabled: bool = False
    directory: Path | None = None
    profiles: tuple[()] = ()


@dataclass(frozen=True, slots=True)
class LoggingSettings:
    level: str = "info"
    retention_days: int = 90


@dataclass(frozen=True, slots=True)
class MaintenanceSettings:
    purge_enabled: bool = False


@dataclass(frozen=True, slots=True)
class ReportConfig:
    """検証済みの非秘密運用設定。"""

    config_version: int = CONFIG_VERSION
    networks: Mapping[NetworkIdentifier, NetworkSettings] = field(
        default_factory=lambda: MappingProxyType({n: NetworkSettings() for n in NetworkIdentifier})
    )
    collection: CollectionSettings = CollectionSettings()
    transport: TransportSettings = TransportSettings()
    load: LoadSettings = LoadSettings()
    history: HistorySettings = HistorySettings()
    backup: BackupSettings = BackupSettings()
    reference: ReferenceSettings = ReferenceSettings()
    export: ExportSettings = ExportSettings()
    logging: LoggingSettings = LoggingSettings()
    maintenance: MaintenanceSettings = MaintenanceSettings()

    def canonical_value(self) -> dict[str, object]:
        """正準digest用の値。既定値を補った正規化後の内容で表す。"""
        result: dict[str, object] = {"config_version": self.config_version}
        result["networks"] = {
            network.config_name: _section_value(settings)
            for network, settings in sorted(self.networks.items())
        }
        for name in _SECTION_TYPES:
            result[name] = _section_value(getattr(self, name))
        return result

    def digest(self) -> bytes:
        """非秘密設定の正準digest（`collection_runs.config_digest` 等で使用）。"""
        return CanonicalContent.create("config", self.canonical_value()).digest

    def require_chain_connection(self, network: NetworkIdentifier) -> NetworkSettings:
        """networkのオンチェーン取得に使う接続設定を返す。不備があれば当該networkだけを拒否する。

        Nodewatchは固定URLのため本検査の対象外（取得設計6.5）。
        """
        settings = self.networks[network]
        if settings.connection_problems:
            raise settings.connection_problems[0].to_error()
        for key in _REQUIRED_CONNECTION_FIELDS:
            if getattr(settings, key) is None:
                raise ConfigError(f"networks.{network.config_name}.{key}", "required")
        return settings


def _section_value(section: object) -> dict[str, object]:
    value: dict[str, object] = {}
    for item in fields(section):
        raw = getattr(section, item.name)
        if isinstance(raw, Path):
            raw = str(raw)
        elif item.name == "connection_problems":
            raw = [[problem.location, problem.reason] for problem in raw]
        value[item.name] = raw
    return value


def _profiles(location: str, value: object) -> tuple[()]:
    # 静的出力プロファイルの項目はP06-08で確定する。それまでは空配列だけを受け付ける。
    if type(value) is not list:
        raise ConfigError(location, "array_required")
    if value:
        raise ConfigError(location, "profiles_not_supported_yet")
    return ()


# 周期は最小15分（運用設計1.2）。位相は周期未満を関連制約で検査する。
_PERIOD = _int(15, _MINUTES_MAX)
_PHASE = _int(0, _MINUTES_MAX)
_SECONDS = _int(1, _SECONDS_MAX)
_DAYS = _int(1, _DAYS_MAX)

_SCHEDULE_FIELDS: dict[str, Callable[[str, object], Any]] = {
    "chain_enabled": _bool,
    "nodewatch_enabled": _bool,
    "chain_period_minutes": _PERIOD,
    "chain_phase_minutes": _PHASE,
    "nodewatch_period_minutes": _PERIOD,
    "nodewatch_phase_minutes": _PHASE,
}

# 接続項目: TOML上の型が違えば構造不正として全体を拒否し、内容の不備は当該networkに局所化する。
_CONNECTION_FIELDS: dict[str, tuple[type, Callable[[str, object], Any]]] = {
    "rest_origin": (str, _rest_origin),
    "mongo_host": (str, _host),
    "mongo_port": (int, _int(1, 65535)),
    "mongo_database": (str, _pattern(_DATABASE_NAME)),
    "mongo_auth_mode": (str, _choice(_AUTH_MODES)),
}
_REQUIRED_CONNECTION_FIELDS = (
    "rest_origin",
    "mongo_host",
    "mongo_port",
    "mongo_database",
    "mongo_auth_mode",
)

_SECTION_FIELDS: dict[str, dict[str, Callable[[str, object], Any]]] = {
    "collection": {
        "provisional_height_limit": _int(1),
        "finalized_height_limit": _int(1),
        "repair_height_limit": _int(1),
        "chunk_size": _int(1),
        "min_chunk_size": _int(1),
        "chunk_interval_ms": _int(1),
        "acquisition_deadline_seconds": _SECONDS,
        "finish_target_seconds": _SECONDS,
        "hard_deadline_seconds": _SECONDS,
    },
    "transport": {
        "mongo_max_time_ms": _int(1),
        "http_connect_timeout_seconds": _SECONDS,
        "http_read_timeout_seconds": _SECONDS,
        "http_total_timeout_seconds": _SECONDS,
        "max_attempts": _int(1),
    },
    "load": {
        "min_available_memory_mib": _int(1, _MIB_MAX),
        "max_iowait_percent": _int(1, 100),
        "max_source_block_age_seconds": _SECONDS,
        "history_min_free_percent": _int(1, 100),
        "write_min_free_percent": _int(1, 100),
    },
    "history": {
        "initial_history_days": _DAYS,
        # 保持保証の短縮は通常設定にしない（運用設計3.3）。
        "transaction_guarantee_days": _int(120, _DAYS_MAX),
        "superseded_provisional_days": _int(120, _DAYS_MAX),
    },
    "backup": {
        "enabled": _bool,
        "directory": _optional(_absolute_path),
        "daily_time_jst": _pattern(_TIME_OF_DAY),
        "retain_successful": _int(1),
        # 毎分の連続再試行は禁止（運用設計1.4）。
        "retry_interval_minutes": _int(2, _MINUTES_MAX),
        "deadline_seconds": _SECONDS,
    },
    "reference": {
        name: _int(1, getattr(ReferenceSettings(), name))
        for name in ReferenceSettings.__dataclass_fields__
    },
    "export": {
        "enabled": _bool,
        "directory": _optional(_absolute_path),
        "profiles": _profiles,
    },
    "logging": {
        "level": _choice(_LOG_LEVELS),
        "retention_days": _DAYS,
    },
    "maintenance": {"purge_enabled": _bool},
}

_SECTION_TYPES: dict[str, type] = {
    "collection": CollectionSettings,
    "transport": TransportSettings,
    "load": LoadSettings,
    "history": HistorySettings,
    "backup": BackupSettings,
    "reference": ReferenceSettings,
    "export": ExportSettings,
    "logging": LoggingSettings,
    "maintenance": MaintenanceSettings,
}


def _table(location: str, value: object) -> dict[str, object]:
    if type(value) is not dict:
        raise ConfigError(location, "table_required")
    return value


def _parse_section(
    location: str,
    raw: object,
    validators: Mapping[str, Callable[[str, object], Any]],
    model: type,
) -> Any:
    table = _table(location, raw)
    for key in table:
        if key not in validators:
            raise ConfigError(f"{location}.{key}", "unknown_key")
    values = {key: validators[key](f"{location}.{key}", value) for key, value in table.items()}
    return model(**values)


def _parse_network(location: str, raw: object) -> NetworkSettings:
    table = _table(location, raw)
    for key in table:
        if key not in _SCHEDULE_FIELDS and key not in _CONNECTION_FIELDS:
            raise ConfigError(f"{location}.{key}", "unknown_key")
    values: dict[str, Any] = {
        key: _SCHEDULE_FIELDS[key](f"{location}.{key}", value)
        for key, value in table.items()
        if key in _SCHEDULE_FIELDS
    }
    problems: list[ConfigProblem] = []
    for key, (expected_type, check) in _CONNECTION_FIELDS.items():
        if key not in table:
            continue
        key_location = f"{location}.{key}"
        if type(table[key]) is not expected_type:
            reason = "integer_required" if expected_type is int else "string_required"
            raise ConfigError(key_location, reason)
        try:
            values[key] = check(key_location, table[key])
        except ConfigError as error:
            problems.append(ConfigProblem(error.location, error.reason))
            values[key] = None
    settings = NetworkSettings(**values)
    for kind in ("chain", "nodewatch"):
        period = getattr(settings, f"{kind}_period_minutes")
        if getattr(settings, f"{kind}_phase_minutes") >= period:
            raise ConfigError(f"{location}.{kind}_phase_minutes", "phase_not_below_period")
    invalid = {problem.location for problem in problems}
    if settings.chain_enabled:
        # 接続先・認証方式の未指定を自動的な接続許可としない（運用設計3.3）。
        for key in _REQUIRED_CONNECTION_FIELDS:
            key_location = f"{location}.{key}"
            if getattr(settings, key) is None and key_location not in invalid:
                problems.append(ConfigProblem(key_location, "required_when_chain_enabled"))
    if settings.mongo_auth_mode == "none" and settings.mongo_host is not None:
        if not _is_loopback(settings.mongo_host):
            problems.append(
                ConfigProblem(f"{location}.mongo_host", "unauthenticated_requires_loopback")
            )
    return replace(settings, connection_problems=tuple(problems))


def _cross_check(config: ReportConfig) -> None:
    c = config.collection
    if c.min_chunk_size > c.chunk_size:
        raise ConfigError("collection.min_chunk_size", "exceeds_chunk_size")
    if not c.acquisition_deadline_seconds < c.finish_target_seconds < c.hard_deadline_seconds:
        raise ConfigError("collection", "deadline_order_invalid")
    if config.load.write_min_free_percent > config.load.history_min_free_percent:
        raise ConfigError("load.write_min_free_percent", "exceeds_history_min_free_percent")
    if config.reference.default_page_size > config.reference.max_page_size:
        raise ConfigError("reference.default_page_size", "exceeds_max_page_size")


def parse_config(data: object) -> ReportConfig:
    """`tomllib` で解析済みの表を検証して `ReportConfig` を返す。"""
    root = _table("config", data)
    if root.get("config_version") != CONFIG_VERSION or type(root.get("config_version")) is not int:
        raise ConfigError("config_version", "unsupported_config_version")
    sections: dict[str, Any] = {}
    networks = {n: NetworkSettings() for n in NetworkIdentifier}
    for key, value in root.items():
        if key == "config_version":
            continue
        if key == "networks":
            for name, raw in _table("networks", value).items():
                if name not in ("mainnet", "testnet"):
                    raise ConfigError(f"networks.{name}", "unknown_network")
                networks[NetworkIdentifier.from_name(name)] = _parse_network(
                    f"networks.{name}", raw
                )
        elif key in _SECTION_FIELDS:
            sections[key] = _parse_section(key, value, _SECTION_FIELDS[key], _SECTION_TYPES[key])
        else:
            raise ConfigError(key, "unknown_key")
    config = ReportConfig(networks=MappingProxyType(networks), **sections)
    _cross_check(config)
    return config


def _read_toml(path: Path, location: str, *, private: bool) -> dict[str, Any]:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise ConfigError(location, "file_not_found") from None
    except OSError:
        raise ConfigError(location, "file_unreadable") from None
    try:
        info = os.fstat(descriptor)
        if private:
            try:
                check_private(info, directory=False)
            except PermissionError as error:
                raise ConfigError(location, str(error)) from None
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            data = handle.read(_MAX_CONFIG_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(data) > _MAX_CONFIG_BYTES:
        raise ConfigError(location, "file_too_large")
    try:
        return tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise ConfigError(location, "invalid_utf8") from None
    except tomllib.TOMLDecodeError:
        # 解析エラーのメッセージは入力断片を含み得るため伝えない。
        raise ConfigError(location, "toml_syntax_error") from None


def load_config(path: Path) -> ReportConfig:
    """運用設定ファイルを読み込み、全体を検証する。秘密ファイルは読まない。"""
    return parse_config(_read_toml(path, "config", private=False))


def load_reference_settings(path: Path) -> tuple[ReferenceSettings, bool]:
    """参照CLI用に `[reference]` だけを検証して返す。

    収集設定の不備に依存せず、参照設定が読めない・不正な場合は安全な既定上限を返す（運用設計3.4）。
    戻り値の2番目は既定値へ置き換えたかどうか。
    """
    try:
        root = _read_toml(path, "config", private=False)
        if root.get("config_version") != CONFIG_VERSION or type(root["config_version"]) is not int:
            return ReferenceSettings(), True
        raw = root.get("reference", {})
        settings: ReferenceSettings = _parse_section(
            "reference", raw, _SECTION_FIELDS["reference"], ReferenceSettings
        )
        if settings.default_page_size > settings.max_page_size:
            return ReferenceSettings(), True
        return settings, False
    except ConfigError:
        return ReferenceSettings(), True


# ---- 秘密情報 ---------------------------------------------------------------------------------


class SecretStr:
    """repr・strに値を出さない秘密文字列。値は `reveal()` でだけ取り出す。"""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "SecretStr('***')"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("SecretStr cannot be pickled")


@dataclass(frozen=True, slots=True)
class MongoCredentials:
    """MongoDB読み取り専用ユーザーの資格情報。reprに秘密を含めない。"""

    username: SecretStr
    password: SecretStr
    auth_source: str


@dataclass(frozen=True, slots=True)
class Secrets:
    mongo: Mapping[NetworkIdentifier, MongoCredentials]


_MAX_SECRET_LENGTH = 1024


def _secret_text(location: str, value: object) -> str:
    if type(value) is not str or not value or len(value) > _MAX_SECRET_LENGTH:
        raise ConfigError(location, "invalid_secret")
    if not value.isprintable():
        raise ConfigError(location, "invalid_secret")
    return value


def parse_secrets(data: object) -> Secrets:
    root = _table("secrets", data)
    for key in root:
        if key != "networks":
            raise ConfigError(f"secrets.{key}", "unknown_key")
    credentials: dict[NetworkIdentifier, MongoCredentials] = {}
    for name, raw in _table("secrets.networks", root.get("networks", {})).items():
        location = f"secrets.networks.{name}"
        if name not in ("mainnet", "testnet"):
            raise ConfigError(location, "unknown_network")
        table = _table(location, raw)
        expected = {"username", "password", "auth_source"}
        for key in table:
            if key not in expected:
                raise ConfigError(f"{location}.{key}", "unknown_key")
        missing = sorted(expected - table.keys())
        if missing:
            raise ConfigError(f"{location}.{missing[0]}", "required")
        credentials[NetworkIdentifier.from_name(name)] = MongoCredentials(
            username=SecretStr(_secret_text(f"{location}.username", table["username"])),
            password=SecretStr(_secret_text(f"{location}.password", table["password"])),
            auth_source=_pattern(_DATABASE_NAME)(f"{location}.auth_source", table["auth_source"]),
        )
    return Secrets(MappingProxyType(credentials))


def load_secrets(path: Path) -> Secrets:
    """所有者限定（0600以下）の秘密ファイルを読み込む。権限が不適合なら拒否する。"""
    return parse_secrets(_read_toml(path, "secrets", private=True))


def mongo_credentials_for(
    config: ReportConfig, secrets: Secrets | None, network: NetworkIdentifier
) -> MongoCredentials | None:
    """networkのMongoDB資格情報を返す。認証なしは `None`。不備は当該networkの接続だけを拒否する。"""
    settings = config.require_chain_connection(network)
    if settings.mongo_auth_mode != "password":
        return None
    location = f"secrets.networks.{network.config_name}"
    if secrets is None or network not in secrets.mongo:
        raise ConfigError(location, "credentials_missing")
    return secrets.mongo[network]
