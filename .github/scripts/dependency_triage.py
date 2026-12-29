"""Apply short-lived, reviewed decisions to exact Linux evidence. Keep the source rows intact."""
from collections import Counter, defaultdict
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import re

from node_metadata import read_json

REVIEWS = Path(__file__).with_name("dependency-reviews.json")
KEY = ("scope", "package", "version", "advisory")
DECISIONS = ("confirmed", "tracking", "not-applicable")
CATEGORIES = ("confirmed", "upstream", "platform", "historical", "not-applicable")
BY_SCOPE = {"node": "upstream", "npm": "upstream", "static": "platform",
            "build-tool": "historical", "builder": "platform"}
SCOPES = tuple(BY_SCOPE)


def rules(data):
    if not isinstance(data, list):
        raise ValueError("expected a list of dependency reviews")
    result = {}
    for row in data:
        if (not isinstance(row, dict) or set(row) != set(KEY) | {
                "evidence_sha256", "decision", "reviewed", "expires", "reason"}
                or not all(isinstance(v, str) and v.isprintable() and v.strip() == v and 0 < len(v) <= 500
                           for v in row.values())):
            raise ValueError("invalid dependency review fields")
        key = tuple(row[k] for k in KEY)
        if (key in result or row["scope"] not in SCOPES or row["decision"] not in DECISIONS
                or not re.fullmatch("[0-9a-f]{64}", row["evidence_sha256"])
                or any("*" in value for value in key)):
            raise ValueError("invalid or duplicate dependency review")
        start, end = (date.fromisoformat(row[k]) for k in ("reviewed", "expires"))
        if (start.isoformat() != row["reviewed"] or end.isoformat() != row["expires"]
                or not timedelta(0) < end - start <= timedelta(days=90)):
            raise ValueError("reviews require UTC dates and a lifetime of 1 to 90 days")
        result[key] = row
    return result


def candidates(sources):
    """Each item keeps its advisory identity, exact package and affected locations."""
    for row in sources["npm"]["packages"]:
        for identifier, ranges in row["advisories"].items():
            for item in ranges:
                key = ("npm", row["name"], row["version"], item.get("ghsa", identifier))
                for location in row["locations"]:
                    yield key, location, item

    for row in sources["node"]["packages"]:
        target = {"tag": row["tag"], "arch": row["arch"]}
        for item in row["advisories"]:
            yield ("node", "node", row["source"], "core-" + item["id"]), target, item
        if row["newer"]:
            yield ("node", "node", row["source"], row["latest_security"]), target, row["references"]

    for row in sources["alpine"]["packages"]:
        if row["status"] != "review":
            continue
        target = {"tag": row["tag"], "arch": row["arch"]}
        # A single source package can correspond to several installed APKs.
        for fix in row["fixes"]:
            for identifier in fix["ids"] or ["fix-" + fix["fixed"]]:
                key = (row["scope"], row["package"], row["installed"], identifier)
                context = {k: row[k] for k in ("alpine", "origin", "repository", "mapping")}
                yield key, target, {**context, **fix}


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def categorize(findings):
    """Annotate the report only after evaluating each exact decision and its expiry."""
    groups = {name: [] for name in CATEGORIES}
    for item in findings:
        decision = item["decision"]
        category = decision if decision in ("confirmed", "not-applicable") else BY_SCOPE[item["scope"]]
        item["category"] = category
        groups[category].append(item)
    return {name: {"total": len(rows), "counts": dict(Counter(row["decision"] for row in rows)),
                   "distinct_ids": len({row["advisory"] for row in rows})}
            for name, rows in groups.items()}


def assess(report, today, reviews):
    """Group repeated locations without letting a new target inherit a prior decision."""
    grouped = defaultdict(list)
    digests = {(p["tag"], p["arch"]): p["archive_sha256"] for p in report["packages"]}
    images = {p["arch"]: p["builder"]["image"] for p in report["builders"]}
    for key, location, advisory in candidates(report["sources"]):
        target = (location["tag"], location["arch"])
        # Record a separate identity for current builders and historical tools.
        identity = images[target[1]] if key[0] == "builder" else digests[target]
        grouped[key].append({"location": location, "identity": identity, "evidence": advisory})

    findings = []
    for key, records in sorted(grouped.items()):
        material = ["linux", key, sorted(records, key=canonical)]
        digest = hashlib.sha256(canonical(material).encode()).hexdigest()
        finding = dict(zip(KEY, key, strict=True), evidence_sha256=digest, decision="review")
        locations = {canonical(r["location"]): r["location"] for r in records}
        finding["targets"] = [locations[k] for k in sorted(locations)]
        if rule := reviews.get(key):
            finding["review"] = rule
            if today.isoformat() < rule["reviewed"]:
                finding["invalidated"] = "future"
            elif today.isoformat() >= rule["expires"]:
                finding["invalidated"] = "expired"
            elif rule["evidence_sha256"] != digest:
                finding["invalidated"] = "changed"
            else:
                finding["decision"] = rule["decision"]
            if finding.get("invalidated") in (None, "expired"):
                finding["review_days_left"] = (date.fromisoformat(rule["expires"]) - today).days
        findings.append(finding)

    categories = categorize(findings)
    return {"platform": "linux", "findings": findings, "categories": categories,
            "counts": dict(Counter(f["decision"] for f in findings)),
            "unmatched": [reviews[k] for k in sorted(reviews.keys() - grouped.keys())]}


def classify(report, today):
    try:
        return assess(report, today, rules(read_json(REVIEWS)))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # Never discard verified inventory or expose an untrusted parser message.
        return {"platform": "linux", "findings": [], "counts": {}, "unmatched": [],
                "error": "Dependency reviews or evidence could not be validated"}
