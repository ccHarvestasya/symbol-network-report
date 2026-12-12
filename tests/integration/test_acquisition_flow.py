"""取得層の結合試験: 収集開始照合→チャンク取得→品質判定（P02-04/05/06/07/09）。"""

import pytest
from bson import Int64

from support.fake_chain import CURRENCY, EPOCH_ADJUSTMENT, INFLATION, FakeChain, FakeClock, Routes
from symbol_network_report.acquisition.acquire import (
    ChunkInput,
    acquire_chunk,
    recheck_run_end,
    start_run,
)
from symbol_network_report.acquisition.boundary import VerifiedAnchor
from symbol_network_report.acquisition.http import HttpJsonSource
from symbol_network_report.acquisition.mongo import MongoReader
from symbol_network_report.acquisition.rest import RestReader
from symbol_network_report.acquisition.runtime import AcquisitionLimits, Budget
from symbol_network_report.core.identifiers import ChainIdentity, NetworkIdentifier, new_uuid
from symbol_network_report.core.quality import (
    Acquisition,
    Completeness,
    Disposition,
    Finality,
    IdentityStatus,
)
from symbol_network_report.core.ranges import HeightRange

LIMITS = AcquisitionLimits(max_attempts=1)


@pytest.fixture
def chain() -> FakeChain:
    return FakeChain()


def readers(chain: FakeChain, routes: Routes | None = None, db=None):
    clock = FakeClock()
    budget = Budget(clock, 300)
    routes = routes or Routes(chain.rest_routes())
    source = HttpJsonSource(routes.client(), "http://127.0.0.1:3000", _rest(), LIMITS, budget)
    rest = RestReader(source, chain.network)
    mongo = MongoReader(db or chain.database(), chain.network, LIMITS, budget)
    return rest, mongo, clock


def _rest():
    from symbol_network_report.core.quality import Source

    return Source.REST


def begin(chain, *, registered="default", anchor=None, routes=None, db=None):
    rest, mongo, clock = readers(chain, routes, db)
    started = start_run(
        run_id=new_uuid(),
        network=chain.network,
        rest=rest,
        mongo=mongo,
        registered=chain.identity if registered == "default" else registered,
        stored_anchor=anchor,
        settings_version=1,
        now_ms=clock.utc_ms,
    )
    return started, rest, mongo, clock


def test_start_run_fixes_boundary_and_verifies_identity(chain):
    started, *_ = begin(chain)
    context = started.context
    assert context.identity_status is IdentityStatus.VERIFIED
    assert context.onchain_allowed
    boundary = context.boundary
    assert (boundary.height, boundary.finalized_height, boundary.provisional_ceiling) == (
        30,
        20,
        25,
    )
    assert context.verified_anchor == VerifiedAnchor(
        chain.identity.generation_id, 20, chain.hash(20)
    )
    observation = started.observation
    assert observation.generation_id == chain.identity.generation_id
    assert observation.latest_hash == chain.hash(30)
    assert observation.finalized_verified is True
    assert observation.finalized_timestamp_ms == 20 * 30_000
    assert observation.finality is Finality.NOT_APPLICABLE
    assert (observation.api_node_up, observation.db_up) == (True, True)


def test_unregistered_generation_is_candidate_only(chain):
    started, *_ = begin(chain, registered=None)
    context = started.context
    assert context.identity_status is IdentityStatus.UNREGISTERED
    assert context.generation_id is None
    assert not context.onchain_allowed
    assert context.identity.candidate == chain.identity
    # チェーン状態は世代未確認の観測として継続する
    assert started.observation.generation_id is None
    assert started.observation.height == 30


def test_other_generation_stops_network(chain):
    other = ChainIdentity.create(chain.network, b"\x01" * 32, chain.seed)
    started, *_ = begin(chain, registered=other)
    assert started.context.identity_status is IdentityStatus.MISMATCH
    assert started.context.disposition is Disposition.STOP_NETWORK
    assert started.observation.generation_id is None
    assert "generation_mismatch" in {i.code for i in started.context.issues}


def test_seed_mismatch_stops_network(chain):
    other = ChainIdentity.create(chain.network, chain.hash(1), b"\x02" * 32)
    started, *_ = begin(chain, registered=other)
    assert started.context.disposition is Disposition.STOP_NETWORK
    assert "seed_mismatch" in {i.code for i in started.context.issues}


