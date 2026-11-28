"""Transport-isolated tests: no socket or real source is used."""

import httpx
import pytest

from symbol_network_report.config import ConfigError, MongoConfig, NetworkConfig, RestConfig
from symbol_network_report.http_reads import (
    HttpReadError,
    _JsonReader,
    _NodeWatchReader,
    _rest_origin,
    _RestReader,
    open_nodewatch,
    open_rest,
)
from symbol_network_report.models import TESTNET
from symbol_network_report.profiles import ProfileError

ORIGIN = "https://example.invalid"


def config(*, enabled: bool = True, host: str = "127.0.0.1", tls: bool = False) -> NetworkConfig:
    return NetworkConfig(
        "testnet",
        enabled,
        MongoConfig("127.0.0.1", 27017, "none", False),
        RestConfig(host, 3000, tls),
    )


def test_fixed_rest_get() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == ORIGIN + "/blocks/1"
        return httpx.Response(
            200, json={"block": {"height": "1", "network": TESTNET}, "meta": {"hash": "ab" * 32}}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = _RestReader(_JsonReader(client, ORIGIN), TESTNET).block_identity(1)
    assert result.height == 1


@pytest.mark.parametrize("height", [True, 0, -1, 1 << 63, "1/../../node/info"])
def test_invalid_height_never_requests(height: object) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        pytest.fail("unexpected HTTP request")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = _RestReader(_JsonReader(client, ORIGIN), TESTNET)
        with pytest.raises(HttpReadError, match="height"):
            reader.block_identity(height)


def test_fixed_nodewatch_paths() -> None:
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "example.invalid"
        assert dict(request.url.params) == {"only_ssl": "false", "limit": "0"}
        paths.append(request.url.path)
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = _NodeWatchReader(_JsonReader(client, ORIGIN + "/testnet"), TESTNET)
        assert reader.api_nodes().quality == "partial"
        assert reader.peer_nodes().scope == "peer"
    assert paths == ["/testnet/api/symbol/nodes/api", "/testnet/api/symbol/nodes/peer"]


def test_redirect_not_followed() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://other.invalid/secret"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        with pytest.raises(HttpReadError) as exc:
            _RestReader(_JsonReader(client, ORIGIN), TESTNET).chain_info()
    assert exc.value.kind == "invalid"
    assert calls == ["example.invalid"]
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"not json", {"content-type": "application/json"}),
        (b'{"x":1,"x":2}', {"content-type": "application/json"}),
        (b'{"x":NaN}', {"content-type": "application/json"}),
        (b"{}", {"content-type": "text/html"}),
        (b"{}", {"content-type": "application/json", "content-encoding": "gzip"}),
    ],
)
def test_invalid_response(body: bytes, headers: dict) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(HttpReadError) as exc:
            _RestReader(_JsonReader(client, ORIGIN), TESTNET).chain_info()
    assert exc.value.kind == "invalid"


@pytest.mark.parametrize("with_length", [False, True])
def test_response_size_cap(with_length: bool) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        headers = {"content-type": "application/json"}
        if with_length:
            headers["content-length"] = "20"
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(b"x" * 20))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = _RestReader(_JsonReader(client, ORIGIN, max_bytes=10), TESTNET)
        with pytest.raises(HttpReadError, match="byte limit"):
            reader.chain_info()


def test_transport_failure_redacted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret-value", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(HttpReadError) as exc:
            _RestReader(_JsonReader(client, ORIGIN), TESTNET).chain_info()
    assert exc.value.kind == "unavailable"
    assert "secret-value" not in str(exc.value)


def test_disabled_and_unapproved_factories(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail():
        pytest.fail("HTTP client must not be constructed")

    monkeypatch.setattr("symbol_network_report.http_reads._client", fail)
    with (
        pytest.raises(HttpReadError, match="disabled"),
        open_rest(config(enabled=False), profile_id="symbol-rest-2.5.2", versions=("rest:2.5.2",)),
    ):
        pytest.fail("unexpected reader")
    with (
        pytest.raises(ProfileError),
        open_rest(config(), profile_id="symbol-rest-2.5.2", versions=("rest:2.5.3",)),
    ):
        pytest.fail("unexpected reader")
    with (
        pytest.raises(ProfileError),
        open_nodewatch(
            config(),
            profile_id="nodewatch-openapi-1.0.0-observed",
            versions=("openapi:3.0.3", "api:1.0.0"),
        ),
    ):
        pytest.fail("unexpected reader")


def test_enabled_rest_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.Client()
    monkeypatch.setattr("symbol_network_report.http_reads._client", lambda: client)
    with open_rest(config(), profile_id="symbol-rest-2.5.2", versions=("rest:2.5.2",)):
        assert not client.is_closed
    assert client.is_closed


def test_rest_origin_validation() -> None:
    assert _rest_origin(config(host="::1")) == "http://[::1]:3000"
    with pytest.raises(ConfigError):
        _rest_origin(config(host="example.invalid"))
    with pytest.raises(ConfigError):
        _rest_origin(config(host="127.0.0.1/?secret"))


@pytest.mark.parametrize(
    ("status", "headers", "kind", "retry_after"),
    [
        (429, {"retry-after": "7"}, "unavailable", 7),
        (503, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, "unavailable", None),
        (503, {"retry-after": "9999999999"}, "unavailable", None),
        (404, {}, "missing", None),
        (400, {}, "invalid", None),
        (401, {}, "invalid", None),
    ],
)
def test_status_classification(
    status: int, headers: dict, kind: str, retry_after: int | None
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, json={})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(HttpReadError) as exc:
            _RestReader(_JsonReader(client, ORIGIN), TESTNET).chain_info()
    assert (exc.value.kind, exc.value.retry_after) == (kind, retry_after)
