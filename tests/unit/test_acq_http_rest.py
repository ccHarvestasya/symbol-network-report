"""HTTP共通取得とSymbol REST固定読み取り（P02-02、取得設計6.1/6.2/6.3）。"""

import httpx
import pytest

from support.fake_chain import CURRENCY, FakeChain, FakeClock, Routes, json_response, raw_response
from symbol_network_report.acquisition.errors import SourceError
from symbol_network_report.acquisition.http import HttpJsonSource, retry_after_seconds
from symbol_network_report.acquisition.rest import (
    RestReader,
    normalize_network_properties,
    open_rest,
)
from symbol_network_report.acquisition.runtime import AcquisitionLimits, Budget
from symbol_network_report.core.identifiers import NetworkIdentifier
from symbol_network_report.core.quality import Source


def make(routes: Routes, limits=None, seconds=300, clock=None):
    clock = clock or FakeClock()
    budget = Budget(clock, seconds)
    source = HttpJsonSource(
        routes.client(), "http://127.0.0.1:3000", Source.REST, limits or AcquisitionLimits(), budget
    )
    return RestReader(source, NetworkIdentifier.TESTNET), clock


def error_of(call) -> SourceError:
    with pytest.raises(SourceError) as error:
        call()
    return error.value


@pytest.fixture
def chain():
    return FakeChain()


def test_fixed_operations_normalize(chain):
    routes = Routes(chain.rest_routes())
    rest, _ = make(routes)
    info = rest.chain_info().value
    assert (info.height, info.finalized_height, info.finalization_epoch) == (30, 20, 7)
    node = rest.node_info().value
    assert node.catapult_version_text == "1.0.3.11" and node.generation_hash_seed == chain.seed
    block = rest.block(5).value
    assert block.block_hash == chain.hash(5) and block.timestamp_ms == 150_000
    mosaic = rest.mosaic(CURRENCY).value
    assert mosaic.divisibility == 6 and mosaic.duration == 0 and mosaic.id_matches
    health = rest.node_health().value
    assert (health.api_node, health.db) == (True, True)
    assert rest.node_server().value.rest_version == "2.5.2"
    paths = [r.url.path for r in routes.requests]
    assert f"/mosaics/{CURRENCY:016X}" in paths
    assert all(r.method == "GET" for r in routes.requests)


def test_block_height_and_network_are_checked(chain):
    routes = Routes(chain.rest_routes())
    routes.routes["/blocks/5"] = chain.rest_block(6)
    rest, _ = make(routes)
    assert error_of(lambda: rest.block(5)).code == "invalid_response"
    other = FakeChain(NetworkIdentifier.MAINNET)
    routes = Routes(other.rest_routes())
    rest, _ = make(routes)
    assert error_of(lambda: rest.block(5)).code == "network_mismatch"
    assert error_of(rest.node_info).code == "network_mismatch"


def test_required_field_errors_carry_field(chain):
    routes = Routes(chain.rest_routes())
    del routes.routes["/chain/info"]["latestFinalizedBlock"]["hash"]
    rest, _ = make(routes)
    error = error_of(rest.chain_info)
    assert (error.code, error.field) == ("field_missing", "latestFinalizedBlock.hash")


def test_optional_fields_become_none_with_reason(chain):
    routes = Routes(chain.rest_routes())
    routes.routes["/node/health"] = {"status": {"apiNode": "up", "db": "degraded"}}
    rest, _ = make(routes)
    health = rest.node_health().value
    assert health.api_node is True and health.db is None
    assert [(i.field, i.code) for i in health.field_issues] == [("status.db", "invalid_range")]


def test_partial_network_properties(chain):
    raw = chain.rest_routes()["/network/properties"]
    raw["chain"]["maxTransactionsPerBlock"] = "6,000"
    del raw["chain"]["enableVerifiableReceipts"]
    raw["network"]["epochAdjustment"] = "1615853185"
    props = normalize_network_properties(raw)
    assert props.currency_mosaic_id == CURRENCY
    assert props.max_transactions_per_block is None
    assert props.enable_verifiable_receipts is None
    assert props.epoch_adjustment_seconds is None
    assert props.block_generation_target_seconds == 30
    assert {(i.field, i.code) for i in props.field_issues} == {
        ("chain.maxTransactionsPerBlock", "invalid_range"),
        ("chain.enableVerifiableReceipts", "field_missing"),
        ("network.epochAdjustment", "invalid_range"),
    }