def test_mongo_unreachable_defers_without_mismatch(chain):
    db = chain.database()
    from pymongo.errors import ServerSelectionTimeoutError

    db.find_error["blocks"] = ServerSelectionTimeoutError("down")
    started, *_ = begin(chain, db=db)
    assert started.context.identity_status is IdentityStatus.UNVERIFIED
    assert started.context.disposition is Disposition.DEFER
    assert "identity_evidence_missing" in {i.code for i in started.context.issues}


def test_finalized_hash_disagreement_defers_run(chain):
    routes = Routes(chain.rest_routes())
    bad = chain.rest_block(20)
    bad["meta"]["hash"] = "AB" * 32
    routes.routes["/blocks/20"] = bad
    started, *_ = begin(chain, routes=routes)
    assert started.context.finalization.verified is False
    assert started.context.disposition is Disposition.DEFER
    assert not started.context.onchain_allowed


def test_stored_anchor_mismatch_stops_and_regression_defers(chain):
    gen = chain.identity.generation_id
    started, *_ = begin(chain, anchor=VerifiedAnchor(gen, 15, b"\x05" * 32))
    assert started.context.disposition is Disposition.STOP_NETWORK
    assert started.context.verified_anchor is None
    started, *_ = begin(chain, anchor=VerifiedAnchor(gen, 25, chain.hash(25)))
    assert started.context.disposition is Disposition.DEFER
    assert "finalization_regressed" in {i.code for i in started.context.issues}


def test_finalized_above_tip_is_rejected(chain):
    routes = Routes(chain.rest_routes())
    routes.routes["/chain/info"]["height"] = "10"
    started, *_ = begin(chain, routes=routes)
    assert started.context.boundary is None
    assert not started.context.onchain_allowed


def chunk_input(start, end, finality=Finality.FINALIZED, **kwargs):
    values = {
        "epoch_adjustment_seconds": EPOCH_ADJUSTMENT,
        "currency_mosaic_id": CURRENCY,
    }
    values.update(kwargs)
    return ChunkInput(HeightRange(start, end), finality, **values)


def test_acquire_finalized_chunk(chain):
    started, rest, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 12), clock.utc_ms)
    assert result.acquisition is Acquisition.ACQUIRED
    assert result.adoptable
    records = result.records
    assert [b.height for b in records.blocks] == list(range(1, 13))
    assert records.blocks[1].difficulty == 2**64 - 5  # U64の符号なし復元
    assert records.blocks[0].timestamp_utc_ms == EPOCH_ADJUSTMENT * 1000 + 30_000
    coverage = {c.data_kind: c for c in result.coverage}
    assert coverage["blocks"].completeness is Completeness.COMPLETE
    assert coverage["transactions"].completeness is Completeness.COMPLETE
    assert coverage["statements"].count_verified is True
    # Embedded送金のAliasはStatementから解決する
    embedded = [t for t in records.transfers if t.embedded_index is not None]
    assert embedded and all(t.recipient.status == "resolved" for t in embedded)
    assert {t.recipient.resolved for t in embedded} == {chain.alias_target}
    assert all(t.mosaics[0].resolution.resolved == CURRENCY for t in embedded)
    assert all(t.encrypted_format is True for t in embedded)
    supply = [o for o in records.operations if o.operation_kind == "mosaic_supply_increase"]
    assert supply and all(o.resolution.resolved == CURRENCY for o in supply)
    rewards = records.rewards[4]
    assert rewards.inflation == INFLATION and rewards.verified is True
    assert rewards.payouts == ((chain.harvester, rewards.fee + INFLATION),)
    assert records.rewards[1].verified is None  # Nemesisは照合対象外


def test_hash_change_between_reads_is_not_adopted(chain):
    started, _, mongo, clock = begin(chain)
    db = mongo._database
    baseline = len([c for c in db.calls if c[0] == "blocks"])

    def mutate(database, count):
        # チャンクの2回目のblocks読取り（事後のハッシュ再照合）前にブロック5を書き換える
        if count == baseline + 2:
            for doc in database.data["blocks"]:
                if doc["block"]["height"] == 5:
                    doc["meta"]["hash"] = b"\x09" * 32

    db.hooks["blocks"] = mutate
    result = acquire_chunk(started.context, mongo, chunk_input(1, 10), clock.utc_ms)
    assert not result.adoptable and result.records is None
    assert result.disposition is Disposition.DEFER
    assert "block_hash_changed" in {i.code for i in result.issues}


