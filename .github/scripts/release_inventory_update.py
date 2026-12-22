"""Prepare an append-only inventory patch from authenticated public releases."""
from datetime import datetime, timezone
from difflib import unified_diff
import hashlib
import json
import os
from pathlib import Path
import subprocess

from node_platform import pins_from_text
from node_policy import policy
from node_release_inventory import (INVENTORY, NODE_TAG, RELEASES, REPOSITORY, SERVICE_TAG,
                                    check_history, listed_releases, release_tags, validate_inventory)
from release_health import asset_error, get, timestamp

ROOT = Path(__file__).resolve().parents[2]
PATH = INVENTORY.relative_to(ROOT).as_posix()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, timeout=30).strip()


def summary(message):
    print(message)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a") as output:
            print(message, file=output)


def candidates(repo):
    """Bind the proposal to the tag commits, release IDs and exact asset metadata."""
    if repo.casefold() != REPOSITORY:
        raise ValueError("inventory updates are restricted to the original repository")
    items = listed_releases(get(repo, "releases?per_page=100", pages=True))
    tags = release_tags(get(repo, "tags?per_page=100", pages=True))
    for code, message in check_history(repo, items, tags, datetime.now(timezone.utc)):
        if code != "pending":
            raise ValueError(message)

    additions, releases, assets = {}, {}, {}
    main = set(git("rev-list", "--first-parent", "HEAD").splitlines())
    for item in items:
        tag = item["tag_name"]
        if (tag in RELEASES or item["draft"] or item["prerelease"] or
                not (NODE_TAG.fullmatch(tag) or SERVICE_TAG.fullmatch(tag))):
            continue
        if item["immutable"] is not True:
            continue  # The only permitted delay is the existing two-minute lock grace period.
        timestamp(item["published_at"])
        if tags.get(tag) not in main:
            raise ValueError(f"{tag}: expected a tag on the checked-out main history")
        commit = tags[tag]
        entry = {"id": item["id"], "commit": commit}
        if NODE_TAG.fullmatch(tag):
            if not policy().allows_release(tag[5:], verify=True) or asset_error(item, tag):
                raise ValueError(f"{tag}: unapproved version or invalid assets")
            # Hosted builds test these exact pins. Overrides are artifact-only.
            image, musl = pins_from_text(git("show", f"{commit}:Dockerfile"))
            entry.update(alpine=".".join(image.partition("@")[0].split(".")[:2]), musl=musl)
            releases[tag] = item
            assets[tag] = sorted((a["id"], a["name"], a["size"], a["digest"]) for a in item["assets"])
        additions[tag] = entry
    validate_inventory(RELEASES | additions, RELEASES)
    digest = hashlib.sha256(json.dumps([additions, assets], sort_keys=True).encode()).hexdigest()
    return additions, releases, digest


def render(additions):
    return json.dumps(validate_inventory(RELEASES | additions, RELEASES), indent=2, sort_keys=True) + "\n"


def prepare(repo, directory, audit):
    additions, releases, digest = candidates(repo)
    if not additions:
        summary("No new locked releases to register.")
        return
    for tag, release in releases.items():
        for arch in ("x64", "arm64"):
            audit(repo, release, arch, commit=additions[tag]["commit"])
    if candidates(repo)[2] != digest:
        raise ValueError("release inventory changed during verification. Retry the read-only check.")

    content = render(additions)
    diff = unified_diff(INVENTORY.read_text().splitlines(True), content.splitlines(True),
                        fromfile=f"a/{PATH}", tofile=f"b/{PATH}")
    directory.mkdir()
    (directory / INVENTORY.name).write_text(content)
    (directory / "inventory.patch").write_text("".join(diff))
    summary("### Verified inventory additions\n\n" + "\n".join(
        f"- `{tag}` · ID {entry['id']} · `{entry['commit']}`" for tag, entry in sorted(additions.items())) +
        "\n\nReview the release-inventory artifact and submit inventory.patch through a pull request.")
    if path := os.getenv("GITHUB_OUTPUT"):
        with Path(path).open("a") as output:
            print(f"proposal={digest}", file=output)
