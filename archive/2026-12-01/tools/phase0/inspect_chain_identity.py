#!/usr/bin/env python3
"""Phase 0: fixed read-only REST/MongoDB chain identity inspection."""

import argparse
import base64
import json
import hashlib
import re
import subprocess
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def require(condition, label):
    if not condition:
        raise ValueError(label)


def uint(value, maximum, label):
    if type(value) is int:
        n = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        n = int(value)
    else:
        raise ValueError(label)
    require(0 <= n <= maximum, label)
    return n


def hash32(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value),
            "invalid REST hash/seed")
    return bytes.fromhex(value)


def checkpoint_fingerprint(chain_id, height, block_hash):
    return hashlib.sha256(chain_id + height.to_bytes(8, "big") + block_hash).hexdigest()


def bson_number(value, kind, maximum):
    require(isinstance(value, dict) and set(value) == {kind}, "unexpected BSON numeric type")
    return uint(value[kind], maximum, "invalid BSON integer")


def bson_hash(value):
    require(isinstance(value, dict) and set(value) == {"$binary"}, "unexpected BSON hash type")
    b = base64.b64decode(value["$binary"]["base64"], validate=True)
    require(len(b) == 32, "invalid BSON hash length")
    return b


JS = r"""
const d = db.getSiblingDB("catapult");
function readOne(label, name, filter, projection, expectedIndex) {
    const q = {find: name, filter, projection, limit: 2,
        batchSize: 2, singleBatch: true, maxTimeMS: 5000};
    const e = d.runCommand({explain: q, verbosity: "queryPlanner", maxTimeMS: 5000});
    if (!e.ok || !e.queryPlanner?.winningPlan) throw Error("SNR_EXPLAIN_FAILED_" + label);
    const p = e.queryPlanner.winningPlan;
    const stages = [];
    function walk(x) {
        if (!x || typeof x !== "object") return;
        if (x.stage) stages.push(x);
        for (const v of Object.values(x)) walk(v);
    }
    walk(p.queryPlan || p);
    const scans = stages.filter(x => x.stage === "IXSCAN");
    if (scans.length !== 1 || scans[0].indexName !== expectedIndex ||
        stages.some(x => ["COLLSCAN", "SORT"].includes(x.stage)))
        throw Error("SNR_UNEXPECTED_PLAN_" + label);
    const r = d.runCommand(q);
    if (!r.ok || !r.cursor) throw Error("SNR_FIND_FAILED_" + label);
    if (r.cursor.firstBatch.length === 0) throw Error("SNR_MISSING_" + label);
    if (r.cursor.firstBatch.length !== 1) throw Error("SNR_DUPLICATE_" + label);
    return r.cursor.firstBatch[0];
}
function block(label, h) {
    return readOne(label, "blocks", {"block.height": NumberLong(h)},
        {_id: 0, "block.height": 1, "block.network": 1, "meta.hash": 1},
        "block.height_-1");
}
const result = {
    nemesis: block("NEMESIS", "1"),
    finalizedBlock: block("FINALIZED_BLOCK", anchor.height),
    finalizedRecord: readOne("FINALIZED_RECORD", "finalizedBlocks",
        {"block.finalizationEpoch": NumberInt(anchor.epoch),
         "block.finalizationPoint": NumberInt(anchor.point)},
        {_id: 0, "block.height": 1, "block.finalizationEpoch": 1,
         "block.finalizationPoint": 1, "block.hash": 1},
        "block.finalizationEpoch_-1_block.finalizationPoint_-1")
};
if (anchor.checkpointHeight !== null) {
    result.checkpoint = block("CHECKPOINT", anchor.checkpointHeight);
}
print(JSON.stringify(EJSON.serialize(result, {relaxed: false})));
"""


