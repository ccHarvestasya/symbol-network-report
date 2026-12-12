"""チェーン世代識別・設定取得（P02-04、取得設計3.1/3.2/6.3/6.3.1/7.7、保存設計3.1）。"""

import pytest

from support.fake_chain import CURRENCY, EPOCH_ADJUSTMENT, FakeChain
from symbol_network_report.acquisition.blocks import BlockIdentity
from symbol_network_report.acquisition.errors import SourceError
from symbol_network_report.acquisition.identity import (
    REFRESH_CATAPULT_VERSION,
    REFRESH_EXPLICIT,
    REFRESH_INITIAL,
    REFRESH_PERIODIC,
    SETTINGS_REFRESH_PERIOD_MS,
    SettingsRefreshState,
    build_settings,
    check_identity,
    compare_settings,
    mosaic_refresh_needed,
    nemesis_from_mongo,
    settings_refresh_reasons,
)
from symbol_network_report.acquisition.rest import (
    Fetched,
    NodeInfo,
    RestBlock,
    normalize_mosaic,
    normalize_network_properties,
)
from symbol_network_report.core.identifiers import ChainIdentity, NetworkIdentifier
from symbol_network_report.core.quality import Acquisition, Disposition, IdentityStatus, Source

NET = NetworkIdentifier.TESTNET


@pytest.fixture
def chain():
    return FakeChain()


def evidence(chain):
    node = NodeInfo(NET, chain.seed, 0x0100030B)
    rest = RestBlock(1, NET, chain.hash(1), 0, bytes(32))
    mongo = BlockIdentity(1, NET, chain.hash(1))
    return node, rest, mongo


def fetched(value):
    return Fetched(value, 1000, 1100, 1)


def test_verified_identity_uses_network_and_nemesis(chain):
    check = check_identity(NET, chain.identity, *evidence(chain))
    assert check.status is IdentityStatus.VERIFIED
    assert check.disposition is Disposition.CONTINUE
    assert check.generation_id == chain.identity.generation_id
    assert check.catapult_version == 0x0100030B


def test_missing_evidence_defers_without_mismatch(chain):
    node, rest, _ = evidence(chain)
    error = SourceError("timeout", Source.MONGO, "mongo_block_identity", retryable=True)
    check = check_identity(NET, chain.identity, node, rest, error)
    assert check.status is IdentityStatus.UNVERIFIED
    assert check.disposition is Disposition.DEFER
    assert check.identity is None and check.candidate is None
    assert [i.code for i in check.issues] == ["identity_evidence_missing"]


def test_rest_and_mongo_disagreement_is_mismatch(chain):
    node, rest, _ = evidence(chain)
    check = check_identity(NET, chain.identity, node, rest, BlockIdentity(1, NET, b"\x01" * 32))
    assert check.status is IdentityStatus.MISMATCH
    assert check.disposition is Disposition.STOP_NETWORK


def test_unregistered_yields_candidate_not_generation(chain):
    check = check_identity(NET, None, *evidence(chain))
    assert check.status is IdentityStatus.UNREGISTERED
    assert check.generation_id is None
    assert check.candidate == chain.identity


def test_registered_identity_must_belong_to_network(chain):
    other = ChainIdentity.create(NetworkIdentifier.MAINNET, chain.hash(1), chain.seed)
    with pytest.raises(ValueError):
        check_identity(NET, other, *evidence(chain))


def test_nemesis_rows_must_be_unique(chain):
    row = chain.blocks[1]
    assert nemesis_from_mongo([row], NET).block_hash == chain.hash(1)
    assert nemesis_from_mongo([], NET).code == "block_missing"
    assert nemesis_from_mongo([row, row], NET).code == "duplicate_record"
    assert nemesis_from_mongo([chain.blocks[2]], NET).code == "invalid_response"


def verified(chain):
    return check_identity(NET, chain.identity, *evidence(chain))


def test_settings_candidate_from_properties_and_mosaic(chain):
    routes = chain.rest_routes()
    props = fetched(normalize_network_properties(routes["/network/properties"]))
    mosaic = fetched(normalize_mosaic(routes[f"/mosaics/{CURRENCY:016X}"], CURRENCY))
    check = build_settings(
        verified(chain), props, mosaic=mosaic, attempted_at_ms=1, finished_at_ms=2
    )
    assert check.succeeded and check.acquisition is Acquisition.ACQUIRED
    values = check.candidate.values
    assert values["epoch_adjustment_seconds"] == EPOCH_ADJUSTMENT
    assert values["currency_mosaic_id"] == CURRENCY
    assert values["currency_divisibility"] == 6
    assert values["currency_duration"] == 0  # プロトコル上有効な0（無期限）はNULLと区別
    assert values["enable_verifiable_receipts"] is True
    assert values["max_transactions_per_block"] == 6000
    assert values["protocol_version"] == "1.0.3.11"
    assert check.candidate.effective_from_height is None  # 適用高の根拠なしに過去へ適用しない
    assert not check.candidate.item_codes


