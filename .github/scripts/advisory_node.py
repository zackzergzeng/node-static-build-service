"""Compare Node lines with upstream fixes and highlight gaps in structured coverage."""
from collections import defaultdict
import re
import subprocess
from xml.etree import ElementTree

from advisory_common import maintained, problem
from advisory_npm import satisfies
from node_metadata import parse_json
from platform_security import READ_ERRORS, fetch

CORE = "https://raw.githubusercontent.com/nodejs/security-wg/main/vuln/core/index.json"
INDEX = "https://nodejs.org/dist/index.json"
FEED = "https://nodejs.org/en/feed/vulnerability.xml"
BLOG = "https://nodejs.org/en/blog/vulnerability/"
SOURCE = "https://raw.githubusercontent.com/nodejs/nodejs.org/main/apps/site/pages/en/blog/vulnerability/"
STABLE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
DOWNLOAD = re.compile(r"^[-*]\s+\[Node\.js v?([0-9]+\.[0-9]+\.[0-9]+)\]"
                      r"\((?:https://nodejs\.org/en)?/blog/release/v\1/?\)", re.M)
EMBEDDED = ("openssl", "sqlite", "uv", "v8")


def version_key(version):
    if not STABLE.fullmatch(version):
        raise ValueError("expected stable Node release")
    return tuple(map(int, version[1:].split(".")))


def releases(raw):
    result = {}
    for item in parse_json(raw):
        version = item["version"]
        if "-" in version:
            continue  # no prereleases
        version_key(version)
        if version in result or type(item["security"]) is not bool:
            raise ValueError("invalid Node release index")
        result[version] = item["security"]
    if not result:
        raise ValueError("empty Node release index")
    return result


def advisories(raw):
    data = parse_json(raw)
    if not data or not isinstance(data, dict):
        raise ValueError("missing Node advisories")
    rows = []
    for key, item in data.items():
        ids = item["cve"]
        if (not key.isdigit() or not isinstance(ids, list) or
                not all(re.fullmatch(r"CVE-[0-9]{4}-[0-9]+", v) for v in ids) or
                not all(isinstance(item[k], str) for k in ("vulnerable", "patched"))):
            raise ValueError("invalid Node advisory")
        ref = (item.get("ref") or "").rstrip("/")
        rows.append({"id": key, "cve": ids, "vulnerable": item["vulnerable"], "patched": item["patched"],
                     "url": ref if ref.startswith(BLOG) else CORE})
    return rows


def notices(raw, known, errors):
    """Structured ranges can lag security posts. Never follow arbitrary feed links."""
    if b"<!DOCTYPE" in raw:
        raise ValueError("unexpected feed declaration")
    items = ElementTree.fromstring(raw).findall("./channel/item")
    if not items:
        raise ValueError("empty security feed")
    result = []
    for item in items:
        url = (item.findtext("link") or "").rstrip("/")
        if url in known:
            return result
        slug = url.removeprefix(BLOG)
        if len(result) >= 5 or not url.startswith(BLOG) or not re.fullmatch("[a-z0-9-]{1,128}", slug):
            break
        try:
            page = fetch(SOURCE + slug + ".md").decode()
            versions = sorted({"v" + v for v in DOWNLOAD.findall(page)}, key=version_key)
            if not versions:
                raise ValueError("no stable release links")
        except READ_ERRORS as error:
            errors.append(f"Node announcement {slug} ({problem(error)})")
            versions = []
        result.append({"url": url, "releases": versions})
    errors.append("No recent overlap between Node security feed and structured advisories")
    return result


def review(inventory):
    targets = maintained(inventory)
    versions = {p["source"] for p in targets}
    errors, rows, matches, index, posts = [], [], {}, {}, []
    try:
        index = releases(fetch(INDEX))
        if versions - index.keys():
            errors.append("Node index missing installed release(s)")
    except READ_ERRORS as error:
        errors.append(f"Node release index ({problem(error)})")
    try:
        rows = advisories(fetch(CORE))
        matches = satisfies((v[1:], row[field]) for v in versions
                            for row in rows for field in ("vulnerable", "patched"))
    except (*READ_ERRORS, subprocess.SubprocessError) as error:
        errors.append(f"Node advisory ranges ({problem(error)})")
    try:
        posts = notices(fetch(FEED), {r["url"] for r in rows}, errors)
    except (*READ_ERRORS, ElementTree.ParseError) as error:
        errors.append(f"Node vulnerability feed ({problem(error)})")

    # The index does not label every security fix. A same-major download link is
    # a reason to review an upgrade, not a claim about the scope of every CVE.
    fixes = defaultdict(set)
    for version, security in index.items():
        if security:
            fixes[version].add(INDEX)
    for post in posts:
        for version in post["releases"]:
            fixes[version].add(post["url"])

    packages = []
    for p in targets:
        version = p["source"]
        installed = version_key(version)
        line = [v for v in fixes if version_key(v)[0] == installed[0]]
        latest = max(line, key=version_key) if line else None
        newer = bool(latest and version_key(latest) > installed)
        review_rows, uncertain = [], []
        for row in rows:
            affected = matches.get((version[1:], row["vulnerable"]))
            patched = matches.get((version[1:], row["patched"]))
            if affected is False or patched is True:
                continue
            if affected is True and patched is False:
                review_rows.append(row)
            else:
                uncertain.append(row["id"])
        status = "unknown" if errors or uncertain or posts else "no-match"
        runtime = p["runtime"] or {}
        packages.append({"tag": p["tag"], "arch": p["arch"], "source": version,
                         "status": "review" if review_rows or newer else status,
                         "latest_security": latest, "references": sorted(fixes.get(latest, [])),
                         "newer": newer, "advisories": review_rows, "uncertain": uncertain,
                         "manual_review": {key: runtime.get(key) or None for key in EMBEDDED}})
    return {"database": CORE, "index": INDEX, "feed": FEED, "packages": packages,
            "unindexed_notices": posts, "errors": errors}
