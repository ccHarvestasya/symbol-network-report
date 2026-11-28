"""Fixed MongoDB command boundary tested with an isolated fake database."""

from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest
from bson import Int64
from pymongo.errors import (
    AutoReconnect,
    CursorNotFound,
    ExecutionTimeout,
    OperationFailure,
    ServerSelectionTimeoutError,
)

from symbol_network_report.config import ConfigError, MongoConfig, NetworkConfig, RestConfig
from symbol_network_report.models import TESTNET
from symbol_network_report.mongo_reads import (
    MongoReadError,
    _check_plan,
    _client_options,
    _MongoReader,
    open_mongo,
)
from symbol_network_report.profiles import ProfileError

HASH = b"h" * 32


def plan(field: str = "block.height", *, direction: str = "backward") -> dict:
    return {
        "queryPlanner": {
            "winningPlan": {
                "stage": "FETCH",
                "inputStage": {
                    "stage": "IXSCAN",
                    "indexName": f"{field}_-1",
                    "keyPattern": {field: -1},
                    "isMultiKey": False,
                    "isPartial": False,
                    "isSparse": False,
                    "direction": direction,
                },
            }
        }
    }


def identity(height: int = 2) -> dict:
    return {
        "block": {"height": Int64(height), "network": TESTNET},
        "meta": {"hash": HASH},
    }


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("symbol_network_report.mongo_reads.timeout", lambda _: nullcontext())
    db = Mock()
    collection = Mock()
    db.command.return_value = plan()
    # A simple fake exposes only the fixed collection accessor and command.
    wrapper = type(
        "Database",
        (),
        {"command": db.command, "__getitem__": lambda self, name: db.collection(name)},
    )()
    db.collection.return_value = collection
    collection.find.return_value = nullcontext(iter([identity()]))
    return wrapper, db, collection


def test_identity_uses_fixed_find(database) -> None:
    wrapper, db, collection = database
    record = _MongoReader(wrapper, TESTNET).block_identity(2)
    assert record.block_hash == HASH
    assert record.height == 2
    db.collection.assert_called_once_with("blocks")
    explain = db.command.call_args.args[0]
    assert explain["verbosity"] == "queryPlanner"
    assert explain["explain"]["find"] == "blocks"
    assert explain["explain"]["filter"] == {"block.height": Int64(2)}
    assert explain["explain"]["projection"] == {
        "_id": 0,
        "block.height": 1,
        "block.network": 1,
        "meta.hash": 1,
    }
    collection.find.assert_called_once_with(
        {"block.height": Int64(2)},
        projection=explain["explain"]["projection"],
        limit=2,
        batch_size=2,
        max_time_ms=30000,
        hint="block.height_-1",
    )
    assert explain["explain"]["hint"] == "block.height_-1"


@pytest.mark.parametrize("height", [True, 0, -1, 1 << 63, {"$ne": 0}])
def test_invalid_height_before_command(database, height: object) -> None:
    wrapper, db, _ = database
    with pytest.raises(MongoReadError):
        _MongoReader(wrapper, TESTNET).block_identity(height)
    db.command.assert_not_called()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stage", "COLLSCAN"),
        ("indexName", "unexpected"),
        ("isMultiKey", True),
        ("isPartial", True),
        ("isSparse", True),
        ("direction", "forward"),
    ],
)
def test_unsafe_plan(key: str, value: object) -> None:
    result = plan()
    result["queryPlanner"]["winningPlan"]["inputStage"][key] = value
    with pytest.raises(MongoReadError):
        _check_plan(result, (("block.height", -1),), direction="backward")


def test_no_read_after_rejected_plan(database) -> None:
    wrapper, db, collection = database
    db.command.return_value = {"queryPlanner": {"winningPlan": {"stage": "SORT"}}}
    with pytest.raises(MongoReadError):
        _MongoReader(wrapper, TESTNET).block_identity(2)
    collection.find.assert_not_called()


@pytest.mark.parametrize("rows", [[], [identity(), identity()], [identity(3)]])
def test_missing_duplicate_wrong_identity(database, rows: list) -> None:
    wrapper, _, collection = database
    collection.find.return_value = nullcontext(iter(rows))
    with pytest.raises(MongoReadError):
        _MongoReader(wrapper, TESTNET).block_identity(2)


def test_transport_failure_redacted(database) -> None:
    wrapper, db, _ = database
    db.command.side_effect = OperationFailure("secret-value")
    with pytest.raises(MongoReadError) as exc:
        _MongoReader(wrapper, TESTNET).block_identity(2)
    assert "secret-value" not in str(exc.value)