def mongo_failure_reason(result):
    # Never echo subprocess output. Match only fixed diagnostic categories.
    diagnostic = result.stderr + "\n" + result.stdout
    lower = diagnostic.lower()
    if "docker" in lower and "permission denied" in lower and (
        "docker.sock" in lower or "docker daemon" in lower or "docker api" in lower
    ):
        return "Docker socket permission denied"
    if "no such container" in lower:
        return "Docker container not found"
    if "is not running" in lower and "container" in lower:
        return "Docker container not running"
    for code in ("EXPLAIN_FAILED", "UNEXPECTED_PLAN", "FIND_FAILED", "MISSING", "DUPLICATE"):
        for label in ("NEMESIS", "FINALIZED_BLOCK", "FINALIZED_RECORD", "CHECKPOINT"):
            marker = "SNR_" + code + "_" + label
            if re.search(r"\b" + marker + r"\b", diagnostic):
                return marker
    if "mongoserverselectionerror" in lower or "econnrefused" in lower:
        return "MongoDB connection failed"
    return "MongoDB query failed (unclassified)"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", choices=["testnet", "mainnet"], default="testnet")
    parser.add_argument("--rest-port", type=int, required=True)
    connection = parser.add_mutually_exclusive_group(required=True)
    connection.add_argument("--mongo-container")
    connection.add_argument("--mongo-port", type=int, choices=[27017, 27018])
    parser.add_argument("--fingerprints", action="store_true")
    parser.add_argument("--checkpoint-height", type=int)
    args = parser.parse_args()
    require(1 <= args.rest_port <= 65535, "invalid REST port")
    expected_network = 104 if args.network == "mainnet" else 152
    if args.network == "mainnet":
        require(args.rest_port == 53000 and args.mongo_port == 27017,
                "Mainnet requires confirmed direct loopback ports")
    elif args.mongo_port is not None:
        require(args.mongo_port == 27018, "Testnet requires confirmed MongoDB port")
    if args.mongo_container is not None:
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.mongo_container),
                "invalid container name")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    base = f"http://127.0.0.1:{args.rest_port}"

    def get(path):
        with opener.open(base + path, timeout=15) as response:
            data = response.read(4194305)
        require(len(data) <= 4194304, "REST response too large")
        return json.loads(data)

    chain = get("/chain/info")
    node = get("/node/info")
    network = get("/network/properties")["network"]
    net = uint(node["networkIdentifier"], 255, "invalid network")
    require(net == expected_network and network["identifier"] == args.network,
            "unexpected network")
    seed = hash32(node["networkGenerationHashSeed"])
    require(seed == hash32(network["generationHashSeed"]), "REST seed mismatch")

    final = chain["latestFinalizedBlock"]
    height = uint(final["height"], 2**63 - 1, "invalid finalized height")
    tip = uint(chain["height"], 2**63 - 1, "invalid chain height")
    require(1 <= height <= tip, "invalid finalization boundary")
    epoch = uint(final["finalizationEpoch"], 2**31 - 1, "invalid epoch")
    point = uint(final["finalizationPoint"], 2**31 - 1, "invalid point")
    final_hash = hash32(final["hash"])

    def rest_block(h):
        doc = get(f"/blocks/{h}")
        require(uint(doc["block"]["height"], 2**63 - 1, "REST block height") == h,
                "REST block height mismatch")
        require(uint(doc["block"]["network"], 255, "REST block network") == net,
                "REST block network mismatch")
        return hash32(doc["meta"]["hash"])

    nemesis_hash = rest_block(1)
    require(rest_block(height) == final_hash, "REST finalized hash mismatch")
    checkpoint_hash = None
    if args.checkpoint_height is not None:
        require(args.fingerprints, "checkpoint requires fingerprints")
        require(1 <= args.checkpoint_height <= height, "checkpoint above finalized height")
        checkpoint_hash = rest_block(args.checkpoint_height)
    anchor = json.dumps({"height": str(height), "epoch": epoch, "point": point,
                         "checkpointHeight": str(args.checkpoint_height) if checkpoint_hash is not None else None})
    prefix = ["docker", "exec", args.mongo_container] if args.mongo_container else []
    mongo_port = 27017 if args.mongo_container else args.mongo_port
    result = subprocess.run(
        prefix + ["mongosh", "--norc", "--quiet",
         f"mongodb://127.0.0.1:{mongo_port}/?directConnection=true&serverSelectionTimeoutMS=5000&connectTimeoutMS=5000&socketTimeoutMS=10000",
         "--eval", "const anchor = " + anchor + ";\n" + JS],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise ValueError(mongo_failure_reason(result))
    data = json.loads(result.stdout.strip().splitlines()[-1])

    for label, h, expected_hash in (
        ("nemesis", 1, nemesis_hash), ("finalizedBlock", height, final_hash)
    ):
        doc = data[label]
        require(bson_number(doc["block"]["height"], "$numberLong", 2**63 - 1) == h,
                label + " height mismatch")
        require(bson_number(doc["block"]["network"], "$numberInt", 255) == net,
                label + " network mismatch")
        require(bson_hash(doc["meta"]["hash"]) == expected_hash, label + " hash mismatch")

    record = data["finalizedRecord"]["block"]
    require(bson_number(record["height"], "$numberLong", 2**63 - 1) == height,
            "finalized record height mismatch")
    require(bson_number(record["finalizationEpoch"], "$numberInt", 2**31 - 1) == epoch,
            "finalized record epoch mismatch")
    require(bson_number(record["finalizationPoint"], "$numberInt", 2**31 - 1) == point,
            "finalized record point mismatch")
    require(bson_hash(record["hash"]) == final_hash, "finalized record hash mismatch")

    output = {
        "networkIdentifier": net,
        "generationHashSeedMatch": True,
        "nemesisBlockMatch": True,
        "finalizedHeight": str(height),
        "finalizationEpoch": epoch,
        "finalizationPoint": point,
        "restFinalizedHashMatch": True,
        "mongoFinalizedBlockMatch": True,
        "mongoFinalizedRecordMatch": True,
        "hashLengthBytes": 32,
        "result": "pass"
    }
    if args.fingerprints:
        chain_id = hashlib.sha256(bytes([net]) + seed + nemesis_hash).digest()
        output["chainId"] = chain_id.hex()
        output["anchorFingerprint"] = checkpoint_fingerprint(chain_id, height, final_hash)
        if checkpoint_hash is not None:
            doc = data["checkpoint"]
            require(bson_number(doc["block"]["height"], "$numberLong", 2**63 - 1) == args.checkpoint_height,
                    "checkpoint height mismatch")
            require(bson_number(doc["block"]["network"], "$numberInt", 255) == net,
                    "checkpoint network mismatch")
            require(bson_hash(doc["meta"]["hash"]) == checkpoint_hash, "checkpoint hash mismatch")
            output["checkpointHeight"] = str(args.checkpoint_height)
            output["checkpointFingerprint"] = checkpoint_fingerprint(chain_id, args.checkpoint_height, checkpoint_hash)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError) as exc:
        # Do not expose raw documents, subprocess output, or connection details.
        if type(exc) is ValueError and len(exc.args) == 1 and isinstance(exc.args[0], str) and re.fullmatch(r"[A-Za-z0-9 ()/,_-]{1,100}", exc.args[0]):
            print(json.dumps({"result": "fail", "reason": exc.args[0]}))
        else:
            print(json.dumps({"result": "fail", "reason": type(exc).__name__}))
        raise SystemExit(1)
