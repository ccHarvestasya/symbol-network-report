import os
import tomllib
from pathlib import Path

import pytest

from symbol_network_report.core.config import (
    ConfigError,
    ReferenceSettings,
    ReportConfig,
    load_config,
    load_reference_settings,
    load_secrets,
    mongo_credentials_for,
    parse_config,
)
from symbol_network_report.core.identifiers import NetworkIdentifier

FIXTURE = Path(__file__).parent.parent / "fixtures" / "config" / "full.toml"
MAINNET = NetworkIdentifier.MAINNET
TESTNET = NetworkIdentifier.TESTNET

SECRETS = """
[networks.testnet]
username = "reader-user"
password = "s3cr3t-value"
auth_source = "admin"
"""


def parse(text: str) -> ReportConfig:
    return parse_config(tomllib.loads("config_version = 1\n" + text))


def error_of(text: str) -> ConfigError:
    with pytest.raises(ConfigError) as caught:
        parse(text)
    return caught.value


def test_minimal_config_uses_frozen_defaults():
    """省略した項目が運用設計3.3の既定値になり、収集は両networkとも無効であること。"""
    config = parse("")
    assert not config.networks[MAINNET].chain_enabled
    assert not config.networks[TESTNET].nodewatch_enabled
    assert config.networks[MAINNET].chain_phase_minutes == 23
    assert config.collection.finalized_height_limit == 4000
    assert config.collection.hard_deadline_seconds == 600
    assert config.transport.mongo_max_time_ms == 10_000
    assert config.load.min_available_memory_mib == 4096
    assert config.history.transaction_guarantee_days == 120
    assert config.backup.daily_time_jst == "03:10" and config.backup.retain_successful == 7
    assert config.reference == ReferenceSettings()
    assert config.reference.max_readers == 2
    assert not config.export.enabled and not config.maintenance.purge_enabled
    assert config.logging.retention_days == 90


def test_full_fixture_loads_and_normalizes():
    """全セクションを含む設定を読み込み、originを正規化すること。"""
    config = load_config(FIXTURE)
    assert config.networks[MAINNET].rest_origin == "https://rest.example.invalid:3001"
    assert config.networks[TESTNET].mongo_host == "db.example.invalid"
    assert config.reference.max_readers == 1
    assert str(config.backup.directory) == "/srv/backup/symbol-network-report"


@pytest.mark.parametrize(
    "text",
    ["", "config_version = 2", 'config_version = "1"', "config_version = true"],
)
def test_config_version_required(text):
    """config_versionは整数1だけを受け付けること。"""
    with pytest.raises(ConfigError):
        parse_config(tomllib.loads(text))


@pytest.mark.parametrize(
    ("text", "location", "reason"),
    [
        ("unknown = 1", "unknown", "unknown_key"),
        ("[collection]\nchunk_sizes = 1", "collection.chunk_sizes", "unknown_key"),
        ('[collection]\nchunk_size = "500"', "collection.chunk_size", "integer_required"),
        ("[collection]\nchunk_size = 500.0", "collection.chunk_size", "integer_required"),
        ("[collection]\nchunk_size = inf", "collection.chunk_size", "integer_required"),
        ("[collection]\nchunk_size = 0", "collection.chunk_size", "out_of_range"),
        ("[backup]\nenabled = 1", "backup.enabled", "boolean_required"),
        ("[networks.private]\nchain_enabled = false", "networks.private", "unknown_network"),
        (
            "[networks.mainnet]\nchain_period_minutes = 10",
            "networks.mainnet.chain_period_minutes",
            "out_of_range",
        ),
        (
            "[networks.mainnet]\nchain_phase_minutes = 30",
            "networks.mainnet.chain_phase_minutes",
            "phase_not_below_period",
        ),
        ("[collection]\nmin_chunk_size = 600", "collection.min_chunk_size", "exceeds_chunk_size"),
        ("[collection]\nfinish_target_seconds = 300", "collection", "deadline_order_invalid"),
        (
            "[load]\nwrite_min_free_percent = 11",
            "load.write_min_free_percent",
            "exceeds_history_min_free_percent",
        ),
        (
            "[history]\ntransaction_guarantee_days = 119",
            "history.transaction_guarantee_days",
            "out_of_range",
        ),
        ("[backup]\nretry_interval_minutes = 1", "backup.retry_interval_minutes", "out_of_range"),
        ('[backup]\ndaily_time_jst = "3:10"', "backup.daily_time_jst", "invalid_format"),
        ('[backup]\ndirectory = "relative/dir"', "backup.directory", "absolute_path_required"),
        ("[reference]\nmax_page_size = 501", "reference.max_page_size", "out_of_range"),
        ("[reference]\nmax_readers = 3", "reference.max_readers", "out_of_range"),
        (
            "[reference]\ndefault_page_size = 100\nmax_page_size = 50",
            "reference.default_page_size",
            "exceeds_max_page_size",
        ),
        ('[export]\nprofiles = [{id = "a"}]', "export.profiles", "profiles_not_supported_yet"),
        ('[logging]\nlevel = "INFO"', "logging.level", "unsupported_value"),
    ],
)
def test_invalid_values_rejected_with_location(text, location, reason):
    """未知キー・型不一致・非有限値・範囲外・関連制約違反をキー位置付きで拒否すること。"""
    error = error_of(text)
    assert (error.location, error.reason) == (location, reason)


def test_duplicate_keys_rejected(write_file):
    """重複キーはTOML構文エラーとして拒否し、入力断片をメッセージに含めないこと。"""
    path = write_file(
        "dup.toml", "config_version = 1\n[collection]\nchunk_size = 1\nchunk_size = 2\n"
    )
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.reason == "toml_syntax_error"
    assert "chunk_size" not in str(caught.value)


