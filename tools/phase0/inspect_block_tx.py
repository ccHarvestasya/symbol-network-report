#!/usr/bin/env python3
"""Phase 0 Testnet: bounded block/transaction count and fee reconciliation."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys

from inspect_chain_identity import (
    require, uint, bson_number, bson_hash, mongo_failure_reason,
)

MAX_TX = 1000
AGGREGATE_TYPES = {16705, 16961}  # provisional protocol codes
JS = r"""
const d = db.getSiblingDB("catapult");
function read(label, name, filter, sort, projection, limit, index) {
    const q = {find: name, filter, sort, projection, limit,
        batchSize: limit, singleBatch: true, maxTimeMS: 5000};
    const e = d.runCommand({explain: q, verbosity: "queryPlanner", maxTimeMS: 5000});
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
    const r = d.runCommand(q);
    if (!r.ok || !r.cursor) throw Error("SNR_FIND_FAILED_" + label);
    return r.cursor.firstBatch;
}
const blockProjection = {_id: 0, "block.height": 1, "block.timestamp": 1,
    "block.network": 1, "block.type": 1, "block.difficulty": 1,
    "block.feeMultiplier": 1, "block.size": 1, "block.previousBlockHash": 1,
    "block.signerPublicKey": 1, "block.beneficiaryAddress": 1,
    "meta.hash": 1, "meta.transactionsCount": 1,
    "meta.totalTransactionsCount": 1, "meta.totalFee": 1};
const txProjection = {"meta.height": 1, "meta.index": 1, "meta.hash": 1,
    "meta.aggregateId": 1, "meta.aggregateHash": 1, "transaction.type": 1,
    "transaction.network": 1, "transaction.size": 1, "transaction.maxFee": 1,
    "transaction.signerPublicKey": 1, "transaction.cosignatures.signerPublicKey": 1};
const fixedLo = NumberLong("3930471"), fixedHi = NumberLong("3930480");
const latest = read("LATEST_TX", "transactions",
    {"meta.height": {$lte: fixedHi}}, {"meta.height": -1},
    {_id: 0, "meta.height": 1}, 1, "meta.height_-1");
if (latest.length !== 1) throw Error("SNR_NO_TX_SAMPLE");
function sample(lo, hi, prev) {
    const blocks = read("BLOCK_RANGE", "blocks",
        {"block.height": {$gte: prev, $lte: hi}},
        {"block.height": 1}, blockProjection, 12, "block.height_-1");
    const txs = read("TX_RANGE", "transactions",
        {"meta.height": {$gte: lo, $lte: hi}},
        {"meta.height": 1}, txProjection, 1001, "meta.height_-1");
    return {lo, hi, blocks, txs};
}
const h = latest[0].meta.height;
if (h.toString() === "1" || BigInt(h.toString()) < 2n)
    throw Error("SNR_INVALID_SAMPLE_HEIGHT");
