#!/usr/bin/env python3
"""Phase 0: bounded block/transaction count and fee reconciliation."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import resource

from inspect_chain_identity import (
    require, uint, bson_number, mongo_failure_reason, checkpoint_fingerprint,
)

MAX_TX = 1000
AGGREGATE_TYPES = {16705, 16961}  # provisional protocol codes
JS = r"""
const d = db.getSiblingDB("catapult");
const timings = [];
function read(label, name, filter, sort, projection, limit, index) {
    const q = {find: name, filter, sort, projection, limit,
        batchSize: limit, singleBatch: true, maxTimeMS: 5000};
    const explainStart = Date.now();
    const e = d.runCommand({explain: q, verbosity: "queryPlanner", maxTimeMS: 5000});
    const explainMs = Date.now() - explainStart;
    if (!e.ok || !e.queryPlanner?.winningPlan) throw Error("SNR_EXPLAIN_FAILED_" + label);
    const stages = [];
    function walk(x) {
        if (!x || typeof x !== "object") return;
        if (x.stage) stages.push(x);
        for (const v of Object.values(x)) walk(v);
    }
    const p = e.queryPlanner.winningPlan;
    walk(p.queryPlan || p);
    const scans = stages.filter(x => x.stage === "IXSCAN");
    if (scans.length !== 1 || scans[0].indexName !== index ||
        stages.some(x => ["COLLSCAN", "SORT"].includes(x.stage)))
        throw Error("SNR_UNEXPECTED_PLAN_" + label);
    const queryStart = Date.now();
    const r = d.runCommand(q);
    const queryMs = Date.now() - queryStart;
    if (!r.ok || !r.cursor) throw Error("SNR_FIND_FAILED_" + label);
    timings.push({label, index, explainMs, queryMs, rows: r.cursor.firstBatch.length});
    return r.cursor.firstBatch;
}
const blockProjection = {_id: 0, "block.height": 1, "block.timestamp": 1,
    "block.network": 1, "block.type": 1, "block.difficulty": 1,
    "block.feeMultiplier": 1, "block.size": 1, "block.previousBlockHash": 1,
    "block.signerPublicKey": 1, "block.beneficiaryAddress": 1,
    "block.harvestingEligibleAccountsCount": 1, "block.votingEligibleAccountsCount": 1,
    "block.totalVotingBalance": 1, "block.previousImportanceBlockHash": 1,
    "meta.hash": 1, "meta.transactionsCount": 1,
    "meta.totalTransactionsCount": 1, "meta.totalFee": 1};
const txProjection = {"meta.height": 1, "meta.index": 1, "meta.hash": 1,
    "meta.aggregateId": 1, "meta.aggregateHash": 1, "transaction.type": 1,
    "transaction.network": 1, "transaction.size": 1, "transaction.maxFee": 1,
    "transaction.signerPublicKey": 1, "transaction.cosignatures.signerPublicKey": 1};
const fixedLo = NumberLong(sampleParams.lo), fixedHi = NumberLong(sampleParams.hi);
const latest = (rangeMode || bondedMode) ? [] : read("LATEST_TX", "transactions",
    {"meta.height": {$lte: fixedHi}}, {"meta.height": -1},
    {_id: 0, "meta.height": 1, "meta.aggregateId": 1, "meta.index": 1,
     "transaction.type": 1, "transaction.size": 1},
    paddingMode ? 100 : aggregateMode ? 30 : 1, "meta.height_-1");