def test_partial_settings_keep_known_items(chain):
    raw = chain.rest_routes()["/network/properties"]
    raw["chain"]["maxTransactionsPerBlock"] = "lots"
    props = fetched(normalize_network_properties(raw))
    check = build_settings(verified(chain), props, attempted_at_ms=1, finished_at_ms=2)
    values = check.candidate.values
    assert values["max_transactions_per_block"] is None
    assert values["epoch_adjustment_seconds"] == EPOCH_ADJUSTMENT
    assert values["currency_divisibility"] is None  # 通貨定義未取得は未確認（6桁固定にしない）
    assert check.candidate.item_codes["max_transactions_per_block"] == ("invalid_range",)
    assert check.candidate.item_codes["currency_divisibility"] == ("deferred",)
    assert check.succeeded  # 必須項目（epoch・通貨ID・版）は確認済み
    fields = {i.field for i in check.issues}
    assert "chain.maxTransactionsPerBlock" in fields


def test_settings_identity_mismatch_creates_no_candidate(chain):
    raw = chain.rest_routes()["/network/properties"]
    raw["network"]["generationHashSeed"] = "00" * 32
    check = build_settings(
        verified(chain),
        fetched(normalize_network_properties(raw)),
        attempted_at_ms=1,
        finished_at_ms=2,
    )
    assert check.candidate is None and check.identity_status is IdentityStatus.MISMATCH
    assert "seed_mismatch" in {i.code for i in check.issues}
    raw = chain.rest_routes()["/network/properties"]
    raw["network"]["identifier"] = "mainnet"
    check = build_settings(
        verified(chain),
        fetched(normalize_network_properties(raw)),
        attempted_at_ms=1,
        finished_at_ms=2,
    )
    assert check.candidate is None and "network_mismatch" in {i.code for i in check.issues}


def test_settings_require_verified_generation(chain):
    unregistered = check_identity(NET, None, *evidence(chain))
    props = fetched(normalize_network_properties(chain.rest_routes()["/network/properties"]))
    check = build_settings(unregistered, props, attempted_at_ms=1, finished_at_ms=2)
    assert check.candidate is None and check.generation_id is None
    assert check.acquisition is Acquisition.NOT_ACQUIRED


def test_mosaic_for_other_currency_is_not_applied(chain):
    props = fetched(normalize_network_properties(chain.rest_routes()["/network/properties"]))
    other = fetched(
        normalize_mosaic(
            {
                "mosaic": {
                    "id": "0000000000000001",
                    "divisibility": 0,
                    "startHeight": "1",
                    "duration": "0",
                }
            },
            1,
        )
    )
    check = build_settings(
        verified(chain), props, mosaic=other, attempted_at_ms=1, finished_at_ms=2
    )
    assert check.candidate.values["currency_divisibility"] is None
    assert check.candidate.item_codes["currency_divisibility"] == ("settings_mismatch",)


def test_compare_settings(chain):
    props = fetched(normalize_network_properties(chain.rest_routes()["/network/properties"]))
    stored = build_settings(verified(chain), props, attempted_at_ms=1, finished_at_ms=2).candidate
    raw = chain.rest_routes()["/network/properties"]
    raw["chain"]["maxTransactionsPerBlock"] = "7'000"
    del raw["chain"]["enableVerifiableReceipts"]
    new = build_settings(
        verified(chain),
        fetched(normalize_network_properties(raw)),
        attempted_at_ms=3,
        finished_at_ms=4,
    ).candidate
    result = compare_settings(stored, new)
    assert result.changed == ("max_transactions_per_block",)
    assert result.unconfirmed == ("enable_verifiable_receipts",)
    assert not result.same
    assert compare_settings(stored, stored).same
    assert stored.same_content(stored)


def test_settings_refresh_reasons():
    now = 10 * SETTINGS_REFRESH_PERIOD_MS
    fresh = SettingsRefreshState(True, now - 1000, last_catapult_version=1)
    assert settings_refresh_reasons(fresh, now, catapult_version=1) == ()
    assert settings_refresh_reasons(fresh, now, catapult_version=2) == (REFRESH_CATAPULT_VERSION,)
    stale = SettingsRefreshState(True, now - SETTINGS_REFRESH_PERIOD_MS)
    assert settings_refresh_reasons(stale, now, catapult_version=1) == (REFRESH_PERIODIC,)
    initial = SettingsRefreshState(False, None, explicit_request=True)
    assert settings_refresh_reasons(initial, now, catapult_version=None) == (
        REFRESH_INITIAL,
        REFRESH_EXPLICIT,
    )
    assert (
        mosaic_refresh_needed(SettingsRefreshState(True, now, has_currency_definition=True), False)
        is False
    )
    assert mosaic_refresh_needed(
        SettingsRefreshState(True, now, has_currency_definition=True), True
    )
