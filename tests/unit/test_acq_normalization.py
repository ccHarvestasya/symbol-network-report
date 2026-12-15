"""ブロック・取引正規化（P02-06）とStatement・Alias・Receipt正規化（P02-07）の異常系。"""

import copy
import dataclasses

import pytest
from bson import Int64, ObjectId

from support.fake_chain import CURRENCY, NAMESPACE, FakeChain, alias_address, signed64
from symbol_network_report.acquisition.blocks import (
    TX_MOSAIC_ALIAS,
    TX_NAMESPACE_REGISTRATION,
    normalize_block,
    normalize_transactions,
)
from symbol_network_report.acquisition.mongo import StatementRows
from symbol_network_report.acquisition.statements import (
    ResolutionEntry,
    ResolutionStatement,
    block_rewards,
    normalize_statements,
    resolve_address,
    resolve_mosaic,
)
from symbol_network_report.core.identifiers import NetworkIdentifier

NET = NetworkIdentifier.TESTNET
GEN = b"\x11" * 32


@pytest.fixture
def chain():
    return FakeChain()


def blocks_of(chain, heights):
    result = {}
    for h in heights:
        record, _ = normalize_block(chain.blocks[h], NET, GEN, 0)
        result[h] = record
    return result


def txs_at(chain, heights):
    return [copy.deepcopy(t) for t in chain.transactions if int(t["meta"]["height"]) in heights]


def test_block_identity_failure_is_not_adoptable(chain):
    row = copy.deepcopy(chain.blocks[3])
    row["meta"]["hash"] = b"\x01" * 31
    record, issues = normalize_block(row, NET, GEN, 0)
    assert record is None and issues[0].code == "invalid_binary"
    row = copy.deepcopy(chain.blocks[3])
    row["block"]["network"] = 0x68
    record, issues = normalize_block(row, NET, GEN, 0)
    assert record is None and issues[0].code == "network_mismatch"


def test_unknown_block_type_and_nemesis_mismatch(chain):
    row = copy.deepcopy(chain.blocks[3])
    row["block"]["type"] = 0x9999
    record, _ = normalize_block(row, NET, GEN, 0)
    assert record.kind == "unknown" and record.block_type == 0x9999
    assert ("block.type", "unknown_type") in {(i.field, i.code) for i in record.field_issues}
    row["block"]["type"] = 0x8043
    record, _ = normalize_block(row, NET, GEN, 0)
    assert ("block.type", "invalid_structure") in {(i.field, i.code) for i in record.field_issues}


def test_unknown_transaction_type_keeps_common_count(chain):
    rows = txs_at(chain, {2})
    rows[0]["transaction"]["type"] = 0x4999
    result = normalize_transactions(rows, blocks_of(chain, [2]), NET, GEN)
    record = result.top_level[0]
    assert record.transaction_type == 0x4999 and record.transfer is None
    assert result.checks[2].counts_verified is True  # 共通構造の件数は保持
    assert result.checks[2].unknown_types == 1


def test_unsupported_body_version_is_not_interpreted(chain):
    rows = txs_at(chain, {2})
    rows[0]["transaction"]["version"] = 2
    result = normalize_transactions(rows, blocks_of(chain, [2]), NET, GEN)
    record = result.top_level[0]
    assert record.transfer is None
    assert ("transaction.version", "unsupported_version") in {
        (i.field, i.code) for i in record.field_issues
    }


def test_aggregate_parent_mismatch_is_local(chain):
    rows = txs_at(chain, {3, 6})
    for row in rows:
        if int(row["meta"]["height"]) == 3 and "aggregateId" in row["meta"]:
            row["meta"]["aggregateHash"] = b"\x05" * 32
    result = normalize_transactions(rows, blocks_of(chain, [3, 6]), NET, GEN)
    assert result.checks[3].structure_verified is False
    assert "aggregate_parent_mismatch" in result.checks[3].codes
    assert result.checks[6].complete


def test_invalid_aggregate_id_is_not_top_level(chain):
    rows = txs_at(chain, {3})
    child = next(r for r in rows if "aggregateId" in r["meta"])
    child["meta"]["aggregateId"] = None
    result = normalize_transactions(rows, blocks_of(chain, [3]), NET, GEN)
    assert result.checks[3].invalid_rows == 1
    assert result.checks[3].counts_verified is None
    assert len(result.top_level) == 1  # null aggregateIdの行をトップレベルとみなさない


def test_duplicate_top_level_index(chain):
    rows = txs_at(chain, {6})
    rows[1]["meta"]["index"] = 0
    result = normalize_transactions(rows, blocks_of(chain, [6]), NET, GEN)
    assert "duplicate_index" in result.checks[6].codes
    assert not result.checks[6].complete


