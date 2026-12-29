"""Read-only Alpine lifecycle and musl security checks for the builder and shipped runtimes."""
from datetime import date
from http.client import HTTPException
import gzip
import io
import json
from pathlib import Path
import re
import tarfile
import urllib.request

from node_platform import dockerfile_pins
from node_policy import policy
from node_release_inventory import RELEASES, REPOSITORY, latest_packages

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"
ARCHES = ("x86_64", "aarch64")
LIMIT = 16 * 1024 * 1024
LIFECYCLE = "https://alpinelinux.org/releases.json"
READ_ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, AttributeError)


def fetch(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("upstream response too large")
    return data


def apk_records(data):
    # Only read index text. The Docker build independently checks APK signatures.
    # APK indexes concatenate a gzip signature block and a gzip data block.
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        payload = stream.read(LIMIT + 1)
    if len(payload) > LIMIT:
        raise ValueError("expanded APK index too large")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        for item in archive:
            if not item.isfile() or item.size > LIMIT:
                raise ValueError("unexpected APK index member")
            if item.name == "APKINDEX":
                records = archive.extractfile(item).read().decode().split("\n\n")
                break
        else:
            raise ValueError("missing APKINDEX")
    return records


def version_key(value):
    # Handle stable musl releases and the historical _pre fixes in SecDB.
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:_pre([0-9]+))?-r([0-9]+)", value)
    if not match:
        raise ValueError("unrecognized musl fix version in SecDB, review manually")
    major, minor, patch, pre, revision = match.groups()
    return int(major), int(minor), int(patch), pre is None, int(pre or 0), int(revision)


def security_fixes(series, data):
    if (data["distroversion"] != f"v{series}" or data["reponame"] != "main"
            or not set(ARCHES) <= set(data["archs"])):
        raise ValueError("unexpected Alpine security database")
    entries = [p["pkg"]["secfixes"] for p in data["packages"] if p["pkg"]["name"] == "musl"]
    if len(entries) != 1 or not isinstance(entries[0], dict) or not entries[0]:
        raise ValueError("missing or ambiguous musl fixes in SecDB")
    if any(not isinstance(notes, list) or not notes or not all(isinstance(note, str) and note.strip() for note in notes)
           for notes in entries[0].values()):
        raise ValueError("malformed musl security notes")
    return {version: sorted({cve for note in entries[0][version] for cve in re.findall(r"CVE-[0-9]{4}-[0-9]+", note)})
            for version in sorted(entries[0], key=version_key)}


def support_date(data, series, name):
    branches = [r for r in data["release_branches"] if r["rel_branch"] == "v" + series]
    if len(branches) != 1:
        raise ValueError("unknown or ambiguous Alpine branch")
    branch = branches[0]
    repos = [repo for repo in branch["repos"] if repo["name"] == name]
    if len(repos) != 1:
        raise ValueError("missing or ambiguous Alpine repository")
    # Only main can fall back to the branch EOL. Community typically expires earlier.
    end = repos[0].get("eol_date") or (branch["eol_date"] if name == "main" else None)
    if not end:
        raise ValueError("missing Alpine repository support date")
    return date.fromisoformat(end)


def platforms(repo):
    """Use the same source policy as the component inventory, even across shared pins."""
    image, revision = dockerfile_pins(DOCKERFILE)
    branch = ".".join(image.partition("@")[0].split(".")[:2])
    groups = {branch: {revision: ["builder"]}}
    historical = []
    if repo.casefold() == REPOSITORY:
        rules = policy()
        for source, package in sorted(latest_packages(RELEASES).items()):
            tag = "node-" + package
            record = RELEASES[tag]
            if not rules.allows(source):
                status = "retired" if source in rules.retirements else "verify-only"
                historical.append((tag, status, record["alpine"], record["musl"]))
                continue
            groups.setdefault(record["alpine"], {}).setdefault(record["musl"], []).append(tag)
    return branch, groups, historical


def historical_checks(records, lifecycle, checked, today):
    """Reuse available evidence without requiring SecDB for an unsupported branch."""
    for tag, status, series, revision in records:
        scope = f"{tag} ({status}) used Alpine {series} musl {revision}."
        try:
            end = support_date(lifecycle, series, "main")
            verb = "ended" if today >= end else "ends"
            support = f"Alpine main support {verb} {end}."
        except READ_ERRORS:
            support = "Alpine main support date unavailable."
        latest = checked.get(series)
        if latest is None:
            detail = "No current musl comparison."
        elif version_key(revision) < version_key(latest):
            detail = f"Predates the {latest} musl security fix."
        else:
            detail = f"Covers the musl fixes listed through {latest}."
        yield "historical", f"{scope} {support} {detail}"


def platform_checks(repo, now):
    """Read vendor data directly. A mirror or image refresh alone is not a security finding."""
    builder, groups, historical = platforms(repo)
    checked = {}
    try:
        lifecycle = json.loads(fetch(LIFECYCLE))
        if not isinstance(lifecycle, dict):
            raise ValueError("invalid lifecycle response")
    except READ_ERRORS:
        lifecycle = None
        yield "unknown", "Alpine support dates could not be read."

    for series, targets in groups.items():
        # The builder needs both repositories. Shipped static musl comes from main.
        if lifecycle is not None:
            for name in (("main", "community") if series == builder else ("main",)):
                try:
                    end = support_date(lifecycle, series, name)
                    if now.date() >= end:
                        yield "alpine", f"Alpine {series} {name} support ended {end}. Review the build platform."
                except READ_ERRORS:
                    yield "unknown", f"Alpine {series} {name} support date could not be verified."

        url = f"https://secdb.alpinelinux.org/v{series}/main.json"
        try:
            fixes = security_fixes(series, json.loads(fetch(url)))
            checked[series] = next(reversed(fixes))
        except READ_ERRORS:
            yield "unknown", f"Could not verify musl security fixes for Alpine {series} at {url}."
            continue
        for revision, labels in targets.items():
            missing = [v for v in fixes if version_key(v) > version_key(revision)]
            scope = f"Alpine {series} musl {revision} ({', '.join(labels)})"
            if missing:
                cves = sorted({cve for version in missing for cve in fixes[version]})
                yield "musl", (f"{scope} predates the {missing[-1]} security fix. "
                               f"Review {' '.join(cves)} at {url} before choosing a rebuild.")
            else:
                yield "", f"{scope} covers the fixes listed in SecDB through {checked[series]}."
    yield from historical_checks(historical, lifecycle, checked, now.date())
