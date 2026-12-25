"""Review the installed npm tree using public GitHub advisories and npm's semver rules."""
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlencode

from advisory_common import maintained, problem
from node_metadata import parse_json
from platform_security import READ_ERRORS

PAIRS = Path(__file__).with_name("advisory_semver.cjs")
PACKAGE = re.compile(r"(?:@[a-zA-Z0-9._-]+/)?[a-zA-Z0-9._-]+")
DATABASE = "https://github.com/advisories"


def satisfies(pairs):
    """A missing comparator or unreadable range is unknown, never a negative match."""
    tests = sorted(set(pairs))
    if not tests:
        return {}
    npm = shutil.which("npm")
    if not npm or len(tests) > 100000:
        raise ValueError("unavailable or oversized npm version comparison")
    results = parse_json(subprocess.check_output(
        ["node", PAIRS, npm], input=json.dumps(tests).encode(), timeout=30, env={"PATH": os.environ["PATH"]}))
    if not isinstance(results, list) or any(v is not None and type(v) is not bool for v in results):
        raise ValueError("invalid semver result")
    return dict(zip(tests, results, strict=True))


def batches(names):
    batch = []
    for name in sorted(set(names)):
        # Leave space within GitHub's affects filter for scoped / escaped names.
        if batch and (len(batch) == 20 or len(",".join(batch + [name])) > 750):
            yield batch
            batch = []
        batch.append(name)
    if batch:
        yield batch


def fetch_advisories(names):
    query = urlencode({"type": "reviewed", "ecosystem": "npm", "affects": ",".join(names), "per_page": 100})
    entries = []
    for page in range(1, 6):
        data = subprocess.check_output(["gh", "api", "--hostname", "github.com",
                                        f"advisories?{query}&page={page}"], timeout=30, stderr=subprocess.PIPE)
        rows = parse_json(data)
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("unexpected advisory response")
        entries.extend(rows)
        if len(rows) < 100:
            return entries
    raise ValueError("incomplete advisory response")


def affected(entries, names):
    """Keep each affected range. CVE and GHSA identifiers describe one advisory."""
    for entry in entries:
        if entry["withdrawn_at"] or entry["type"] != "reviewed":
            continue
        ghsa = entry["ghsa_id"]
        if not re.fullmatch(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}", ghsa) or not entry["vulnerabilities"]:
            raise ValueError("invalid GitHub advisory")
        cve = entry["cve_id"]
        if cve is not None and not re.fullmatch(r"CVE-\d{4}-\d+", cve):
            raise ValueError("invalid CVE identifier")
        for vuln in entry["vulnerabilities"]:
            pkg = vuln["package"]
            if pkg["ecosystem"] != "npm" or pkg["name"] not in names:
                continue
            version_range = vuln["vulnerable_version_range"]
            fixed = vuln["first_patched_version"]
            if not isinstance(version_range, str) or not (fixed is None or isinstance(fixed, str)):
                raise ValueError("invalid npm version scope")
            yield pkg["name"], {"ghsa": ghsa, "cve": cve, "url": f"{DATABASE}/{ghsa}",
                                "updated_at": entry.get("updated_at"),
                                "severity": entry["severity"], "range": version_range, "fixed": fixed}


def review(inventory):
    locations = defaultdict(list)
    for p in maintained(inventory):
        for row in p["installed"]:
            locations[row["name"], row["version"]].append(
                {"tag": p["tag"], "arch": p["arch"], "path": row["path"]})
    names = {name for name, _ in locations}
    valid = {name for name in names if PACKAGE.fullmatch(name) and len(name) <= 214}
    unknown = names - valid
    records = defaultdict(list)
    errors = set()
    stopped = False
    for number, batch in enumerate(batches(valid), 1):
        if stopped or number > 40:
            unknown.update(batch)
            continue
        try:
            rows = list(affected(fetch_advisories(batch), batch))
            for name, row in rows:
                if row not in records[name]:
                    records[name].append(row)
        except (*READ_ERRORS, subprocess.SubprocessError) as error:
            reason = problem(error)
            stopped = reason in ("rate limited", "timeout")
            errors.add(f"GitHub npm advisories ({reason})")
            unknown.update(batch)
    if unknown:
        errors.add(f"GitHub advisory coverage unavailable for {len(unknown)} package names")
    try:
        tests = {(v, row["range"]) for name, v in locations for row in records[name]}
        matches = satisfies(tests | {(v, "*") for _, v in locations})
    except (*READ_ERRORS, subprocess.SubprocessError) as error:
        errors.add(f"npm version comparison ({problem(error)})")
        matches = {}

    packages = []
    for (name, version), paths in sorted(locations.items()):
        review_rows, uncertain = {}, []
        for record in records[name]:
            result = matches.get((version, record["range"]))
            if result is None:
                uncertain.append(record)
            elif result:
                # One affected version can match multiple ranges of the same advisory.
                key = record["cve"] or record["ghsa"]
                review_rows.setdefault(key, []).append(record)
        status = "unknown" if name in unknown or uncertain or not matches.get((version, "*")) else "no-match"
        packages.append({"name": name, "version": version, "locations": paths,
                         "status": "review" if review_rows else status,
                         "advisories": dict(review_rows), "uncertain": uncertain})
    return {"database": DATABASE, "packages": packages, "errors": sorted(errors)}
