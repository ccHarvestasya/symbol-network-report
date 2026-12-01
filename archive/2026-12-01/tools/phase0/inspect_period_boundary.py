#!/usr/bin/env python3
"""Phase 0: indexed period boundary inspection."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.request
from zoneinfo import ZoneInfo

from inspect_chain_identity import (
    NoRedirect, require, uint, hash32, bson_number, bson_hash,
)

UTC = timezone.utc
JST = ZoneInfo("Asia/Tokyo")
UNIX = datetime(1970, 1, 1, tzinfo=UTC)

JS = r"""
const d = db.getSiblingDB("catapult");
function one(label, name, filter, sort, projection, index) {
    const q = {find: name, filter, sort, projection, limit: 1,
        batchSize: 1, singleBatch: true, maxTimeMS: 5000};
    const e = d.runCommand({explain: q, verbosity: "queryPlanner", maxTimeMS: 5000});
    if (!e.ok || !e.queryPlanner?.winningPlan) throw Error("SNR_EXPLAIN_" + label);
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
        throw Error("SNR_PLAN_" + label);
    const r = d.runCommand(q);
    if (!r.ok || !r.cursor || r.cursor.firstBatch.length > 1)
        throw Error("SNR_FIND_" + label);
    return r.cursor.firstBatch[0] || null;
}
const projection = {_id: 0, "block.height": 1, "block.timestamp": 1,
    "block.network": 1, "block.previousBlockHash": 1, "meta.hash": 1};
function boundary(label, timestamp, after) {
    const filter = {"block.timestamp": after ? {$gte: NumberLong(timestamp)}
        : {$lt: NumberLong(timestamp)}};
    return one(label, "blocks", filter, {"block.timestamp": after ? 1 : -1},
        projection, "block.timestamp_-1");
}
const fprojection = {_id: 0, "block.height": 1, "block.finalizationEpoch": 1,
    "block.finalizationPoint": 1};
