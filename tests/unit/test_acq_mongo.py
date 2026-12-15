"""MongoDB固定読み取り（P02-01、取得設計4.1/4.5/4.6/5.2）。"""

import pytest
from bson import Int64
from pymongo.errors import (
    ExecutionTimeout,
    OperationFailure,
    ServerSelectionTimeoutError,
)

from support.fake_chain import FakeChain, FakeClock
from symbol_network_report.acquisition import mongo as mongo_module
from symbol_network_report.acquisition.errors import SourceError
from symbol_network_report.acquisition.mongo import MongoReader, client_options
from symbol_network_report.acquisition.runtime import AcquisitionLimits, Budget
from symbol_network_report.core.config import MongoCredentials, NetworkSettings, SecretStr


@pytest.fixture
def chain() -> FakeChain:
    return FakeChain()


def reader(db, limits=None, budget=None):
    return MongoReader(
        db, FakeChain().network, limits or AcquisitionLimits(), budget or Budget.unlimited()
    )


def error_of(call) -> SourceError:
    with pytest.raises(SourceError) as error:
        call()
    return error.value


def test_fixed_find_uses_hint_projection_limit_and_max_time(chain):
    db = chain.database()
    rows = reader(db).blocks(2, 5)
    assert [int(r["block"]["height"]) for r in rows] == [2, 3, 4, 5]
    name, filters, kwargs = db.calls[-1]
    assert name == "blocks"
    assert filters == {"block.height": {"$gte": Int64(2), "$lte": Int64(5)}}
    assert type(filters["block.height"]["$gte"]) is Int64
    assert kwargs["hint"] == "block.height_-1"
    assert kwargs["limit"] == 5 and kwargs["batch_size"] == 5
    assert kwargs["max_time_ms"] == 10_000
    assert kwargs["sort"] == [("block.height", 1)]
    assert kwargs["projection"]["_id"] == 0
    assert set(kwargs["projection"]) - {"_id"} == set(mongo_module.BLOCK_FIELDS)


def test_finalized_round_uses_int32_bit_pattern(chain):
    db = chain.database()
    reader(db).finalized_round(2**32 - 1, 7)
    _, filters, kwargs = db.calls[-1]
    assert filters == {"block.finalizationEpoch": -1, "block.finalizationPoint": 7}
    assert kwargs["limit"] == 2
    assert kwargs["hint"] == "block.finalizationEpoch_-1_block.finalizationPoint_-1"


def test_time_boundaries(chain):
    db = chain.database()
    after = reader(db).block_at_or_after(95_000)
    before = reader(db).block_before(95_000)
    assert int(after[0]["block"]["height"]) == 4
    assert int(before[0]["block"]["height"]) == 3
    assert db.calls[-1][2]["sort"] == [("block.timestamp", -1)]
    assert db.calls[-1][1] == {"block.timestamp": {"$lt": Int64(95_000)}}


def test_index_is_selected_by_key_not_name(chain):
    db = chain.database()
    db.indexes["blocks"] = []
    assert error_of(lambda: reader(db).blocks(1, 2)).code == "index_unavailable"
    db = chain.database()
    keys = mongo_module.BLOCK_HEIGHT_INDEX
    db.index_options[("blocks", keys)] = {"partialFilterExpression": {"x": 1}}
    assert error_of(lambda: reader(db).blocks(1, 2)).code == "index_incompatible"
    db = chain.database()
    db.index_options[("blocks", keys)] = {"hidden": True}
    assert error_of(lambda: reader(db).blocks(1, 2)).code == "index_incompatible"
    assert not [c for c in db.calls if c[0] == "blocks"]  # hintを外して再試行しない


def test_transaction_row_and_byte_limits(chain):
    db = chain.database()
    error = error_of(
        lambda: reader(db, AcquisitionLimits(transaction_row_limit=2)).transactions(1, 12)
    )
    assert error.code == "row_limit_exceeded" and not error.retryable
    assert db.calls[-1][2]["limit"] == 3  # 上限+1で超過を検出する
    error = error_of(
        lambda: reader(db, AcquisitionLimits(transaction_byte_limit=500)).transactions(1, 12)
    )
    assert error.code == "byte_limit_exceeded"


