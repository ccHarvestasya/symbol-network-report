"""Offline configuration rejection tests."""

from copy import deepcopy

import pytest

from symbol_network_report.config import ConfigError, parse_config


def config() -> dict:
    return {
        "config_version": 1,
        "networks": {
            "testnet": {
                "enabled": False,
                "mongo": {"host": "127.0.0.1", "port": 27017, "auth": "none", "tls": False},
                "rest": {"host": "::1", "port": 3000, "tls": False},
            }
        },
    }


def test_loopback_configuration() -> None:
    result = parse_config(config())
    assert result.networks[0].network == "testnet"
    assert result.networks[0].enabled is False
    assert result.networks[0].mongo.host == "127.0.0.1"
    assert "127.0.0.1" not in repr(result.networks[0].mongo)


@pytest.mark.parametrize("host", ["localhost", "192.0.2.1", "example.org", "127.0.0.1/?x=1"])
def test_unauthenticated_remote_or_uri_rejected(host: str) -> None:
    data = config()
    data["networks"]["testnet"]["mongo"]["host"] = host
    with pytest.raises(ConfigError):
        parse_config(data)


def test_remote_read_only_requires_tls() -> None:
    data = config()
    mongo = data["networks"]["testnet"]["mongo"]
    mongo.update(
        host="mongo.example.org",
        auth="read_only",
        username_env="SNR_DB_USER",
        password_env="SNR_DB_PASSWORD",
        auth_database="catapult",
    )
    with pytest.raises(ConfigError, match="requires TLS"):
        parse_config(data)
    mongo["tls"] = True
    assert parse_config(data).networks[0].mongo.auth == "read_only"


def test_remote_rest_requires_tls() -> None:
    data = config()
    data["networks"]["testnet"]["rest"]["host"] = "rest.example.org"
    with pytest.raises(ConfigError, match="requires TLS"):
        parse_config(data)


def test_unknown_and_secret_fields_rejected_without_echo() -> None:
    data = config()
    data["networks"]["testnet"]["mongo"]["password"] = "secret-value"
    with pytest.raises(ConfigError) as exc:
        parse_config(data)
    assert "secret-value" not in str(exc.value)


def test_invalid_types_and_versions() -> None:
    data = config()
    for invalid in (True, 2, "1"):
        candidate = deepcopy(data)
        candidate["config_version"] = invalid
        with pytest.raises(ConfigError):
            parse_config(candidate)
    data["networks"]["testnet"]["mongo"]["port"] = True
    with pytest.raises(ConfigError):
        parse_config(data)
