"""Explicit, offline configuration validation; no connection or secret lookup."""

import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

type Network = Literal["mainnet", "testnet"]
type AuthMode = Literal["none", "read_only"]

_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
_DNS_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


class ConfigError(ValueError):
    """Sanitized configuration error, never containing input values."""


def _table(value: object, keys: set[str], label: str) -> dict:
    if type(value) is not dict or set(value) != keys:
        raise ConfigError(f"invalid {label} fields")
    return value


def _host(value: object) -> tuple[str, bool]:
    if type(value) is not str or not value:
        raise ConfigError("invalid host")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        if not _DNS_NAME.fullmatch(value) or ".." in value:
            raise ConfigError("invalid host") from None
        return value.lower(), False
    if "%" in value or address.is_unspecified or address.is_multicast:
        raise ConfigError("invalid IP address")
    return str(address), address.is_loopback


def _port(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise ConfigError("invalid port")
    return value


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ConfigError("invalid boolean")
    return value


def _env_name(value: object) -> str:
    if type(value) is not str or not _ENV_NAME.fullmatch(value):
        raise ConfigError("invalid credential reference")
    return value


@dataclass(frozen=True, slots=True, repr=False)
class MongoConfig:
    host: str
    port: int
    auth: AuthMode
    tls: bool
    username_env: str | None = field(default=None)
    password_env: str | None = field(default=None)
    auth_database: str | None = field(default=None)


@dataclass(frozen=True, slots=True, repr=False)
class RestConfig:
    host: str
    port: int
    tls: bool


@dataclass(frozen=True, slots=True, repr=False)
class NetworkConfig:
    network: Network
    enabled: bool
    mongo: MongoConfig
    rest: RestConfig


@dataclass(frozen=True, slots=True, repr=False)
class ReportConfig:
    config_version: int
    networks: tuple[NetworkConfig, ...]


def _mongo(value: object) -> MongoConfig:
    if type(value) is not dict:
        raise ConfigError("invalid mongo fields")
    auth = value.get("auth")
    keys = {"host", "port", "auth", "tls"}
    if auth == "read_only":
        keys |= {"username_env", "password_env", "auth_database"}
    elif auth != "none":
        raise ConfigError("invalid mongo authentication mode")
    table = _table(value, keys, "mongo")
    host, loopback = _host(table["host"])
    port = _port(table["port"])
    tls = _boolean(table["tls"])
    if auth == "none":
        if not loopback:
            raise ConfigError("unauthenticated MongoDB requires literal loopback IP")
        return MongoConfig(host, port, "none", tls)
    if not loopback and not tls:
        raise ConfigError("remote MongoDB requires TLS")
    auth_database = table["auth_database"]
    if auth_database not in ("admin", "catapult"):
        raise ConfigError("unsupported authentication database")
    username = _env_name(table["username_env"])
    password = _env_name(table["password_env"])
    if username == password:
        raise ConfigError("credential references must differ")
    return MongoConfig(host, port, "read_only", tls, username, password, auth_database)


def _rest(value: object) -> RestConfig:
    table = _table(value, {"host", "port", "tls"}, "rest")
    host, loopback = _host(table["host"])
    tls = _boolean(table["tls"])
    if not loopback and not tls:
        raise ConfigError("remote REST requires TLS")
    return RestConfig(host, _port(table["port"]), tls)


def parse_config(data: object) -> ReportConfig:
    root = _table(data, {"config_version", "networks"}, "root")
    if type(root["config_version"]) is not int or root["config_version"] != 1:
        raise ConfigError("unsupported configuration version")
    networks = root["networks"]
    if type(networks) is not dict or not networks or set(networks) - {"mainnet", "testnet"}:
        raise ConfigError("invalid networks")
    result = []
    for name in ("mainnet", "testnet"):
        if name not in networks:
            continue
        table = _table(networks[name], {"enabled", "mongo", "rest"}, "network")
        result.append(
            NetworkConfig(
                name, _boolean(table["enabled"]), _mongo(table["mongo"]), _rest(table["rest"])
            )
        )
    return ReportConfig(1, tuple(result))


def load_config(path: Path) -> ReportConfig:
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, ValueError):
        raise ConfigError("cannot read configuration") from None
    return parse_config(data)