def test_statement_budget_is_shared(chain):
    db = chain.database()
    rows = reader(db).statements(1, 12)
    assert len(rows.transaction) == 11
    assert len(rows.address_resolution) == 4 and len(rows.mosaic_resolution) == 4
    hints = [c[2]["hint"] for c in db.calls]
    assert (
        hints[-3]
        == "statement.height_1_statement.source.primaryId_1_statement.source.secondaryId_1"
    )
    limits = AcquisitionLimits(statement_document_limit=12)
    assert error_of(lambda: reader(db, limits).statements(1, 12)).code == "row_limit_exceeded"
    limits = AcquisitionLimits(statement_element_limit=20)
    assert error_of(lambda: reader(db, limits).statements(1, 12)).code == "element_limit_exceeded"


def test_range_limits(chain):
    db = chain.database()
    limits = AcquisitionLimits(chunk_size=10, min_chunk_size=5)
    assert error_of(lambda: reader(db, limits).blocks(1, 11)).code == "invalid_range"
    assert error_of(lambda: reader(db).blocks(5, 4)).code == "invalid_range"
    assert error_of(lambda: reader(db).blocks(0, 4)).code == "invalid_range"


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (ServerSelectionTimeoutError("x"), "connection_failed", True),
        (ExecutionTimeout("x", 50), "timeout", True),
        (OperationFailure("auth", 18), "authentication_failed", False),
        (OperationFailure("hint", 2), "index_unavailable", False),
        (OperationFailure("other", 9999), "invalid_response", False),
    ],
)
def test_errors_are_mapped_without_values(chain, error, code, retryable):
    db = chain.database()
    db.find_error["blocks"] = error
    failure = error_of(lambda: reader(db).blocks(1, 2))
    assert (failure.code, failure.retryable) == (code, retryable)
    assert str(failure) == code


def test_partial_cursor_is_not_returned(chain):
    db = chain.database()
    db.find_error["transactions"] = ExecutionTimeout("late", 50)
    db.error_after = 3
    assert error_of(lambda: reader(db).transactions(1, 12)).code == "timeout"


def test_budget_caps_max_time_and_stops_new_reads(chain):
    clock = FakeClock()
    budget = Budget(clock, 2)
    db = chain.database()
    reader(db, budget=budget).blocks(1, 2)
    assert db.calls[-1][2]["max_time_ms"] == 2000
    clock.now = 5
    assert error_of(lambda: reader(db, budget=budget).blocks(1, 2)).code == "budget_exhausted"


def test_reader_has_no_write_operations():
    public = {name for name in dir(MongoReader) if not name.startswith("_")}
    assert public == {
        "block_identities",
        "blocks",
        "block_at_or_after",
        "block_before",
        "finalized_round",
        "index_name",
        "statements",
        "transactions",
    }


def test_client_options_are_fixed_and_secret_free():
    settings = NetworkSettings(
        chain_enabled=True,
        rest_origin="http://127.0.0.1:3000",
        mongo_host="127.0.0.1",
        mongo_port=27017,
        mongo_auth_mode="none",
    )
    options = client_options(settings, None, AcquisitionLimits())
    assert options["directConnection"] is True and options["retryReads"] is False
    assert options["retryWrites"] is False and options["maxPoolSize"] == 1
    assert "username" not in options
    secured = NetworkSettings(
        chain_enabled=True,
        rest_origin="http://127.0.0.1:3000",
        mongo_host="10.0.0.5",
        mongo_port=27017,
        mongo_auth_mode="password",
    )
    credentials = MongoCredentials(SecretStr("reader"), SecretStr("pw"), "admin")
    options = client_options(secured, credentials, AcquisitionLimits())
    assert options["username"] == "reader" and options["authSource"] == "admin"
    with pytest.raises(ValueError):
        client_options(secured, None, AcquisitionLimits())