def test_fee_mismatch_detected(chain):
    blocks = blocks_of(chain, [2])
    rows = txs_at(chain, {2})
    rows[0]["transaction"]["size"] = 999
    result = normalize_transactions(rows, blocks, NET, GEN)
    assert result.checks[2].fee_verified is False and "fee_mismatch" in result.checks[2].codes


def test_rows_outside_chunk_are_unattributed(chain):
    rows = txs_at(chain, {2, 4})
    result = normalize_transactions(rows, blocks_of(chain, [2]), NET, GEN)
    assert result.unattributed_rows == 1
    assert result.checks[2].counts_verified is None


def test_transfer_message_and_mosaics(chain):
    rows = txs_at(chain, {2})
    top = rows[0]
    del top["transaction"]["mosaics"]
    result = normalize_transactions([top], blocks_of(chain, [2]), NET, GEN)
    transfer = result.top_level[0].transfer
    assert transfer.mosaics is None  # 欠損を空配列と同一視しない
    assert transfer.encrypted_format is False  # 既知版はメッセージ省略=空
    top = txs_at(chain, {2})[0]
    top["transaction"]["mosaics"] = []
    top["transaction"]["message"] = b"\x01" + bytes(10)
    transfer = normalize_transactions([top], blocks_of(chain, [2]), NET, GEN).top_level[0].transfer
    assert transfer.mosaics == () and transfer.encrypted_format is False
    top["transaction"]["message"] = "plain"
    transfer = normalize_transactions([top], blocks_of(chain, [2]), NET, GEN).top_level[0].transfer
    assert transfer.encrypted_format is None


def test_operation_bodies(chain):
    blocks = blocks_of(chain, [2])
    base = txs_at(chain, {2})[0]
    ns = copy.deepcopy(base)
    ns["transaction"] = {
        "type": TX_NAMESPACE_REGISTRATION,
        "version": 1,
        "network": NET.value,
        "signerPublicKey": base["transaction"]["signerPublicKey"],
        "size": 200,
        "maxFee": Int64(1),
        "registrationType": 0,
        "id": signed64(NAMESPACE),
        "name": b"my-namespace",
        "duration": Int64(100),
    }
    alias = copy.deepcopy(ns)
    alias["_id"] = ObjectId()
    alias["meta"]["index"] = 1
    alias["meta"]["hash"] = b"\x44" * 32
    alias["transaction"] = {
        "type": TX_MOSAIC_ALIAS,
        "version": 1,
        "network": NET.value,
        "signerPublicKey": base["transaction"]["signerPublicKey"],
        "size": 200,
        "maxFee": Int64(1),
        "namespaceId": signed64(NAMESPACE),
        "aliasAction": 1,
        "mosaicId": signed64(CURRENCY),
    }
    result = normalize_transactions([ns, alias], blocks, NET, GEN)
    registration, link = result.top_level
    assert registration.operation.name == "my-namespace"
    assert registration.operation.duration == 100 and registration.operation.parent_id is None
    assert link.operation.alias_action == 1 and link.operation.mosaic_id == CURRENCY
    ns["transaction"]["name"] = b"Bad Name"
    record = normalize_transactions([ns], blocks, NET, GEN).top_level[0]
    assert record.operation.name is None


# ---- Statement・Alias・Receipt ------------------------------------------------------------------


def statements_for(chain, heights):
    def pick(rows):
        return tuple(copy.deepcopy(r) for r in rows if int(r["statement"]["height"]) in heights)

    return StatementRows(
        pick(chain.transaction_statements),
        pick(chain.address_statements),
        pick(chain.mosaic_statements),
    )


def test_statement_counts_and_duplicates(chain):
    blocks = blocks_of(chain, [3, 4])
    result, unattributed = normalize_statements(statements_for(chain, {3, 4}), blocks)
    assert unattributed == 0
    assert result[3].complete is True and result[3].document_count == 3
    rows = statements_for(chain, {3, 4})
    rows = StatementRows(
        rows.transaction + rows.transaction[:1], rows.address_resolution, rows.mosaic_resolution
    )
    result, _ = normalize_statements(rows, blocks)
    assert result[3].complete is False and "statement_count_mismatch" in result[3].codes


def test_unordered_resolution_entries_are_invalid(chain):
    blocks = blocks_of(chain, [3])
    rows = statements_for(chain, {3})
    entries = rows.mosaic_resolution[0]["statement"]["resolutionEntries"]
    entries.reverse()
    result, _ = normalize_statements(rows, blocks)
    assert result[3].mosaic[NAMESPACE].valid is False
    assert result[3].complete is False