def test_environment_variables_not_expanded(monkeypatch):
    """環境変数を展開せず、`$VAR` 形式の値はそのまま検証対象になること。"""
    monkeypatch.setenv("REST", "https://rest.example.invalid")
    error = error_of('[networks.mainnet]\nrest_origin = "$REST"')
    assert error.reason == "invalid_origin"


@pytest.mark.parametrize(
    ("origin", "reason"),
    [
        ("ftp://rest.example.invalid", "invalid_origin"),
        ("https://user:pw@rest.example.invalid", "credentials_not_allowed"),
        ("https://rest.example.invalid/api", "origin_only"),
        ("https://rest.example.invalid/?a=1", "origin_only"),
        ("https://rest.example.invalid/#x", "origin_only"),
        ("https://rest.example.invalid:99999", "invalid_origin"),
        ("https://", "invalid_origin"),
    ],
)
def test_rest_origin_restrictions(origin, reason):
    """REST originは資格情報・query・fragment・任意path・不正ポートを拒否すること。"""
    error = error_of(f'[networks.mainnet]\nrest_origin = "{origin}"')
    assert error.reason == reason


def test_chain_enabled_requires_explicit_connection():
    """接続先・認証方式が未指定のままchainを有効化できないこと。"""
    error = error_of("[networks.mainnet]\nchain_enabled = true")
    assert error.reason == "required_when_chain_enabled"


def test_unauthenticated_mongo_requires_loopback():
    """認証なしMongoDBは同一ホスト（loopback）に限ること。"""
    error = error_of('[networks.mainnet]\nmongo_host = "10.0.0.5"\nmongo_auth_mode = "none"')
    assert error.reason == "unauthenticated_requires_loopback"
    parse('[networks.mainnet]\nmongo_host = "localhost"\nmongo_auth_mode = "none"')
    parse('[networks.mainnet]\nmongo_host = "::1"\nmongo_auth_mode = "none"')


def test_config_digest_is_stable_and_semantic():
    """既定値の明示有無で変わらず、意味のある変更でだけdigestが変わること。"""
    assert parse("").digest() == parse("[collection]\nchunk_size = 500").digest()
    assert parse("").digest() != parse("[collection]\nchunk_size = 499").digest()
    assert len(parse("").digest()) == 32


def test_reference_settings_fall_back_to_safe_defaults(write_file):
    """参照設定は収集設定の不備に依存せず、参照設定が不正なら既定上限へ戻ること。"""
    broken_collection = write_file(
        "a.toml",
        "config_version = 1\n[collection]\nchunk_size = -1\n[reference]\nmax_readers = 1\n",
    )
    settings, defaulted = load_reference_settings(broken_collection)
    assert settings.max_readers == 1 and not defaulted
    bad_reference = write_file("b.toml", "config_version = 1\n[reference]\nmax_metrics = 99\n")
    assert load_reference_settings(bad_reference) == (ReferenceSettings(), True)
    assert load_reference_settings(Path("/nonexistent/config.toml")) == (ReferenceSettings(), True)


def test_secrets_are_loaded_and_masked(write_file):
    """所有者限定の秘密ファイルを読み込み、reprに秘密値を出さないこと。"""
    secrets = load_secrets(write_file("secrets.toml", SECRETS))
    credentials = secrets.mongo[TESTNET]
    assert credentials.password.reveal() == "s3cr3t-value"
    assert "s3cr3t" not in repr(secrets) and "reader-user" not in repr(credentials)
    assert "s3cr3t" not in str(credentials.password)


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644])
def test_secrets_with_open_permissions_rejected(write_file, mode):
    """グループ・その他に権限がある秘密ファイルを拒否すること。"""
    path = write_file("secrets.toml", SECRETS, mode=mode)
    with pytest.raises(ConfigError) as caught:
        load_secrets(path)
    assert caught.value.reason == "permissions_too_open"


def test_secrets_symlink_rejected(write_file, tmp_path):
    """シンボリックリンク経由の秘密ファイルを辿らないこと。"""
    target = write_file("real.toml", SECRETS)
    link = tmp_path / "link.toml"
    os.symlink(target, link)
    with pytest.raises(ConfigError):
        load_secrets(link)


@pytest.mark.parametrize(
    "text",
    [
        '[networks.testnet]\nusername = "u"\npassword = "p"',
        '[networks.testnet]\nusername = "u"\npassword = "p"\nauth_source = "admin"\nuri = "x"',
        '[networks.testnet]\nusername = ""\npassword = "p"\nauth_source = "admin"',
        'mongo_uri = "mongodb://u:p@h"',
    ],
)
def test_invalid_secrets_rejected_without_echoing_values(write_file, text):
    """必須欠落・未知キー・空値を拒否し、エラーに秘密値を含めないこと。"""
    with pytest.raises(ConfigError) as caught:
        load_secrets(write_file("secrets.toml", text))
    assert "u:p" not in str(caught.value) and '"p"' not in str(caught.value)


def test_credentials_resolution_is_per_network(write_file):
    """認証ありnetworkの資格情報欠落は当該networkだけを拒否し、認証なしはNoneになること。"""
    config = load_config(FIXTURE)
    assert mongo_credentials_for(config, None, MAINNET) is None
    with pytest.raises(ConfigError) as caught:
        mongo_credentials_for(config, None, TESTNET)
    assert caught.value.location == "secrets.networks.testnet"
    secrets = load_secrets(write_file("secrets.toml", SECRETS))
    assert mongo_credentials_for(config, secrets, TESTNET) is secrets.mongo[TESTNET]


def test_config_does_not_accept_secret_keys():
    """運用設定に資格情報のキーを置けないこと。"""
    assert error_of('[networks.mainnet]\npassword = "x"').reason == "unknown_key"