function history(label, direction) {
    return one(label, "finalizedBlocks", {},
        {"block.finalizationEpoch": direction, "block.finalizationPoint": direction},
        fprojection, "block.finalizationEpoch_-1_block.finalizationPoint_-1");
}
const out = {
    beforeStart: boundary("BEFORE_START", params.start, false),
    first: boundary("FIRST", params.start, true),
    last: boundary("LAST", params.end, false),
    afterEnd: boundary("AFTER_END", params.end, true),
    oldestFinalization: history("OLDEST_FINALIZATION", 1),
    latestFinalization: history("LATEST_FINALIZATION", -1)
};
print(JSON.stringify(EJSON.serialize(out, {relaxed: false})));
"""


def n64(value):
    return bson_number(value, "$numberLong", 2**63 - 1)


def n32(value):
    return bson_number(value, "$numberInt", 2**31 - 1)


def unix_ms(dt):
    delta = dt.astimezone(UTC) - UNIX
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--network", choices=["mainnet", "testnet"], default="testnet")
    p.add_argument("--rest-port", type=int, required=True)
    connection = p.add_mutually_exclusive_group(required=True)
    connection.add_argument("--mongo-container")
    connection.add_argument("--mongo-port", type=int, choices=[27017, 27018])
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--week-start", type=date.fromisoformat)
    mode.add_argument("--start", type=datetime.fromisoformat)
    p.add_argument("--end", type=datetime.fromisoformat)
    p.add_argument("--simulate-finalized-cap", type=int,
                   help="Only lower the actual finalized height for a diagnostic test")
    args = p.parse_args()
    require(1 <= args.rest_port <= 65535, "invalid REST port")
    expected_network = 104 if args.network == "mainnet" else 152
    if args.network == "mainnet":
        require(args.rest_port == 53000 and args.mongo_port == 27017,
                "Mainnet requires confirmed direct loopback ports")
    elif args.mongo_port is not None:
        require(args.mongo_port == 27018, "Testnet requires confirmed MongoDB port")
    if args.mongo_container is not None:
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.mongo_container), "invalid container")
    connection_args = (["--mongo-container", args.mongo_container] if args.mongo_container
                       else ["--mongo-port", str(args.mongo_port)])
    if args.week_start is not None:
        require(args.end is None, "week start cannot use end")
        require(args.week_start.weekday() == 6, "week start must be Sunday")
        start = datetime.combine(args.week_start, time.min, JST)
        end = start + timedelta(days=7)
    else:
        require(args.end is not None, "end required")
        require(args.start.utcoffset() is not None and args.end.utcoffset() is not None,
                "timezone offset required")
        require(args.start.microsecond % 1000 == 0 and args.end.microsecond % 1000 == 0,
                "millisecond precision required")
        start, end = args.start.astimezone(JST), args.end.astimezone(JST)
    require(start < end, "invalid period")
    if end > datetime.now(JST):
        print(json.dumps({"result": "deferred", "reason": "period has not ended"}))
        return 1
    identity = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("inspect_chain_identity.py")),
         "--network", args.network, "--rest-port", str(args.rest_port)] + connection_args,
        capture_output=True, text=True, timeout=120)
    require(identity.returncode == 0, "chain identity recheck failed")
    anchor = json.loads(identity.stdout)
    require(anchor["result"] == "pass" and anchor["networkIdentifier"] == expected_network,
            "chain identity recheck failed")
    actual_finalized = uint(anchor["finalizedHeight"], 2**63 - 1, "invalid finalized height")
    finalized = actual_finalized
    if args.simulate_finalized_cap is not None:
        require(1 <= args.simulate_finalized_cap <= actual_finalized, "invalid simulated cap")
        finalized = args.simulate_finalized_cap

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    base = f"http://127.0.0.1:{args.rest_port}"

    def get(path):
        with opener.open(base + path, timeout=15) as response:
            data = response.read(4194305)
        require(len(data) <= 4194304, "REST response too large")
        return json.loads(data)

    network = get("/network/properties")["network"]
    require(network["identifier"] == args.network, "unexpected network")
    raw = network["epochAdjustment"]
    require(isinstance(raw, str) and re.fullmatch(r"[0-9]{1,12}s", raw),
            "unsupported epochAdjustment")
    epoch_ms = int(raw[:-1]) * 1000
    start_ms = unix_ms(start) - epoch_ms
    end_ms = unix_ms(end) - epoch_ms
    require(0 <= start_ms < end_ms <= 2**63 - 1, "invalid timestamp range")
    params = json.dumps({"start": str(start_ms), "end": str(end_ms)})
    prefix = ["docker", "exec", args.mongo_container] if args.mongo_container else []
    mongo_port = 27017 if args.mongo_container else args.mongo_port
    result = subprocess.run(
        prefix + ["mongosh", "--norc", "--quiet",
         f"mongodb://127.0.0.1:{mongo_port}/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000",
         "--eval", "const params = " + params + ";\n" + JS],
        capture_output=True, text=True, timeout=60)
    if result.returncode:
        match = re.search(r"\bSNR_(?:EXPLAIN|PLAN|FIND)_(?:BEFORE_START|FIRST|LAST|AFTER_END|OLDEST_FINALIZATION|LATEST_FINALIZATION)\b",
                          result.stderr)
        raise ValueError(match.group(0) if match else "MongoDB boundary query failed")
    data = json.loads(result.stdout.strip().splitlines()[-1])
    names = ("beforeStart", "first", "last", "afterEnd")
    if any(data[k] is None for k in names):
        print(json.dumps({"result": "coverage_incomplete",
            "missingBoundaries": [k for k in names if data[k] is None],
            "finalizedHeight": str(finalized)}, indent=2))
        return 1

    def parse(doc):
        b = doc["block"]
        require(n32(b["network"]) == expected_network, "MongoDB network mismatch")
        return {"height": n64(b["height"]), "timestamp": n64(b["timestamp"]),
                "hash": bson_hash(doc["meta"]["hash"]),
                "previous": bson_hash(b["previousBlockHash"])}

    records = {k: parse(data[k]) for k in names}
    before, first, last, after = (records[k] for k in names)
    require(before["timestamp"] < start_ms <= first["timestamp"], "start bracket mismatch")
    require(last["timestamp"] < end_ms <= after["timestamp"], "end bracket mismatch")
    for a, b in ((before, first), (last, after)):
        require(a["height"] + 1 == b["height"] and a["timestamp"] < b["timestamp"]
                and a["hash"] == b["previous"], "boundary adjacency mismatch")
    empty = first["height"] > last["height"]
    if empty:
        require(first == after and before == last, "empty boundary mismatch")
    else:
        require(start_ms <= first["timestamp"] <= last["timestamp"] < end_ms,
                "period timestamp mismatch")
        require(first["height"] <= last["height"], "period height mismatch")

    if any(r["height"] > finalized for r in records.values()):
        print(json.dumps({"result": "deferred", "reason": "boundary not finalized",
            "finalizedHeight": str(finalized), "actualFinalizedHeight": str(actual_finalized),
            "simulated": args.simulate_finalized_cap is not None}, indent=2))
        return 1

    for r in records.values():
        rest = get(f"/blocks/{r['height']}")
        b = rest["block"]
        require(uint(b["height"], 2**63 - 1, "REST height") == r["height"]
                and uint(b["timestamp"], 2**63 - 1, "REST timestamp") == r["timestamp"]
                and uint(b["network"], 255, "REST network") == expected_network
                and hash32(rest["meta"]["hash"]) == r["hash"]
                and hash32(b["previousBlockHash"]) == r["previous"],
                "REST MongoDB boundary mismatch")

    def summary(r):
        return {"height": str(r["height"]), "symbolTimestampMs": str(r["timestamp"]),
                "utc": (UNIX + timedelta(milliseconds=r["timestamp"] + epoch_ms)).isoformat()}

    def history(doc):
        if doc is None:
            return None
        b = doc["block"]
        return {"height": str(n64(b["height"])), "epoch": n32(b["finalizationEpoch"]),
                "point": n32(b["finalizationPoint"])}

    print(json.dumps({
        "periodJst": [start.isoformat(), end.isoformat()],
        "periodUtc": [start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()],
        "epochAdjustmentSeconds": epoch_ms // 1000,
        "symbolTimestampRangeMs": [str(start_ms), str(end_ms)],
        "boundaries": {k: summary(v) for k, v in records.items()},
        "resolvedHeightRange": None if empty else [str(first["height"]), str(last["height"])],
        "expectedBlockCount": 0 if empty else last["height"] - first["height"] + 1,
        "finalizedHeight": str(finalized),
        "actualFinalizedHeight": str(actual_finalized),
        "simulated": args.simulate_finalized_cap is not None,
        "boundaryRestMatch": True, "boundaryAdjacencyMatch": True,
        "oldestObservedFinalization": history(data["oldestFinalization"]),
        "latestObservedFinalization": history(data["latestFinalization"]),
        "result": "pass"
    }, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, IndexError, OSError, OverflowError,
            subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError and re.fullmatch(
            r"[A-Za-z0-9 ()/,_-]{1,100}", str(exc)) else type(exc).__name__
        print(json.dumps({"result": "fail", "reason": reason}))
        raise SystemExit(1)