if (!rangeMode && !bondedMode && !latest.length) throw Error("SNR_NO_TX_SAMPLE");
function sample(lo, hi, prev) {
    const blocks = read("BLOCK_RANGE", "blocks",
        {"block.height": {$gte: prev, $lte: hi}},
        {"block.height": 1}, blockProjection, rangeMode ? rangeParams.blockLimit : 12, "block.height_-1");
    const txs = read("TX_RANGE", "transactions",
        {"meta.height": {$gte: lo, $lte: hi}},
        {"meta.height": 1}, txProjection, 1001, "meta.height_-1");
    return {lo, hi, blocks, txs};
}
function atHeight(h) {
    if (BigInt(h.toString()) < 2n) throw Error("SNR_INVALID_SAMPLE_HEIGHT");
    const prev = NumberLong((BigInt(h.toString()) - 1n).toString());
    return sample(h, h, prev);
}
let result;
if (splitMode) {
    result = {};
    const lo = NumberLong(rangeParams.lo), hi = NumberLong(rangeParams.hi);
    const midValue = (BigInt(rangeParams.lo) + BigInt(rangeParams.hi)) / 2n;
    const mid = NumberLong(midValue.toString());
    const next = NumberLong((midValue + 1n).toString());
    const prev = NumberLong(rangeParams.prev);
    result.whole = sample(lo, hi, prev);
    result.first = sample(lo, mid, prev);
    result.second = sample(next, hi, mid);
} else if (rangeMode) {
    result = {range100: sample(NumberLong(rangeParams.lo), NumberLong(rangeParams.hi), NumberLong(rangeParams.prev))};
} else if (paddingMode) {
    result = {};
    const groups = new Map();
    for (const doc of latest) {
        if (Object.prototype.hasOwnProperty.call(doc.meta, "aggregateId")) continue;
        const key = doc.meta.height.toString();
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(doc);
    }
    for (const docs of groups.values()) {
        if (docs.length < 2) continue;
        docs.sort((a, b) => a.meta.index - b.meta.index);
        if (!docs.slice(0, -1).some(x => Number.isInteger(x.transaction?.size) &&
            x.transaction.size > 0 && x.transaction.size % 8 !== 0)) continue;
        const h = docs[0].meta.height;
        result["paddingHeight" + h.toString()] = atHeight(h);
        break;
    }
} else if (bondedMode) {
    result = {};
    // Type index only: no Height sort or unbounded search. Filter the small sample locally.
    const candidates = read("BONDED_SAMPLE", "transactions",
        {"transaction.type": NumberInt(16961)}, {},
        {_id: 0, "meta.height": 1, "meta.aggregateId": 1,
         "transaction.type": 1,
         cosignatureCount: {$cond: [{$isArray: "$transaction.cosignatures"},
             {$size: "$transaction.cosignatures"}, 0]}},
        30, "transaction.type_1");
    const eligible = candidates.filter(x => x.transaction?.type === 16961 &&
        !Object.prototype.hasOwnProperty.call(x.meta, "aggregateId") &&
        BigInt(x.meta.height.toString()) >= 2n &&
        BigInt(x.meta.height.toString()) <= BigInt(fixedHi.toString()));
    const selected = eligible.find(x => x.cosignatureCount > 0) || eligible[0];
    if (selected) result["bondedHeight" + selected.meta.height.toString()] = atHeight(selected.meta.height);
} else if (aggregateMode) {
    result = {};
    const seen = new Set();
    for (const code of [16705, 16961]) {
        const doc = latest.find(x => x.transaction?.type === code &&
            !Object.prototype.hasOwnProperty.call(x.meta, "aggregateId"));
        if (!doc) continue;
        const h = doc.meta.height;
        const key = h.toString();
        if (seen.has(key)) continue;
        seen.add(key);
        result["aggregateHeight" + key] = atHeight(h);
    }
    if (!seen.size) throw Error("SNR_NO_AGGREGATE_SAMPLE");
} else {
    result = {
        [sampleParams.mainnet ? "blockCandidate" : "emptyCandidate"]: sample(fixedLo, fixedHi, NumberLong(sampleParams.prev)),
        txCandidate: atHeight(latest[0].meta.height)
    };
    if (sampleParams.mainnet) {
        const importance = read("IMPORTANCE_SAMPLE", "blocks",
            {"block.type": NumberInt(33347), "block.height": {$gte: NumberLong("2"), $lte: fixedHi}},
            {"block.height": -1}, {_id: 0, "block.height": 1}, 1,
            "block.type_1_block.height_-1");
        if (importance.length) result.importanceCandidate = atHeight(importance[0].block.height);
    }
}
print(JSON.stringify(EJSON.serialize(rangeMode ? {samples: result, timings} : result, {relaxed: false})));
"""


def n32(v):
    return bson_number(v, "$numberInt", 2**31 - 1)


def n64(v):
    return bson_number(v, "$numberLong", 2**63 - 1)


def binary(v, size):
    import base64
    require(isinstance(v, dict) and set(v) == {"$binary"}, "invalid binary type")
    require(v["$binary"].get("subType") == "00", "unexpected binary subtype")
    raw = base64.b64decode(v["$binary"]["base64"], validate=True)
    require(len(raw) == size, "invalid binary length")
    return raw


def oid(v):
    require(isinstance(v, dict) and set(v) == {"$oid"}
            and isinstance(v["$oid"], str)
            and re.fullmatch(r"[0-9a-fA-F]{24}", v["$oid"]), "invalid ObjectId")
    return v["$oid"].lower()


def check_sample(sample, anchor, max_blocks=10, expected_network=152):
    lo, hi = n64(sample["lo"]), n64(sample["hi"])
    require(2 <= lo <= hi <= anchor and hi - lo < max_blocks, "invalid sample range")
    blocks, txs = sample["blocks"], sample["txs"]
    require(len(blocks) == hi - lo + 2, "incomplete block range")
    require(len(txs) <= MAX_TX, "Tx sample exceeds safety cap")

    by_height = defaultdict(list)
    for doc in txs:
        h = n64(doc["meta"]["height"])
        require(lo <= h <= hi, "Tx outside sample range")
        by_height[h].append(doc)

    previous = None
    rows = []
    all_pass = True
    for expected, doc in zip(range(lo - 1, hi + 1), blocks):
        b, m = doc["block"], doc["meta"]
        h = n64(b["height"])
        require(h == expected and n32(b["network"]) == expected_network, "block height/network mismatch")
        bh = binary(m["hash"], 32)
        ts = n64(b["timestamp"])
        binary(b["previousBlockHash"], 32)
        binary(b["signerPublicKey"], 32)
        binary(b["beneficiaryAddress"], 24)
        n64(b["difficulty"])
        block_size = n32(b["size"])
        block_type = n32(b["type"])
        header_sizes = {33091: 376, 33347: 424}
        require(block_type in header_sizes, "unexpected sample block type")
        importance_fields = ("harvestingEligibleAccountsCount", "votingEligibleAccountsCount",
                             "totalVotingBalance", "previousImportanceBlockHash")
        if block_type == 33347:
            n64(b[importance_fields[0]])
            n32(b[importance_fields[1]])
            n64(b[importance_fields[2]])
            binary(b[importance_fields[3]], 32)
        else:
            require(not any(k in b for k in importance_fields), "unexpected importance fields")
        if previous is not None:
            require(binary(b["previousBlockHash"], 32) == previous[0], "previous block hash mismatch")
            require(ts > previous[1], "timestamp order mismatch")
        previous = (bh, ts)
        if h < lo:
            continue

        multiplier = n32(b["feeMultiplier"])
        top = {}
        children = []
        ids, hashes, top_indexes, child_indexes = set(), set(), set(), set()
        counts = Counter()
        aggregate_codes = Counter()
        child_indices_by_parent = defaultdict(set)
        cosignature_count = 0
        fee = 0
        sizes_by_index = {}
        for tx in by_height[h]:
            meta, t = tx["meta"], tx["transaction"]
            identity = oid(tx["_id"])
            require(identity not in ids, "duplicate Tx ObjectId")
            ids.add(identity)
            code = n32(t["type"])
            idx = n32(meta["index"])
            require(n32(t["network"]) == expected_network, "Tx network mismatch")
            binary(t["signerPublicKey"], 32)
            if "aggregateId" in meta:
                parent = oid(meta["aggregateId"])
                require("hash" not in meta and "size" not in t and "maxFee" not in t,
                        "unexpected embedded structure")
                require((parent, idx) not in child_indexes, "duplicate embedded index")
                child_indexes.add((parent, idx))
                child_indices_by_parent[parent].add(idx)
                children.append((parent, binary(meta["aggregateHash"], 32)))
                counts["embedded"] += 1
            else:
                require("aggregateHash" not in meta, "unexpected top-level structure")
                th = binary(meta["hash"], 32)
                require(th not in hashes and idx not in top_indexes, "duplicate top-level hash/index")
                hashes.add(th)
                top_indexes.add(idx)
                top[identity] = (code, th)
                counts["aggregate" if code in AGGREGATE_TYPES else "standalone"] += 1
                if code in AGGREGATE_TYPES:
                    aggregate_codes[code] += 1
                size = n32(t["size"])
                n64(t["maxFee"])
                require(size > 0, "invalid Tx size")
                sizes_by_index[idx] = size
                fee += size * multiplier
                cosignatures = t.get("cosignatures", [])
                require(isinstance(cosignatures, list), "invalid cosignature array")
                for cosig in cosignatures:
                    binary(cosig["signerPublicKey"], 32)
                    cosignature_count += 1

        for parent, aggregate_hash in children:
            require(parent in top, "embedded parent missing")
            require(top[parent][0] in AGGREGATE_TYPES and top[parent][1] == aggregate_hash,
                    "embedded parent type/hash mismatch")
        s, a, e = (counts[k] for k in ("standalone", "aggregate", "embedded"))
        sizes = [sizes_by_index[i] for i in sorted(sizes_by_index)]
        padding = sum((-size) % 8 for size in sizes[:-1])
        calculated_size = header_sizes[block_type] + sum(sizes) + padding
        checks = {
            "blockSizeMatch": block_size == calculated_size,
            "topLevelCountMatch": s + a == n32(m["transactionsCount"]),
            "totalCountMatch": s + a + e == n32(m["totalTransactionsCount"]),
            "feeMatch": fee == n64(m["totalFee"]),
        }
        all_pass = all_pass and all(checks.values())
        rows.append({"height": str(h), "blockType": block_type,
            "standalone": s, "aggregate": a, "embedded": e,
            "aggregateTypeCounts": dict(aggregate_codes),
            "cosignatureCount": cosignature_count,
            "topLevelIndexZeroBasedContiguous": top_indexes == set(range(s + a)),
            "embeddedIndexZeroBasedContiguous": all(
                indices == set(range(len(indices))) for indices in child_indices_by_parent.values()),
            "aggregateParentsWithoutEmbedded": sum(
                code in AGGREGATE_TYPES and parent not in child_indices_by_parent
                for parent, (code, _) in top.items()),
            "topLevel": s + a, "operations": s + e, "documents": s + a + e,
            "metaTransactionsCount": n32(m["transactionsCount"]),
            "metaTotalTransactionsCount": n32(m["totalTransactionsCount"]),
            "blockSize": block_size, "calculatedBlockSize": calculated_size,
            "headerSize": header_sizes[block_type], "topLevelTxSizeSum": sum(sizes),
            "interTxPaddingBytes": padding,
            "importanceFieldsMatch": True, "genericBinarySubtypeMatch": True,
            "calculatedFee": str(fee), "metaTotalFee": str(n64(m["totalFee"])),
            **checks})
    return {"range": [str(lo), str(hi)], "rows": rows, "candidateChecksPass": all_pass}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--network", choices=["mainnet", "testnet"], default="testnet")
    p.add_argument("--rest-port", type=int, required=True)
    connection = p.add_mutually_exclusive_group(required=True)
    connection.add_argument("--mongo-container")
    connection.add_argument("--mongo-port", type=int, choices=[27017, 27018])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--aggregate-samples", action="store_true")
    mode.add_argument("--bonded-sample", action="store_true",
                      help="Mainnet only: inspect one Bonded candidate from at most 30 type-index rows")
    mode.add_argument("--padding-sample", action="store_true")
    mode.add_argument("--range-100", action="store_true")
    mode.add_argument("--range-500", action="store_true",
                      help="Fixed network-specific 500-height sample including known aggregates")
    mode.add_argument("--range-2000", action="store_true",
                      help="Fixed network-specific 2000-height sample containing the 500-height sample")
    mode.add_argument("--live-delta", nargs=2, metavar=("PREVIOUS_HEIGHT", "FINGERPRINT"),
                      help="Verify actual finalized delta of at most 100 heights")
    mode.add_argument("--split-check", action="store_true",
                      help="Fixed network-specific nonempty 100-height split comparison with simulated caps")
    mode.add_argument("--height-range", nargs=2, type=int, metavar=("LO", "HI"),
                      help="Bounded confirmed range, at most 100 heights")
    args = p.parse_args()
    require(1 <= args.rest_port <= 65535, "invalid REST port")
    mainnet = args.network == "mainnet"
    expected_network = 104 if mainnet else 152
    sample_hi = 5991920 if mainnet else 3930480
    require(not args.bonded_sample or mainnet, "bonded sample mode is Mainnet only")
    if mainnet:
        require(args.rest_port == 53000 and args.mongo_port == 27017,
                "Mainnet requires confirmed direct loopback ports")
        require(not args.range_100, "fixed range-100 mode is Testnet only")
    elif args.mongo_port is not None:
        require(args.mongo_port == 27018, "Testnet requires confirmed MongoDB port")
    if args.mongo_container is not None:
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.mongo_container), "invalid container")
    range_mode = args.range_100 or args.range_500 or args.range_2000 or args.split_check or args.live_delta is not None or args.height_range is not None
    max_blocks = 2000 if args.range_2000 else 500 if args.range_500 else 100
    fixed_range = ((3926451, 3926550) if args.split_check else
                   (3926001, 3928000) if args.range_2000 else
                   (3926301, 3926800) if args.range_500 else (3930175, 3930274))
    if mainnet and args.range_500:
        fixed_range = (5991441, 5991940)
    elif mainnet and args.range_2000:
        fixed_range = (5989941, 5991940)
    elif mainnet and args.split_check:
        fixed_range = (5991741, 5991840)
    lo, hi = args.height_range or fixed_range
    require(2 <= lo <= hi <= 2**63 - 1 and hi - lo < max_blocks, "invalid bounded range")
    start = time.monotonic()
    connection_args = (["--mongo-container", args.mongo_container] if args.mongo_container
                       else ["--mongo-port", str(args.mongo_port)])
    identity_args = ["--network", args.network]
    if args.live_delta is not None:
        previous_height = uint(args.live_delta[0], 2**63 - 1, "invalid previous height")
        previous_fingerprint = args.live_delta[1].lower()
        require(previous_height >= 1 and re.fullmatch(r"[0-9a-f]{64}", previous_fingerprint),
                "invalid checkpoint")
        identity_args += ["--fingerprints", "--checkpoint-height", str(previous_height)]
    identity = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("inspect_chain_identity.py")),
         "--rest-port", str(args.rest_port)] + connection_args + identity_args,
        capture_output=True, text=True, timeout=120)
    require(identity.returncode == 0, "chain identity recheck failed")
    anchor = json.loads(identity.stdout)
    require(anchor["result"] == "pass" and anchor["networkIdentifier"] == expected_network,
            "chain identity recheck failed")
    h = uint(anchor["finalizedHeight"], 2**63 - 1, "invalid finalized height")
    if args.live_delta is not None:
        require(anchor["checkpointHeight"] == str(previous_height)
                and anchor["checkpointFingerprint"] == previous_fingerprint,
                "previous checkpoint mismatch")
        require(h >= previous_height, "finalized height regressed")
        delta = h - previous_height
        if delta == 0:
            require(anchor["anchorFingerprint"] == previous_fingerprint, "empty checkpoint mismatch")
            print(json.dumps({"previousHeight": str(previous_height), "finalizedHeight": str(h),
                "blocks": 0, "rangeQueries": 0, "checkpointFingerprint": previous_fingerprint,
                "simulated": False, "result": "pass", "status": "empty_delta"}, indent=2))
            return 0
        if delta > 100:
            print(json.dumps({"previousHeight": str(previous_height), "finalizedHeight": str(h),
                "pendingBlocks": delta, "rangeQueries": 0,
                "result": "deferred", "reason": "delta exceeds diagnostic cap"}, indent=2))
            return 1
        lo, hi = previous_height + 1, h
    require(h >= (hi if range_mode else sample_hi), "sample is above current finalized boundary")
    identity_seconds = time.monotonic() - start
    prefix = ["docker", "exec", args.mongo_container] if args.mongo_container else []
    mongo_port = 27017 if args.mongo_container else args.mongo_port
    query_start = time.monotonic()
    result = subprocess.run(
        prefix + ["mongosh", "--norc", "--quiet",
         f"mongodb://127.0.0.1:{mongo_port}/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000",
         "--eval", "const aggregateMode = " + json.dumps(args.aggregate_samples)
         + "; const bondedMode = " + json.dumps(args.bonded_sample)
         + "; const paddingMode = " + json.dumps(args.padding_sample)
         + "; const rangeMode = " + json.dumps(range_mode)
         + "; const splitMode = " + json.dumps(args.split_check)
         + "; const sampleParams = " + json.dumps({"lo": str(sample_hi - 9), "hi": str(sample_hi),
                                                    "prev": str(sample_hi - 10), "mainnet": mainnet})
         + "; const rangeParams = " + json.dumps({"lo": str(lo), "hi": str(hi), "prev": str(lo - 1),
                                                   "blockLimit": hi - lo + 2}) + ";\n" + JS],
        capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError(mongo_failure_reason(result))
    query_seconds = time.monotonic() - query_start
    validation_start = time.monotonic()
    raw = result.stdout.strip().splitlines()[-1]
    require(len(raw.encode("utf-8")) <= 16 * 1024 * 1024, "diagnostic output too large")
    data = json.loads(raw)
    timings = data["timings"] if range_mode else None
    mid = (lo + hi) // 2
    simulated_caps = {"whole": hi, "first": mid, "second": hi} if args.split_check else {}
    samples = {k: check_sample(v, simulated_caps.get(k, h), max_blocks if range_mode else 10, expected_network)
               for k, v in (data["samples"] if range_mode else data).items()}
    if not samples and args.bonded_sample:
        print(json.dumps({"finalizedHeight": str(h), "samples": {},
            "result": "coverage_incomplete", "reason": "no eligible Bonded candidate in 30 type-index rows"}, indent=2))
        return 1
    if not samples and args.padding_sample:
        print(json.dumps({"finalizedHeight": str(h), "samples": {},
            "result": "coverage_incomplete", "reason": "no padding candidate in 100 Tx documents"}, indent=2))
        return 1
    require(bool(samples), "no samples")
    passed = all(x["candidateChecksPass"] and all(
        row["topLevelIndexZeroBasedContiguous"] and row["embeddedIndexZeroBasedContiguous"]
        for row in x["rows"]) for x in samples.values())
    coverage = set()
    embedded = 0
    for sample in samples.values():
        for row in sample["rows"]:
            coverage.update(row["aggregateTypeCounts"])
            embedded += row["embedded"]
    coverage_complete = AGGREGATE_TYPES <= coverage and embedded > 0
    padding_covered = any(row["topLevel"] >= 2 and row["interTxPaddingBytes"] > 0
        and row["topLevelIndexZeroBasedContiguous"]
        for sample in samples.values() for row in sample["rows"])
    importance_covered = any(row["blockType"] == 33347 for x in samples.values() for row in x["rows"])
    bonded_covered = any(row["aggregateTypeCounts"].get(16961, 0) > 0 and row["embedded"] > 0
        and row["aggregateParentsWithoutEmbedded"] == 0 for x in samples.values() for row in x["rows"])
    incomplete = (args.bonded_sample and not bonded_covered) or (mainnet and not range_mode and not args.aggregate_samples and not args.bonded_sample and not args.padding_sample and not importance_covered) or (args.aggregate_samples and not coverage_complete) or (
        args.padding_sample and not padding_covered)
    status = "candidate_mismatch" if not passed else (
        "coverage_incomplete" if incomplete else "pass")
    if args.split_check:
        expected_ranges = {"whole": [str(lo), str(hi)],
                           "first": [str(lo), str(mid)],
                           "second": [str(mid + 1), str(hi)]}
        require(set(samples) == set(expected_ranges), "split sample labels mismatch")
        require(all(samples[k]["range"] == bounds for k, bounds in expected_ranges.items()),
                "split sample ranges mismatch")
        source = data["samples"]
        whole, first, second = (source[k] for k in ("whole", "first", "second"))
        whole_rows, first_rows, second_rows = (samples[k]["rows"] for k in ("whole", "first", "second"))
        def by_id(docs):
            keys = [oid(d["_id"]) for d in docs]
            require(len(set(keys)) == len(keys), "duplicate Tx ObjectId in split sample")
            return dict(zip(keys, docs))
        a, b, c = by_id(whole["txs"]), by_id(first["txs"]), by_id(second["txs"])
        checks = {
            "allProtocolChecks": passed,
            "blockProjectionMatch": whole["blocks"] == first["blocks"] + second["blocks"][1:],
            "boundaryReferenceMatch": first["blocks"][-1] == second["blocks"][0],
            "transactionProjectionMatch": not (a.keys() - (b.keys() | c.keys())) and not (b.keys() & c.keys()) and a == (b | c),
            "perHeightStatisticsMatch": whole_rows == first_rows + second_rows,
            "indexContinuityMatch": all(r["topLevelIndexZeroBasedContiguous"] and
                r["embeddedIndexZeroBasedContiguous"] for sample in samples.values() for r in sample["rows"]),
            "nonemptyBothParts": bool(b) and bool(c),
        }
        result = "pass" if all(checks.values()) else "candidate_mismatch"
        print(json.dumps({"actualFinalizedHeight": str(h), "simulated": True,
            "effectiveFinalizedCaps": simulated_caps, "ranges": expected_ranges,
            "blocks": {k: len(v["rows"]) for k, v in samples.items()},
            "txDocuments": {k: len(v["txs"]) for k, v in source.items()},
            "checks": checks, "totalSeconds": round(time.monotonic() - start, 6),
            "result": result}, indent=2))
        return 0 if result == "pass" else 1
    if range_mode:
        sample = samples["range100"]
        rows = sample["rows"]
        require(sample["range"] == [str(lo), str(hi)] and len(rows) == hi - lo + 1,
                "incomplete bounded range")
        require(all(r["topLevelIndexZeroBasedContiguous"] and r["embeddedIndexZeroBasedContiguous"] for r in rows), "index continuity mismatch")
        checkpoint = {}
        if args.live_delta is not None:
            raw_blocks = data["samples"]["range100"]["blocks"]
            chain_id = bytes.fromhex(anchor["chainId"])
            require(len(chain_id) == 32, "invalid chain ID")
            require(checkpoint_fingerprint(chain_id, lo - 1, binary(raw_blocks[0]["meta"]["hash"], 32)) == previous_fingerprint,
                    "range predecessor fingerprint mismatch")
            require(checkpoint_fingerprint(chain_id, hi, binary(raw_blocks[-1]["meta"]["hash"], 32)) == anchor["anchorFingerprint"],
                    "range end fingerprint mismatch")
            checkpoint = {"previousHeight": str(previous_height), "simulated": False,
                          "boundaryFingerprintsMatch": True, "rangeQueries": 2,
                          "checkpointFingerprint": anchor["anchorFingerprint"] if status == "pass" else None}
        summary = {k: sum(r[k] for r in rows) for k in ("standalone", "aggregate", "embedded", "topLevel", "operations", "documents", "blockSize", "interTxPaddingBytes")}
        summary["totalFee"] = str(sum(int(r["calculatedFee"]) for r in rows))
        summary["emptyBlocks"] = sum(r["topLevel"] == 0 for r in rows)
        summary["importanceBlocks"] = sum(r["blockType"] == 33347 for r in rows)
        summary["cosignatureCount"] = sum(r["cosignatureCount"] for r in rows)
        summary["maxDocumentsPerBlock"] = max(r["documents"] for r in rows)
        aggregate_counts = Counter()
        for row in rows:
            aggregate_counts.update(row["aggregateTypeCounts"])
        summary["aggregateTypeCounts"] = dict(aggregate_counts)
        def timer(v):
            return bson_number(v, "$numberInt", 2**31 - 1)
        # EJSON encodes JS integer timing/count values as $numberInt.
        measurements = [{**{k: t[k] for k in ("label", "index")}, **{k: timer(t[k]) for k in ("explainMs", "queryMs", "rows")}} for t in timings]
        print(json.dumps({"finalizedHeight": str(h), "range": sample["range"],
            "blocks": len(rows), "summary": summary, "queryMeasurements": measurements,
            **checkpoint,
            "identitySeconds": round(identity_seconds, 6), "queryProcessSeconds": round(query_seconds, 6),
            "validationSeconds": round(time.monotonic() - validation_start, 6),
            "totalSeconds": round(time.monotonic() - start, 6), "ejsonBytes": len(raw.encode("utf-8")),
            "pythonPeakRssKiB": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "childPeakRssKiB": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
            "result": status}, indent=2))
        return 0 if status == "pass" else 1
    print(json.dumps({"finalizedHeight": str(h), "samples": samples,
        "importanceSampleCovered": importance_covered,
        "aggregateTypeCoverage": sorted(coverage), "embeddedSampleCount": embedded,
        "nonzeroInterTxPaddingCovered": padding_covered,
        "result": status}, indent=2))
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError and re.fullmatch(
            r"[A-Za-z0-9 ()/,_-]{1,100}", str(exc)) else type(exc).__name__
        print(json.dumps({"result": "fail", "reason": reason}))
        raise SystemExit(1)