def make_statements(chain, kind, unresolved, entries):
    blocks = blocks_of(chain, [3])
    result, _ = normalize_statements(statements_for(chain, {3}), blocks)
    statements = result[3]
    table = statements.address if kind == "address" else statements.mosaic
    table[unresolved] = ResolutionStatement(
        kind, 3, unresolved, tuple(ResolutionEntry(s, r) for s, r in entries), True
    )
    return statements


def test_alias_resolution_selects_latest_preceding_source(chain):
    a, b = chain.alias_target, chain.recipient
    alias = alias_address(NET, NAMESPACE)
    statements = make_statements(chain, "address", alias, [((1, 0), a), ((2, 1), b)])
    assert resolve_address(alias, (1, 5), statements, NET, 3, b"").resolved == a
    assert resolve_address(alias, (2, 1), statements, NET, 3, b"").resolved == b
    assert resolve_address(alias, (3, 0), statements, NET, 3, b"").selected_source == (2, 1)
    missing = resolve_address(alias, (0, 9), statements, NET, 3, b"")
    assert missing.status == "missing" and missing.resolved is None  # 後続のsourceを選ばない


def test_alias_ambiguous_and_invalid(chain):
    alias = alias_address(NET, NAMESPACE)
    statements = make_statements(
        chain, "address", alias, [((1, 0), chain.alias_target), ((1, 0), chain.recipient)]
    )
    result = resolve_address(alias, (2, 0), statements, NET, 3, b"")
    assert result.status == "ambiguous" and result.code == "resolution_ambiguous"
    statements = make_statements(chain, "mosaic", NAMESPACE, [((1, 0), NAMESPACE)])
    assert resolve_mosaic(NAMESPACE, (1, 0), statements, 3, b"").status == "invalid"
    assert resolve_mosaic(CURRENCY, (1, 0), None, 3, b"").status == "direct"
    assert resolve_mosaic(NAMESPACE, (1, 0), None, 3, b"").status == "missing"
    bad = bytes([0x98]) + bytes(23)
    assert resolve_address(bad, (1, 0), None, NET, 3, b"").code == "invalid_address"


def test_rewards_require_complete_statements_and_currency(chain):
    blocks = blocks_of(chain, [4])
    statements, _ = normalize_statements(statements_for(chain, {4}), blocks)
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert rewards.verified is True and rewards.payout_total == rewards.fee + rewards.inflation
    rewards = block_rewards(blocks[4], statements[4], None)
    assert rewards.inflation is None and "settings_unverified" in rewards.codes
    rewards = block_rewards(blocks[4], statements[4], 0x1234)
    assert rewards.payout_total is None and "receipt_mismatch" in rewards.codes
    rows = statements_for(chain, {4})
    rows.transaction[0]["statement"]["receipts"][0]["amount"] = Int64(1)
    statements, _ = normalize_statements(rows, blocks)
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert rewards.verified is False and "receipt_mismatch" in rewards.codes


def test_no_inflation_receipt_is_zero_only_when_complete(chain):
    blocks = blocks_of(chain, [4])
    rows = statements_for(chain, {4})
    receipts = rows.transaction[0]["statement"]["receipts"]
    receipts[0]["amount"] = Int64(int(receipts[0]["amount"]) - int(receipts[1]["amount"]))
    del receipts[1]
    statements, _ = normalize_statements(rows, blocks)
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert rewards.inflation == 0 and rewards.verified is True
    rows = StatementRows((), (), ())
    statements, _ = normalize_statements(rows, blocks)
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert rewards.inflation is None and rewards.verified is None


def test_receipt_versions_and_other_types(chain):
    blocks = blocks_of(chain, [4])
    rows = statements_for(chain, {4})
    receipts = rows.transaction[0]["statement"]["receipts"]
    receipts.append({"version": 1, "type": 0x3148})  # 対象外Receiptは種別だけ扱う
    statements, _ = normalize_statements(rows, blocks)
    assert block_rewards(blocks[4], statements[4], CURRENCY).verified is True
    receipts[0]["version"] = 2
    statements, _ = normalize_statements(rows, blocks)
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert "unsupported_version" in rewards.codes and rewards.payout_total is None


def test_excluded_heights_do_not_affect_other_blocks(chain):
    rows = txs_at(chain, {2, 4})
    result = normalize_transactions(rows, blocks_of(chain, [2]), NET, GEN, frozenset({4}))
    assert result.unattributed_rows == 0
    assert result.checks[2].complete and 4 not in result.checks


def test_meta_addresses_diagnostics(chain):
    rows = txs_at(chain, {2})
    addresses = rows[0]["meta"]["addresses"]
    rows[0]["meta"]["addresses"] = [addresses[0], addresses[0], bytes([0x98]) + bytes(23)]
    record = normalize_transactions(rows, blocks_of(chain, [2]), NET, GEN).top_level[0]
    codes = {(i.field, i.code) for i in record.field_issues}
    assert ("meta.addresses", "duplicate_record") in codes
    assert ("meta.addresses", "invalid_address") in codes


