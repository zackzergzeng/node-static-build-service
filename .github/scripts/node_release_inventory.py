"""Read-only publication checks shared by planning, signing and release health."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

from node_metadata import read_json
from node_platform import MUSL

REPOSITORY = "zackzergzeng/node-static-build-service"
INVENTORY = Path(__file__).resolve().with_name("release-inventory.json")
# Only these six IDs predate the setting. Recording a later release in
# HISTORY must never give it a lock or provenance exception.
BEFORE_LOCK = frozenset({479238840, 486375294, 479234546, 479234628, 479234676, 487447907})
NODE_TAG = re.compile(r"node-v[1-9][0-9]*\.[0-9]+\.[0-9]+(?:-r[1-9][0-9]*)?")
SERVICE_TAG = re.compile(r"v?[0-9]+\.[0-9]+\.[0-9]+")


def validate_inventory(records, previous=None):
    """Accept additions only. Platform data describes the build of that exact tag."""
    if not isinstance(records, dict):
        raise ValueError("expected a release inventory object")
    ids = set()
    for tag, item in records.items():
        node = NODE_TAG.fullmatch(tag)
        if not node and not SERVICE_TAG.fullmatch(tag):
            raise ValueError("unexpected inventory tag")
        keys = {"id", "commit", "alpine", "musl"} if node else {"id", "commit"}
        if not isinstance(item, dict) or set(item) != keys:
            raise ValueError(f"invalid inventory fields for {tag}")
        if type(item["id"]) is not int or item["id"] <= 0 or item["id"] in ids:
            raise ValueError(f"invalid or duplicate release ID for {tag}")
        ids.add(item["id"])
        if not isinstance(item["commit"], str) or not re.fullmatch("[0-9a-f]{40}", item["commit"]):
            raise ValueError(f"invalid release commit for {tag}")
        if node and (not isinstance(item["alpine"], str) or not re.fullmatch(r"3\.[0-9]+", item["alpine"])
                     or not isinstance(item["musl"], str) or not MUSL.fullmatch(item["musl"])):
            raise ValueError(f"invalid runtime platform for {tag}")
    if not BEFORE_LOCK <= ids:
        raise ValueError("missing original releases in inventory")
    for tag, entry in (previous or {}).items():
        if records.get(tag) != entry:
            raise ValueError(f"{tag}: cannot replace or remove a recorded release")
    return records


RELEASES = validate_inventory(read_json(INVENTORY))
HISTORY = {tag: (item["id"], item["commit"]) for tag, item in RELEASES.items()}


def latest_packages(records):
    """Select only recorded packages. A planned rebuild may not have shipped yet."""
    current = {}
    for tag in records:
        if tag.startswith("node-"):
            package = tag[5:]
            source, _, suffix = package.partition("-r")
            current[source] = max(current.get(source, (0, "")), (int(suffix or 1), package))
    return {source: package for source, (_, package) in current.items()}


def recorded(repo, tag, release):
    """Never turn the disappearance of a known release into a new build."""
    if repo.casefold() != REPOSITORY or tag not in HISTORY:
        return
    if not release or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError(f"{tag} missing release. Investigate before attempting recovery.")
    if release.get("tag_name") != tag or release.get("id") != HISTORY[tag][0]:
        raise ValueError(f"{tag} no longer matches its recorded release ID.")


def predates_lock(tag, release_id):
    return tag in HISTORY and HISTORY[tag][0] == release_id and release_id in BEFORE_LOCK


def listed_releases(pages):
    """A malformed API response is not evidence that a release disappeared."""
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError("invalid release response")
    items = [item for page in pages for item in page]
    for item in items:
        if (not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or
                type(item.get("draft")) is not bool or
                type(item.get("prerelease")) is not bool or not isinstance(item.get("tag_name"), str)):
            raise ValueError("invalid release metadata")
    return items


def check_history(repo, releases, tags, now):
    """Yield fixed categories and trusted descriptions for stable releases."""
    if repo.casefold() != REPOSITORY:
        return
    public = {}
    for release in releases:
        if release["draft"] or release["prerelease"]:
            continue
        tag = release["tag_name"]
        if not (NODE_TAG.fullmatch(tag) or SERVICE_TAG.fullmatch(tag)):
            continue
        if tag in public:
            yield "history", f"{tag} has duplicate public releases."
        public[tag] = release
        if predates_lock(tag, release["id"]) or release.get("immutable") is True:
            continue
        if release.get("immutable") is not False:
            yield "unknown", f"GitHub did not report the lock state for {tag}."
            continue
        try:
            published = datetime.strptime(release["published_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            yield "unknown", f"GitHub did not report a valid publication time for {tag}."
            continue
        if now - published < timedelta(minutes=2):
            yield "pending", f"Waiting for GitHub to confirm the lock for {tag}."
        else:
            yield "lock", f"{tag} is public but mutable. Check release immutability in repository settings."

    for tag, (_, commit) in HISTORY.items():
        try:
            recorded(repo, tag, public.get(tag))
        except ValueError as error:
            yield "history", str(error)
        if tags is not None and tags.get(tag) != commit:
            yield "history", f"{tag} is missing or no longer points to the recorded commit."

    if tags is None:
        yield "unknown", "GitHub tags could not be checked."
        return
    # Include later Node releases even before their next inventory update.
    for tag in sorted(tags.keys() - HISTORY.keys() - public.keys()):
        if NODE_TAG.fullmatch(tag):
            yield "history", f"{tag} has a tag but no public release."


def release_tags(pages):
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError("invalid tag response")
    result = {}
    for page in pages:
        for item in page:
            name, commit = item["name"], item["commit"]["sha"]
            if not isinstance(name, str) or name in result or not re.fullmatch("[0-9a-f]{40}", commit):
                raise ValueError("invalid or duplicate tag")
            result[name] = commit
    return result


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "transition":
        validate_inventory(RELEASES, validate_inventory(read_json(Path(sys.argv[2]))))
        sys.exit(0)
    repo, tag, status, path, archive = sys.argv[1:]
    try:
        if repo.casefold() == REPOSITORY and tag in HISTORY:
            release = json.loads(Path(path).read_bytes()) if status == "200" else None
            recorded(repo, tag, release)
            if not any(asset["name"] == archive for asset in release["assets"]):
                sys.exit(f"{tag} lost {archive}. Investigate before attempting recovery.")
    except (KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(str(error))
