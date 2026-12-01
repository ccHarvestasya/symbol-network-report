#!/usr/bin/env python3
"""Phase 0: bounded NodeWatch observations, without exporting node records."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
import hashlib
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

BASE = "https://nodewatch.symbol.tools"
MAX_BYTES = 16 * 1024 * 1024
REQUIRED = ("mainPublicKey", "endpoint", "name", "version",
            "height", "finalizedHeight", "balance")
FIELDS = REQUIRED + ("nodePublicKey", "roles", "finalizedEpoch",
    "finalizedPoint", "finalizedHash", "isHealthy", "isSslEnabled",
    "restVersion", "geoLocation", "networkIdentifier", "lastSeen",
    "lastUpdated", "timestamp")
KEY_RE = re.compile(r"[0-9a-fA-F]{64}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def now():
    return datetime.now(timezone.utc).isoformat()


def kind(value):
    if value is None:
        return "null"
    return {bool: "boolean", int: "integer", float: "number",
            str: "string", list: "array", dict: "object"}.get(type(value), "other")


def key(value):
    return value.upper() if isinstance(value, str) and KEY_RE.fullmatch(value) else None


def positive(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def get(opener, path):
    started = now()
    try:
        with opener.open(BASE + path, timeout=15) as response:
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                return {"status": "response_too_large", "startedAt": started}, None
            meta = {"status": "ok", "startedAt": started, "receivedAt": now(),
                    "httpStatus": response.status, "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "httpDate": response.headers.get("Date"),
                    "lastModified": response.headers.get("Last-Modified"),
                    "age": response.headers.get("Age")}
        try:
            return meta, json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            meta["status"] = "invalid_json"
            return meta, None
    except urllib.error.HTTPError as exc:
        return {"status": "http_error", "httpStatus": exc.code, "startedAt": started}, None
    except (OSError, ValueError):
        return {"status": "request_failed", "startedAt": started}, None


def list_summary(data):
    if not isinstance(data, list):
        return {"shape": kind(data), "schemaValid": False}, None
    if any(not isinstance(row, dict) for row in data):
        return {"shape": "array", "rows": len(data), "schemaValid": False,
                "nonObjectRows": sum(not isinstance(row, dict) for row in data)}, None
    field_types = {f: Counter() for f in FIELDS}
    extras, roles, versions, rest_versions = Counter(), Counter(), Counter(), Counter()
    invalid = Counter()
    height_patterns, endpoint_by_role = Counter(), defaultdict(Counter)
    optional_issues = Counter()
    for row in data:
        h, f = row.get("height"), row.get("finalizedHeight")
        problems = []
        for name, value in (("height", h), ("finalizedHeight", f)):
            if not positive(value):
                problems.append(name + ("Zero" if type(value) is int and value == 0
                                        else "Negative" if type(value) is int and value < 0
                                        else "Invalid"))
        if positive(h) and positive(f) and f > h:
            problems.append("finalizedAboveHeight")
        if problems:
            height_patterns["+".join(problems)] += 1
        role = row.get("roles")
        role_label = str(role) if type(role) is int and 1 <= role <= 7 else "unknown"
        endpoint = row.get("endpoint")
        endpoint_kind = "missing_or_invalid"
        if isinstance(endpoint, str):
            if not endpoint:
                endpoint_kind = "empty"
            else:
                try:
                    u = urlsplit(endpoint)
                    port = u.port
                    if (u.scheme.lower() in ("http", "https") and u.hostname
                            and not u.username and not u.password
                            and not any(c.isspace() for c in endpoint)):
                        endpoint_kind = u.scheme.lower()
                    else:
                        endpoint_kind = "other_or_invalid"
                except ValueError:
                    endpoint_kind = "other_or_invalid"
        endpoint_by_role[role_label][endpoint_kind] += 1
        for field in ("isHealthy", "isSslEnabled"):
            if row.get(field) is not None and type(row[field]) is not bool:
                optional_issues[field] += 1
        for field in ("finalizedEpoch", "finalizedPoint"):
            if field in row and not positive(row[field]):
                optional_issues[field] += 1
        if row.get("finalizedHash") is not None and key(row["finalizedHash"]) is None:
            optional_issues["finalizedHash"] += 1
        if role_label == "unknown":
            optional_issues["roles"] += 1
        extras.update(set(row) - set(FIELDS))
        for f in FIELDS:
            field_types[f][kind(row[f]) if f in row else "missing"] += 1
        for f in REQUIRED:
            if f not in row:
                invalid["missing:" + f] += 1
        if key(row.get("mainPublicKey")) is None:
            invalid["mainPublicKey"] += 1
        if row.get("nodePublicKey") is not None and key(row["nodePublicKey"]) is None:
            invalid["nodePublicKey"] += 1
        for f in ("endpoint", "name", "version"):
            if not isinstance(row.get(f), str):
                invalid[f] += 1
        for f in ("height", "finalizedHeight"):
            if not positive(row.get(f)):
                invalid[f] += 1
        if positive(row.get("height")) and positive(row.get("finalizedHeight")):
            if row["finalizedHeight"] > row["height"]:
                invalid["finalizedAboveHeight"] += 1
        balance = row.get("balance")
        if type(balance) not in (int, float) or not (0 <= balance < float("inf")):
            invalid["balance"] += 1
        role = row.get("roles")
        if type(role) is int and 0 <= role <= 2**31 - 1:
            roles[str(role)] += 1
        else:
            roles["missing_or_invalid"] += 1
        for f, counts in (("version", versions), ("restVersion", rest_versions)):
            v = row.get(f)
            if isinstance(v, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,4}", v):
                counts[v] += 1
            else:
                counts["other_or_missing"] += 1
    return {"shape": "array", "rows": len(data),
            "coreFieldsValid": not invalid, "fieldIssues": dict(invalid),
            "fieldTypes": {k: dict(v) for k, v in field_types.items()},
            "additionalFields": dict(extras),
            "roles": dict(roles), "versions": dict(versions),
            "restVersions": dict(rest_versions),
            "heightIssuePatterns": dict(height_patterns),
            "endpointKindsByRole": {k: dict(v) for k, v in endpoint_by_role.items()},
            "optionalFieldIssues": dict(optional_issues),
            "identity": identity_summary(data)}, data


def identity_summary(rows):
    main, node, endpoints = Counter(), Counter(), Counter()
    main_to_node, node_to_main, node_to_endpoint, main_to_endpoint = (
        defaultdict(set) for _ in range(4))
    for r in rows:
        m, n = key(r.get("mainPublicKey")), key(r.get("nodePublicKey"))
        e = r.get("endpoint")
        if isinstance(e, str) and e:
            endpoints[e] += 1
            if n:
                node_to_endpoint[n].add(e)
            if m:
                main_to_endpoint[m].add(e)
        if m:
            main[m] += 1
        if n:
            node[n] += 1
        if m and n:
            main_to_node[m].add(n)
            node_to_main[n].add(m)
    def duplicates(c):
        return sum(v > 1 for v in c.values())
    return {"uniqueMainKeys": len(main), "duplicateMainKeyGroups": duplicates(main),
            "mainKeyDuplicateGroupSizes": sorted(v for v in main.values() if v > 1),
            "nodeKeyDuplicateGroupSizes": sorted(v for v in node.values() if v > 1),
            "uniqueNodeKeys": len(node), "duplicateNodeKeyGroups": duplicates(node),
            "rowsWithoutValidNodeKey": len(rows) - sum(node.values()),
            "uniqueEndpoints": len(endpoints), "duplicateEndpointGroups": duplicates(endpoints),
            "mainKeysWithMultipleNodeKeys": sum(len(v) > 1 for v in main_to_node.values()),
            "nodeKeysWithMultipleMainKeys": sum(len(v) > 1 for v in node_to_main.values()),
            "nodeKeysWithMultipleEndpoints": sum(len(v) > 1 for v in node_to_endpoint.values()),
            "mainKeysWithMultipleEndpoints": sum(len(v) > 1 for v in main_to_endpoint.values())}


def overlap(a, b):
    if a is None or b is None:
        return None
    out = {}
    for f in ("mainPublicKey", "nodePublicKey", "endpoint"):
        def values(rows):
            if f == "endpoint":
                return {r[f] for r in rows if isinstance(r.get(f), str) and r[f]}
            return {v for r in rows if (v := key(r.get(f))) is not None}
        out[f] = len(values(a) & values(b))
    return out


def count_summary(data):
    if not isinstance(data, list):
        return {"shape": kind(data), "schemaValid": False}
    dates = Counter()
    valid = []
    issues = Counter()
    role_presence = Counter()
    for r in data:
        if not isinstance(r, dict):
            issues["nonObject"] += 1
            continue
        try:
            d = date.fromisoformat(r["date"])
            if d.isoformat() != r["date"]:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            issues["invalidDate"] += 1
            continue
        dates[d] += 1
        values = r.get("values")
        if not isinstance(values, dict):
            issues["invalidValues"] += 1
            continue
        known = ("total", "1", "2", "3", "4", "5", "6", "7")
        if "total" not in values or any(type(v) is not int or v < 0
                                       for v in values.values()):
            issues["invalidCount"] += 1
            continue
        if set(values) - set(known):
            issues["unknownCountKeys"] += 1
        role_presence.update(k for k in known[1:] if k in values)
        if all(k in values for k in known[1:]):
            if sum(values[k] for k in known[1:]) != values["total"]:
                issues["roleTotalMismatch"] += 1
        valid.append({"date": d.isoformat(), "values": {k: values[k] for k in known if k in values}})
    ds = sorted(dates)
    missing = (ds[-1] - ds[0]).days + 1 - len(ds) if ds else None
    return {"shape": "array", "rows": len(data), "issues": dict(issues),
            "firstDate": ds[0].isoformat() if ds else None,
            "lastDate": ds[-1].isoformat() if ds else None,
            "duplicateDates": sum(v > 1 for v in dates.values()),
            "missingCalendarDates": missing,
            "roleFieldPresence": dict(role_presence),
            "latestRecords": sorted(valid, key=lambda r: r["date"])[-3:]}


def height_summary(data):
    if not isinstance(data, dict):
        return {"shape": kind(data), "schemaValid": False}
    h, f = data.get("height"), data.get("finalizedHeight")
    valid = positive(h) and positive(f)
    return {"shape": "object", "schemaValid": valid,
            "height": h if positive(h) else None,
            "finalizedHeight": f if positive(f) else None,
            "finalizedAboveHeight": f > h if valid else None}


def inspect_network(opener, prefix):
    output, lists = {}, {}
    for label, suffix in (
        ("api", "/nodes/api?only_ssl=false&limit=0"),
        ("peer", "/nodes/peer?only_ssl=false&limit=0"),
        ("height", "/height"), ("count", "/nodes/count")
    ):
        meta, data = get(opener, prefix + "/api/symbol" + suffix)
        output[label] = meta
        if meta["status"] != "ok":
            continue
        if label in ("api", "peer"):
            output[label]["summary"], lists[label] = list_summary(data)
        elif label == "height":
            output[label]["summary"] = height_summary(data)
        else:
            output[label]["summary"] = count_summary(data)
    a, b = lists.get("api"), lists.get("peer")
    output["crossListOverlap"] = overlap(a, b)
    output["combinedIdentityBeforeDedup"] = (
        identity_summary(a + b) if a is not None and b is not None else None)
    return output


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compact", action="store_true", help="Omit unchanged field type tables")
    args = p.parse_args()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    out = {"startedAt": now(), "mainnet": inspect_network(opener, ""),
           "testnet": inspect_network(opener, "/testnet"), "finishedAt": now(),
           "result": "observations_only"}
    if args.compact:
        for net in ("mainnet", "testnet"):
            for label in ("api", "peer"):
                summary = out[net][label].get("summary", {})
                summary.pop("fieldTypes", None)
    print(json.dumps(out, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