def test_reward_receipt_outside_block_source_is_unverified(chain):
    blocks = blocks_of(chain, [4])
    rows = statements_for(chain, {4})
    block_statement = next(
        r for r in rows.transaction if int(r["statement"]["source"]["primaryId"]) == 0
    )
    receipts = block_statement["statement"]["receipts"]
    moved = receipts.pop(1)  # Inflationを取引起点のStatementへ移す（合計は変わらない）
    other = copy.deepcopy(block_statement)
    other["statement"]["source"] = {"primaryId": 1, "secondaryId": 0}
    other["statement"]["receipts"] = [moved]
    blocks[4] = dataclasses.replace(blocks[4], statements_count=blocks[4].statements_count + 1)
    rows = StatementRows(
        rows.transaction + (other,), rows.address_resolution, rows.mosaic_resolution
    )
    statements, _ = normalize_statements(rows, blocks)
    assert statements[4].complete is True  # Statement自体は件数どおり
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert "receipt_mismatch" in rewards.codes
    assert rewards.inflation is None and rewards.payout_total is None
    assert rewards.verified is None  # R=F+Iが数値上一致しても完全・照合済みとしない
    assert all(r.source == (0, 0) for r in rewards.receipts)


def test_valid_document_count_excludes_duplicates_and_invalid(chain):
    blocks = blocks_of(chain, [3])
    rows = statements_for(chain, {3})
    assert normalize_statements(rows, blocks)[0][3].valid_document_count == 3
    broken = copy.deepcopy(rows.address_resolution[0])
    broken["statement"]["resolutionEntries"][0]["resolved"] = b"\x98"  # 解決値の長さ不正
    rows = StatementRows(rows.transaction + rows.transaction[:1], (broken,), rows.mosaic_resolution)
    statements = normalize_statements(rows, blocks)[0][3]
    assert statements.document_count == 4
    assert statements.valid_document_count == 2  # 重複1件・不正1件を除く


def test_conflicting_duplicate_resolution_is_ambiguous(chain):
    blocks = blocks_of(chain, [3])
    rows = statements_for(chain, {3})
    original = rows.mosaic_resolution[0]
    conflicting = copy.deepcopy(original)
    for entry in conflicting["statement"]["resolutionEntries"]:
        entry["resolved"] = signed64(CURRENCY + 1)
    for order in ((original, conflicting), (conflicting, original)):  # 文書順に依存しない
        rows = StatementRows(rows.transaction, rows.address_resolution, order)
        statements = normalize_statements(rows, blocks)[0][3]
        assert "duplicate_record" in statements.codes and statements.complete is False
        result = resolve_mosaic(NAMESPACE, (9, 9), statements, 3, b"")
        assert result.status == "ambiguous" and result.resolved is None
        assert result.code == "resolution_ambiguous"
    unreadable = copy.deepcopy(original)
    unreadable["statement"]["resolutionEntries"] = "broken"
    for order in ((original, unreadable), (unreadable, original)):
        rows = StatementRows(rows.transaction, rows.address_resolution, order)
        statements = normalize_statements(rows, blocks)[0][3]
        assert resolve_mosaic(NAMESPACE, (9, 9), statements, 3, b"").status == "ambiguous"
    # 内容が同じ重複は根拠が矛盾しないため解決できる（Statementは不完全のまま）
    rows = StatementRows(rows.transaction, rows.address_resolution, (original, original))
    statements = normalize_statements(rows, blocks)[0][3]
    assert statements.complete is False
    assert resolve_mosaic(NAMESPACE, (9, 9), statements, 3, b"").status == "resolved"


@pytest.mark.parametrize("bad_type", [None, "x", -1, 0x10000])
def test_unreadable_receipt_type_leaves_rewards_unverified(chain, bad_type):
    blocks = blocks_of(chain, [4])
    rows = statements_for(chain, {4})
    receipts = rows.transaction[0]["statement"]["receipts"]
    inflation = next(r for r in receipts if r["type"] == 0x5143)
    harvest = next(r for r in receipts if r["type"] == 0x2143)
    harvest["amount"] = Int64(blocks[4].total_fee)  # I=0と誤読すればR=F+Iが成立する状態
    if bad_type is None:
        del inflation["type"]
    else:
        inflation["type"] = bad_type
    statements, _ = normalize_statements(rows, blocks)
    rewards = block_rewards(blocks[4], statements[4], CURRENCY)
    assert "receipt_mismatch" in rewards.codes
    assert rewards.inflation is None and rewards.payout_total is None
    assert rewards.verified is None