def test_stored_finalized_hash_mismatch_stops(chain):
    started, _, mongo, clock = begin(chain)
    request = chunk_input(1, 10, stored_hashes={3: b"\x07" * 32})
    result = acquire_chunk(started.context, mongo, request, clock.utc_ms)
    assert result.disposition is Disposition.STOP_NETWORK
    assert not result.adoptable


def test_missing_block_is_gap_for_finalized_and_rejected_for_provisional(chain):
    del chain.blocks[7]
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 10), clock.utc_ms)
    coverage = {c.data_kind: c for c in result.coverage}
    assert result.adoptable
    assert coverage["blocks"].missing_height_ranges == (HeightRange(7, 7),)
    assert coverage["blocks"].continuity_verified is None
    # 欠損の後ろの高（8）は接続未確認として検証済みに含めない
    assert HeightRange(8, 8) not in coverage["blocks"].validated_height_ranges
    mongo._database.data["blocks"] = [
        d for d in mongo._database.data["blocks"] if d["block"]["height"] != 23
    ]
    result = acquire_chunk(
        started.context, mongo, chunk_input(21, 25, Finality.PROVISIONAL), clock.utc_ms
    )
    assert not result.adoptable


def test_transaction_limit_is_shrinkable_failure(chain):
    started, _, _, clock = begin(chain)
    limits = AcquisitionLimits(transaction_row_limit=3)
    mongo = MongoReader(chain.database(), chain.network, limits, Budget(clock, 300))
    result = acquire_chunk(started.context, mongo, chunk_input(1, 12), clock.utc_ms)
    assert result.acquisition is Acquisition.FAILED
    assert result.failure_code == "row_limit_exceeded" and result.shrinkable
    assert result.records is None


def test_count_mismatch_is_local_to_block(chain):
    chain.blocks[6]["meta"]["totalTransactionsCount"] = 5
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 12), clock.utc_ms)
    tx = {c.data_kind: c for c in result.coverage}["transactions"]
    assert tx.mismatched_height_ranges == (HeightRange(6, 6),)
    assert result.records.transactions.checks[6].counts_verified is False
    assert result.records.transactions.checks[8].complete
    assert result.adoptable


def test_statement_count_missing_leaves_rewards_unverified(chain):
    del chain.blocks[4]["meta"]["statementsCount"]
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 6), clock.utc_ms)
    rewards = result.records.rewards[4]
    assert rewards.inflation is None and rewards.payout_total is None
    assert len(rewards.receipts) == 2  # 既知の値は部分的な根拠として保持
    assert result.records.rewards[2].verified is True


def test_alias_without_statement_is_unresolved(chain):
    chain.address_statements.clear()
    for h in (3, 6, 9, 12):
        chain.blocks[h]["meta"]["statementsCount"] -= 1
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 12), clock.utc_ms)
    embedded = [t for t in result.records.transfers if t.embedded_index is not None]
    assert all(t.recipient.status == "missing" and t.recipient.resolved is None for t in embedded)
    assert "resolution_missing" in {i.code for i in result.issues}


def test_unknown_epoch_keeps_raw_timestamp(chain):
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(
        started.context, mongo, chunk_input(1, 3, epoch_adjustment_seconds=None), clock.utc_ms
    )
    block = result.records.blocks[0]
    assert block.timestamp_ms == 30_000 and block.timestamp_utc_ms is None


def test_chunk_outside_fixed_boundary_is_rejected(chain):
    started, _, mongo, clock = begin(chain)
    with pytest.raises(ValueError):
        acquire_chunk(started.context, mongo, chunk_input(15, 21), clock.utc_ms)
    with pytest.raises(ValueError):
        acquire_chunk(
            started.context, mongo, chunk_input(20, 22, Finality.PROVISIONAL), clock.utc_ms
        )
    with pytest.raises(ValueError):
        acquire_chunk(
            started.context, mongo, chunk_input(24, 26, Finality.PROVISIONAL), clock.utc_ms
        )