def test_retry_with_backoff_and_retry_after(chain):
    routes = Routes(chain.rest_routes())
    responses = iter(
        [
            raw_response(b"{}", 503),
            raw_response(b"{}", 429, {"retry-after": "4"}),
        ]
    )

    def flaky(request):
        try:
            return next(responses)
        except StopIteration:
            return json_response(chain.rest_routes()["/node/health"])

    routes.overrides["/node/health"] = flaky
    rest, clock = make(routes)
    fetched = rest.node_health()
    assert fetched.attempts == 3
    assert clock.sleeps == [1, 4]  # 初回待機1秒、Retry-Afterは待機の下限


def test_retry_stops_at_max_attempts_and_budget(chain):
    routes = Routes(chain.rest_routes())
    routes.overrides["/chain/info"] = lambda r: raw_response(b"{}", 502)
    rest, clock = make(routes)
    error = error_of(rest.chain_info)
    assert error.code == "http_error" and len(routes.requests) == 3
    routes = Routes(chain.rest_routes())
    routes.overrides["/chain/info"] = lambda r: raw_response(b"{}", 503, {"retry-after": "100"})
    rest, clock = make(routes, seconds=10)
    assert error_of(rest.chain_info).code == "http_error"
    assert len(routes.requests) == 1  # 予算内に待機できないRetry-Afterは次回へ繰越す


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "authentication_failed"),
        (404, "source_missing"),
        (400, "http_error"),
        (405, "unsupported_operation"),
    ],
)
def test_non_retryable_statuses(chain, status, code):
    routes = Routes(chain.rest_routes())
    routes.overrides["/node/info"] = lambda r: raw_response(b"{}", status)
    rest, _ = make(routes)
    assert error_of(rest.node_info).code == code
    assert len(routes.requests) == 1


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b'{"a":1,"a":2}', {}),
        (b'{"a":NaN}', {}),
        (b"\xff", {}),
        (b"{}", {"content-type": "text/html"}),
        (b"{}", {"content-encoding": "gzip"}),
    ],
)
def test_invalid_responses_are_rejected(chain, body, headers):
    routes = Routes(chain.rest_routes())
    routes.overrides["/node/info"] = lambda r: raw_response(body, 200, headers)
    rest, _ = make(routes)
    assert error_of(rest.node_info).code == "invalid_response"


def test_byte_limit_and_redirects(chain):
    routes = Routes(chain.rest_routes())
    limits = AcquisitionLimits(http_response_byte_limit=50)
    rest, _ = make(routes, limits=limits)
    assert error_of(rest.chain_info).code == "byte_limit_exceeded"
    routes.overrides["/node/info"] = lambda r: httpx.Response(
        302, headers={"location": "http://example.invalid/"}
    )
    rest, _ = make(routes)
    assert error_of(rest.node_info).code == "http_error"
    assert len([r for r in routes.requests if r.url.host == "example.invalid"]) == 0


def test_transport_failures_are_retryable(chain):
    routes = Routes(chain.rest_routes())

    def fail(request):
        raise httpx.ConnectError("refused")

    routes.overrides["/node/info"] = fail
    rest, _ = make(routes)
    error = error_of(rest.node_info)
    assert error.code == "connection_failed" and error.retryable
    assert len(routes.requests) == 3


def test_retry_after_parsing():
    assert retry_after_seconds("5", 0) == 5
    assert retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT", 1445412470000) == 10
    assert retry_after_seconds("soon", 0) is None
    assert retry_after_seconds(None, 0) is None


def test_open_rest_uses_safe_client():
    with open_rest(
        NetworkIdentifier.TESTNET, "http://127.0.0.1:3000", AcquisitionLimits(), Budget.unlimited()
    ) as rest:
        client = rest._source._client
        assert client.follow_redirects is False
        assert client.headers["accept-encoding"] == "identity"
        assert client._trust_env is False