def test_tx_range_limit_and_no_partial_result(database, monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper, db, collection = database
    monkeypatch.setattr("symbol_network_report.mongo_reads.MAX_TX_ROWS", 1)
    db.command.return_value = plan("meta.height")
    collection.find.return_value = nullcontext(iter([identity(), identity()]))
    with pytest.raises(MongoReadError, match="row limit"):
        _MongoReader(wrapper, TESTNET).transactions(1, 2)
    assert db.command.call_args.args[0]["explain"]["limit"] == 2
    db.collection.assert_called_once_with("transactions")


def test_byte_limit(database, monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper, _, _ = database
    monkeypatch.setattr("symbol_network_report.mongo_reads._MAX_BSON_BYTES", 1)
    with pytest.raises(MongoReadError, match="read limit"):
        _MongoReader(wrapper, TESTNET).block_identity(2)


def test_range_limit_before_command(database) -> None:
    wrapper, db, _ = database
    with pytest.raises(MongoReadError, match="range"):
        _MongoReader(wrapper, TESTNET).blocks(1, 2001)
    db.command.assert_not_called()


def test_connection_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    config = MongoConfig("::1", 27017, "none", False)
    options = _client_options(config)
    assert options["host"] == "[::1]"
    assert options["directConnection"] is True
    assert options["connect"] is False
    assert options["retryReads"] is False
    assert "username" not in options
    with pytest.raises(ConfigError):
        _client_options(MongoConfig("example.invalid", 27017, "none", False))
    auth = MongoConfig(
        "example.invalid", 27017, "read_only", True, "SNR_USER", "SNR_PASS", "catapult"
    )
    monkeypatch.delenv("SNR_USER", raising=False)
    monkeypatch.delenv("SNR_PASS", raising=False)
    with pytest.raises(MongoReadError, match="credentials"):
        _client_options(auth)
    monkeypatch.setenv("SNR_USER", "fixture-user")
    monkeypatch.setenv("SNR_PASS", "fixture-password")
    assert _client_options(auth)["authSource"] == "catapult"


def factory_config(*, enabled: bool = True) -> NetworkConfig:
    return NetworkConfig(
        "testnet",
        enabled,
        MongoConfig("127.0.0.1", 27017, "none", False),
        RestConfig("127.0.0.1", 3000, False),
    )


PROFILE = "mongodb-catapult-1.0.3.11-mongo7"
VERSIONS = ("catapult:1.0.3.11", "mongodb:7.0.45")


@pytest.mark.parametrize(
    ("enabled", "profile", "versions", "error"),
    [
        (False, PROFILE, VERSIONS, MongoReadError),
        (True, PROFILE, ("catapult:1.0.3.11", "mongodb:7.0.46"), ProfileError),
        (True, PROFILE, (), ProfileError),
        (True, "mongodb-other", VERSIONS, ProfileError),
        (True, "symbol-rest-2.5.2", ("rest:2.5.2",), ProfileError),
    ],
)
def test_refused_factory_never_constructs_client(
    enabled: bool,
    profile: str,
    versions: tuple[str, ...],
    error: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Mock(side_effect=AssertionError("unexpected client"))
    monkeypatch.setattr("symbol_network_report.mongo_reads.MongoClient", factory)
    config = factory_config(enabled=enabled)
    with pytest.raises(error), open_mongo(config, profile_id=profile, versions=versions):
        pytest.fail("unexpected reader")
    factory.assert_not_called()


def test_enabled_factory_uses_fixed_options_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock()
    monkeypatch.setattr("symbol_network_report.mongo_reads.MongoClient", factory)
    config = factory_config()
    with open_mongo(config, profile_id=PROFILE, versions=VERSIONS):
        factory.assert_called_once_with(**_client_options(config.mongo))
        factory.return_value.close.assert_not_called()
    factory.return_value.__getitem__.assert_called_once_with("catapult")
    factory.return_value.close.assert_called_once_with()


def test_server_version(database) -> None:
    wrapper, db, _ = database
    db.command.return_value = {"version": "7.0.45", "other": "ignored"}
    assert _MongoReader(wrapper, TESTNET).server_version() == "7.0.45"
    assert set(db.command.call_args.args[0]) == {"buildInfo", "maxTimeMS"}
    for bad in ({}, {"version": 7}, {"version": "7.0"}):
        db.command.return_value = bad
        with pytest.raises(MongoReadError, match="version"):
            _MongoReader(wrapper, TESTNET).server_version()


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (AutoReconnect("x"), "unavailable"),
        (ServerSelectionTimeoutError("x"), "unavailable"),
        (ExecutionTimeout("x", 50), "unavailable"),
        (CursorNotFound("x", 43), "unavailable"),
        (OperationFailure("x", 13), "invalid"),
        (OperationFailure("x", 18), "invalid"),
        (OperationFailure("x"), "invalid"),
    ],
)
def test_failure_classification(database, error: Exception, kind: str) -> None:
    wrapper, db, _ = database
    db.command.side_effect = error
    with pytest.raises(MongoReadError) as exc:
        _MongoReader(wrapper, TESTNET).block_identity(2)
    assert exc.value.kind == kind


def test_missing_and_ambiguous_are_distinct(database) -> None:
    wrapper, _, collection = database
    for rows, kind in (([], "missing"), ([identity(), identity()], "invalid")):
        collection.find.return_value = nullcontext(iter(rows))
        with pytest.raises(MongoReadError) as exc:
            _MongoReader(wrapper, TESTNET).block_identity(2)
        assert exc.value.kind == kind
