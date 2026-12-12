"""Nodewatch固定読み取りとノード観測の正規化（P02-03/P02-08、取得設計6.5〜6.8）。"""

import pytest

from support.fake_chain import FakeClock, Routes, raw_response
from symbol_network_report.acquisition.http import HttpJsonSource
from symbol_network_report.acquisition.nodewatch import (
    NODEWATCH_ORIGINS,
    NodewatchReader,
    normalize_scope,
)
from symbol_network_report.acquisition.runtime import AcquisitionLimits, Budget
from symbol_network_report.core.identifiers import NetworkIdentifier, new_uuid
from symbol_network_report.core.quality import (
    Acquisition,
    Completeness,
    Finality,
    Freshness,
    IdentityStatus,
    Source,
)

KEY = "AB" * 32


def node(**overrides):
    value = {
        "mainPublicKey": KEY,
        "nodePublicKey": "CD" * 32,
        "endpoint": "https://node.example:3001",
        "name": "n",
        "version": "1.0.3.11",
        "height": 100,
        "finalizedHeight": 90,
        "balance": 12.5,
        "roles": 3,
        "restVersion": "2.5.2",
        "isHealthy": True,
        "isSslEnabled": True,
    }
    value.update(overrides)
    return value


def make(routes: Routes, network=NetworkIdentifier.TESTNET, limits=None):
    limits = limits or AcquisitionLimits(max_attempts=1)
    source = HttpJsonSource(
        routes.client(),
        NODEWATCH_ORIGINS[network],
        Source.NODEWATCH,
        limits,
        Budget(FakeClock(), 300),
    )
    return NodewatchReader(source, network, limits)


def test_both_scopes_are_read_from_fixed_origin():
    routes = Routes({"/api/symbol/nodes/api": [node()], "/api/symbol/nodes/peer": [node(roles=1)]})
    group = make(routes).observe(new_uuid())
    urls = [str(r.url) for r in routes.requests]
    assert urls == [
        "https://nodewatch.symbol.tools/testnet/api/symbol/nodes/api?only_ssl=false&limit=0",
        "https://nodewatch.symbol.tools/testnet/api/symbol/nodes/peer?only_ssl=false&limit=0",
    ]
    assert group.generation_id is None
    assert group.identity_status is IdentityStatus.UNVERIFIED
    assert group.source_freshness is Freshness.UNKNOWN and group.source_observed_at_ms is None
    assert group.finality is Finality.NOT_APPLICABLE
    assert group.combined_completeness is Completeness.UNVERIFIED  # 網羅性不明のため完全にしない
    assert len(group.combined) == 2
    codes = {i.code for i in group.issues}
    assert {"chain_identity_unverified", "source_freshness_unknown", "coverage_unverified"} <= codes


def test_identical_records_are_combined_across_scopes():
    routes = Routes({"/api/symbol/nodes/api": [node()], "/api/symbol/nodes/peer": [node(), node()]})
    group = make(routes).observe(new_uuid())
    peer = group.scopes[1]
    assert peer.received_count == 2 and peer.duplicate_count == 1 and len(peer.records) == 1
    assert len(group.combined) == 1
    assert group.combined[0].scopes == {"api", "peer"}


def test_key_order_is_ignored_but_types_are_not():
    records, *_ = normalize_scope([node(), dict(reversed(list(node().items())))], 100)
    assert len(records) == 1
    records, *_ = normalize_scope([node(height=100), node(height=100.0)], 100)
    assert len(records) == 2


def test_one_scope_failure_keeps_other_scope():
    routes = Routes({"/api/symbol/nodes/api": [node()]})
    routes.overrides["/api/symbol/nodes/peer"] = lambda r: raw_response(b"{}", 503)
    group = make(routes).observe(new_uuid())
    api, peer = group.scopes
    assert api.acquisition is Acquisition.ACQUIRED and len(api.records) == 1
    assert peer.acquisition is Acquisition.FAILED and peer.error_code == "http_error"
    assert peer.records == ()
    assert group.combined_completeness is Completeness.PARTIAL
    assert "scope_missing" in {i.code for i in group.issues}


def test_empty_response_is_zero_rows_not_failure():
    routes = Routes({"/api/symbol/nodes/api": [], "/api/symbol/nodes/peer": []})
    group = make(routes).observe(new_uuid())
    assert all(
        s.acquisition is Acquisition.ACQUIRED and s.received_count == 0 for s in group.scopes
    )


def test_invalid_fields_are_isolated_per_field():
    records, received, invalid, _ = normalize_scope(
        [
            node(mainPublicKey=None, endpoint="", roles=0x13, finalizedHeight=120),
            node(endpoint="https://user:pw@host/", height=0, isHealthy="yes"),
            "not-an-object",
        ],
        100,
    )
    assert (received, invalid) == (3, 1)
    first, second = records
    assert first.main_public_key is None and first.endpoint is None
    assert first.roles == 0x13 and first.unknown_role_bits == 0x10
    assert first.finalized_height is None  # height超過は理由付きnull
    assert first.version == "1.0.3.11" and first.height == 100  # 他の有効値は保持
    issues = {(i.field, i.code) for i in first.field_issues}
    assert ("endpoint", "field_missing") in issues
    assert ("roles", "unknown_role_bits") in issues
    assert ("finalizedHeight", "invalid_node_height") in issues
    assert second.endpoint is None and second.height is None and second.is_healthy is None


def test_non_list_and_row_limit_fail_scope():
    routes = Routes(
        {"/api/symbol/nodes/api": {"nodes": []}, "/api/symbol/nodes/peer": [node()] * 3}
    )
    group = make(routes, limits=AcquisitionLimits(max_attempts=1, nodewatch_row_limit=2)).observe(
        new_uuid()
    )
    assert group.scopes[0].error_code == "invalid_response"
    assert group.scopes[1].error_code == "row_limit_exceeded"
    assert group.combined_completeness is Completeness.GAP


def test_endpoints_are_not_accessed():
    routes = Routes({"/api/symbol/nodes/api": [node()], "/api/symbol/nodes/peer": []})
    make(routes, NetworkIdentifier.MAINNET).observe(new_uuid())
    assert {r.url.host for r in routes.requests} == {"nodewatch.symbol.tools"}
    assert all(r.url.path.startswith("/api/symbol/nodes/") for r in routes.requests)


def test_group_id_must_be_uuid():
    routes = Routes({})
    with pytest.raises(ValueError):
        make(routes).observe("group-1")