const prev = NumberLong((BigInt(h.toString()) - 1n).toString());
const result = {
    emptyCandidate: sample(fixedLo, fixedHi, NumberLong("3930470")),
    txCandidate: sample(h, h, prev)
};
print(JSON.stringify(EJSON.serialize(result, {relaxed: false})));
"""


def n32(v):
    return bson_number(v, "$numberInt", 2**31 - 1)


def n64(v):
    return bson_number(v, "$numberLong", 2**63 - 1)


def binary(v, size):
    import base64
    require(isinstance(v, dict) and set(v) == {"$binary"}, "invalid binary type")
    raw = base64.b64decode(v["$binary"]["base64"], validate=True)
    require(len(raw) == size, "invalid binary length")
    return raw


def oid(v):
    require(isinstance(v, dict) and set(v) == {"$oid"}
            and isinstance(v["$oid"], str)
            and re.fullmatch(r"[0-9a-fA-F]{24}", v["$oid"]), "invalid ObjectId")
    return v["$oid"].lower()


def check_sample(sample, anchor):
    lo, hi = n64(sample["lo"]), n64(sample["hi"])
    require(2 <= lo <= hi <= anchor and hi - lo <= 9, "invalid sample range")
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
        require(h == expected and n32(b["network"]) == 152, "block height/network mismatch")
        bh = bson_hash(m["hash"])
        ts = n64(b["timestamp"])
        bson_hash(b["previousBlockHash"])
        binary(b["signerPublicKey"], 32)
        binary(b["beneficiaryAddress"], 24)
        n64(b["difficulty"])
        n32(b["size"])
        block_type = n32(b["type"])
        if previous is not None:
            require(bson_hash(b["previousBlockHash"]) == previous[0], "previous block hash mismatch")
            require(ts > previous[1], "timestamp order mismatch")
        previous = (bh, ts)
        if h < lo:
            continue

        multiplier = n32(b["feeMultiplier"])
        top = {}
        children = []
        ids, hashes, top_indexes, child_indexes = set(), set(), set(), set()
        counts = Counter()
        fee = 0
        for tx in by_height[h]:
            meta, t = tx["meta"], tx["transaction"]
            identity = oid(tx["_id"])
            require(identity not in ids, "duplicate Tx ObjectId")
            ids.add(identity)
            code = n32(t["type"])
            idx = n32(meta["index"])
            require(n32(t["network"]) == 152, "Tx network mismatch")
            binary(t["signerPublicKey"], 32)
            if "aggregateId" in meta:
                parent = oid(meta["aggregateId"])
                require("hash" not in meta and "size" not in t and "maxFee" not in t,
                        "unexpected embedded structure")
                require((parent, idx) not in child_indexes, "duplicate embedded index")
                child_indexes.add((parent, idx))
                children.append((parent, bson_hash(meta["aggregateHash"])))
                counts["embedded"] += 1
            else:
                require("aggregateHash" not in meta, "unexpected top-level structure")
                th = bson_hash(meta["hash"])
                require(th not in hashes and idx not in top_indexes, "duplicate top-level hash/index")
                hashes.add(th)
                top_indexes.add(idx)
                top[identity] = (code, th)
                counts["aggregate" if code in AGGREGATE_TYPES else "standalone"] += 1
                size = n32(t["size"])
                n64(t["maxFee"])
                fee += size * multiplier
                for cosig in t.get("cosignatures", []):
                    binary(cosig["signerPublicKey"], 32)

        for parent, aggregate_hash in children:
            require(parent in top, "embedded parent missing")
            require(top[parent][0] in AGGREGATE_TYPES and top[parent][1] == aggregate_hash,
                    "embedded parent type/hash mismatch")
        s, a, e = (counts[k] for k in ("standalone", "aggregate", "embedded"))
        checks = {
            "topLevelCountMatch": s + a == n32(m["transactionsCount"]),
            "totalCountMatch": s + a + e == n32(m["totalTransactionsCount"]),
            "feeMatch": fee == n64(m["totalFee"]),
        }
        all_pass = all_pass and all(checks.values())
        rows.append({"height": str(h), "blockType": block_type,
            "standalone": s, "aggregate": a, "embedded": e,
            "topLevel": s + a, "operations": s + e, "documents": s + a + e,
            "metaTransactionsCount": n32(m["transactionsCount"]),
            "metaTotalTransactionsCount": n32(m["totalTransactionsCount"]),
            "calculatedFee": str(fee), "metaTotalFee": str(n64(m["totalFee"])),
            **checks})
    return {"range": [str(lo), str(hi)], "rows": rows, "candidateChecksPass": all_pass}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rest-port", type=int, required=True)
    p.add_argument("--mongo-container", required=True)
    args = p.parse_args()
    require(1 <= args.rest_port <= 65535, "invalid REST port")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.mongo_container), "invalid container")
    identity = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("inspect_chain_identity.py")),
         "--rest-port", str(args.rest_port), "--mongo-container", args.mongo_container],
        capture_output=True, text=True, timeout=120)
    require(identity.returncode == 0, "chain identity recheck failed")
    anchor = json.loads(identity.stdout)
    require(anchor["result"] == "pass" and anchor["networkIdentifier"] == 152,
            "chain identity recheck failed")
    h = uint(anchor["finalizedHeight"], 2**63 - 1, "invalid finalized height")
    require(h >= 3930480, "sample is above current finalized boundary")
    result = subprocess.run(
        ["docker", "exec", args.mongo_container, "mongosh", "--norc", "--quiet",
         "mongodb://127.0.0.1:27017/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000",
         "--eval", JS], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError(mongo_failure_reason(result))
    data = json.loads(result.stdout.strip().splitlines()[-1])
    samples = {k: check_sample(data[k], h) for k in ("emptyCandidate", "txCandidate")}
    passed = all(x["candidateChecksPass"] for x in samples.values())
    print(json.dumps({"finalizedHeight": str(h), "samples": samples,
        "result": "pass" if passed else "candidate_mismatch"}, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError and re.fullmatch(
            r"[A-Za-z0-9 ()/,_-]{1,100}", str(exc)) else type(exc).__name__
        print(json.dumps({"result": "fail", "reason": reason}))
        raise SystemExit(1)