def test_invalid_field_is_local(chain):
    chain.blocks[5]["block"]["difficulty"] = 1.5
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 6), clock.utc_ms)
    block = {b.height: b for b in result.records.blocks}[5]
    assert block.difficulty is None
    assert any(i.field == "block.difficulty" and i.code == "invalid_type" for i in result.issues)
    assert {c.data_kind: c for c in result.coverage}["blocks"].completeness is Completeness.COMPLETE


def test_run_end_recheck(chain):
    started, rest, mongo, _ = begin(chain)
    assert recheck_run_end(started.context, rest, mongo).verified
    chain.blocks[20]["meta"]["hash"] = b"\x03" * 32
    db = chain.database()
    mongo = MongoReader(db, chain.network, LIMITS, Budget.unlimited())
    end = recheck_run_end(started.context, rest, mongo)
    assert end.disposition is Disposition.STOP_NETWORK


def test_mainnet_and_testnet_are_not_mixed():
    testnet = FakeChain(NetworkIdentifier.TESTNET)
    mainnet = FakeChain(NetworkIdentifier.MAINNET)
    rest, mongo, clock = readers(testnet, Routes(mainnet.rest_routes()))
    started = start_run(
        run_id=new_uuid(),
        network=NetworkIdentifier.TESTNET,
        rest=rest,
        mongo=mongo,
        registered=testnet.identity,
        stored_anchor=None,
        settings_version=1,
        now_ms=clock.utc_ms,
    )
    assert started.context.disposition is Disposition.STOP_NETWORK
    assert "network_mismatch" in {i.code for i in started.context.issues}


def test_mongo_rows_keep_int64_types(chain):
    assert type(chain.blocks[1]["block"]["height"]) is Int64


def _observation_codes(observation):
    return {(i.code, i.operation, i.field) for i in observation.issues}


def test_observation_keeps_reasons_for_failed_reads(chain):
    from support.fake_chain import raw_response

    routes = Routes(chain.rest_routes())
    routes.overrides["/chain/info"] = lambda r: raw_response(b"{}", 404)
    routes.overrides["/node/health"] = lambda r: raw_response(b"{}", 401)
    started, *_ = begin(chain, routes=routes)
    observation = started.observation
    assert observation.height is None and observation.api_node_up is None
    codes = _observation_codes(observation)
    assert ("source_missing", "rest_chain_info", None) in codes
    assert ("authentication_failed", "rest_node_health", None) in codes


def test_observation_keeps_reasons_for_latest_block_and_health_fields(chain):
    from support.fake_chain import raw_response

    routes = Routes(chain.rest_routes())
    routes.overrides["/blocks/30"] = lambda r: raw_response(b"{}", 404)
    routes.routes["/node/health"] = {"status": {"apiNode": "up", "db": "broken"}}
    started, *_ = begin(chain, routes=routes)
    observation = started.observation
    assert observation.latest_hash is None and observation.db_up is None
    assert observation.api_node_up is True
    codes = _observation_codes(observation)
    assert ("source_missing", "rest_block", None) in codes
    assert ("invalid_range", "rest_node_health", "status.db") in codes


def test_observation_keeps_boundary_reason(chain):
    routes = Routes(chain.rest_routes())
    routes.routes["/chain/info"]["latestFinalizedBlock"]["height"] = "40"
    started, *_ = begin(chain, routes=routes)
    observation = started.observation
    assert observation.latest_hash is None
    assert ("invalid_range", "boundary", "latestFinalizedBlock.height") in _observation_codes(
        observation
    )


def test_invalid_statement_documents_are_not_valid_count(chain):
    rows = [r for r in chain.transaction_statements if int(r["statement"]["height"]) == 4]
    rows[0]["statement"]["receipts"][0]["amount"] = "bad"
    started, _, mongo, clock = begin(chain)
    result = acquire_chunk(started.context, mongo, chunk_input(1, 12), clock.utc_ms)
    coverage = {c.data_kind: c for c in result.coverage}["statements"]
    assert coverage.invalid_count == 1
    assert coverage.valid_count == coverage.received_count - 1
