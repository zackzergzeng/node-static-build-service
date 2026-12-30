#!/usr/bin/env python3
"""Compare hosted platform pins. Only a runner's pending plan can be narrowed."""
import argparse
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import zlib

import node_platform as platform
from node_release_inventory import NODE_TAG, RELEASES, latest_packages
from platform_security import (ARCHES, DOCKERFILE, LIFECYCLE, READ_ERRORS, apk_records, fetch, security_fixes,
                               support_date, version_key)

CHECK_ERRORS = READ_ERRORS + (EOFError, tarfile.TarError, zlib.error, subprocess.SubprocessError)
TOOLS = ("busybox", "gcc", "g++", "binutils", "make", "python3")


def image_pin(series):
    raw = subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", f"docker.io/library/alpine:{series}"],
        timeout=90, stderr=subprocess.PIPE,
    )
    platforms = [manifest.get("platform", {}) for manifest in json.loads(raw)["manifests"]]
    arches = {p.get("architecture") for p in platforms if p.get("os") == "linux"}
    if not {"amd64", "arm64"} <= arches:
        raise ValueError("the Alpine image index must contain Linux amd64 and arm64")
    return f"{series}@sha256:{hashlib.sha256(raw).hexdigest()}"


def apk_versions(data, arch):
    records = apk_records(data)
    versions = {}
    for record in records:
        fields = dict(line.split(":", 1) for line in record.splitlines())
        name = fields.get("P")
        if name in ("musl", "musl-dev"):
            if name in versions or fields["A"] != arch or not platform.MUSL.fullmatch(fields["V"]):
                raise ValueError(f"unexpected {arch} entry for {name}")
            versions[name] = fields["V"]
        elif name in TOOLS and fields.get("A") == arch and re.fullmatch(r"[0-9][a-zA-Z0-9._+~-]{0,79}", fields["V"]):
            versions[name] = fields["V"]
    if not {"musl", "musl-dev"} <= versions.keys():
        raise ValueError(f"incomplete musl packages for {arch}")
    return versions


def lifecycle(data, requested, today):
    """Alpine's community support window is shorter than the main branch's."""
    latest = data["latest_stable"].removeprefix("v")
    series = requested or latest
    if not all(re.fullmatch(r"3\.[0-9]+", item) for item in (latest, series)):
        raise ValueError("expected a stable Alpine branch")
    print(f"Latest stable Alpine branch {latest}. Checking {series}.")
    expired = []
    for name in ("main", "community"):
        end = support_date(data, series, name)
        print(f"Alpine {series} {name} support ends {end}")
        if today >= end:
            expired.append(name)
    if expired:
        print(f"Support ended for {', '.join(expired)}. Review the current stable branch {latest}.")
    return series, expired


def review(current, requested=None):
    alpine, musl = current
    branch = ".".join(alpine.partition("@")[0].split(".")[:2])
    series = branch if requested is None else requested
    if not re.fullmatch(r"3\.[0-9]+", series):
        raise ValueError("expected a stable Alpine branch such as 3.24")
    image = image_pin(series)
    packages = {arch: apk_versions(fetch(
        f"https://dl-cdn.alpinelinux.org/alpine/v{series}/main/{arch}/APKINDEX.tar.gz"), arch) for arch in ARCHES}
    for arch, info in packages.items():
        print(f"{arch} main index  " + "  ".join(f"{name}={info.get(name, '?')}"
                                                for name in ("musl", "musl-dev", *TOOLS)))
    versions = {info[name] for info in packages.values() for name in ("musl", "musl-dev")}
    if len(versions) != 1:
        raise ValueError(f"wait for matching musl and musl-dev on both architectures: {packages}")
    candidate = versions.pop()
    url = f"https://secdb.alpinelinux.org/v{series}/main.json"
    fixes = security_fixes(series, json.loads(fetch(url)))
    latest = next(reversed(fixes))
    print(f"Alpine {series} main · x86_64 and aarch64 · {url}")
    print(f"Latest musl fix recorded in this branch: {latest} {' '.join(fixes[latest]) or '(see SecDB)'}")
    if version_key(candidate) < version_key(latest):
        raise ValueError("the APK indexes lag behind SecDB, retry after the mirrors update")
    if series == branch:
        if version_key(candidate) < version_key(musl):
            raise ValueError("the APK indexes are older than the current musl pin")
        for version, ids in fixes.items():
            if version_key(version) > version_key(musl):
                print(f"Review fixes after {musl}: {version} {' '.join(ids) or '(see SecDB)'}")
    print(f"Candidate pins\nALPINE_VERSION={image}\nMUSL_VERSION={candidate}")
    if image != alpine:
        print(f"Alpine image  {alpine} -> {image}")
    if candidate != musl:
        print(f"musl and musl-dev  {musl} -> {candidate}")
    platform.validate_pins(image, candidate)
    return (image, candidate) != current


def check(alpine=None, latest=False):
    current = platform.dockerfile_pins(DOCKERFILE)
    print(f"Dockerfile pins\nALPINE_VERSION={current[0]}\nMUSL_VERSION={current[1]}")
    branch = ".".join(current[0].partition("@")[0].split(".")[:2])
    requested = None if latest else alpine or branch
    data = json.loads(fetch(LIFECYCLE))
    series, expired = lifecycle(data, requested, datetime.now(timezone.utc).date())
    changed = review(current, series)
    if changed:
        print("Candidate differs. Review the pins and licenses, then rebuild and verify both architectures.")
    else:
        print("Dockerfile pins match these indexes. This check covers musl records only.")
    return 3 if expired else 2 if changed else 0


def targets(path):
    for line in path.read_text().splitlines():
        version, arch = line.split()
        if not NODE_TAG.fullmatch("node-" + version) or arch not in ("x64", "arm64"):
            raise ValueError("invalid platform review target")
        yield version, arch


def previous_pins(versions):
    """Show the last registered revision on each requested Node line."""
    packages = latest_packages(RELEASES)
    for version in sorted(versions):
        major = version.split(".")[0]
        sources = [v for v in packages if v.startswith(major + ".")]
        if not sources:
            print(f"{version} has no registered baseline on this line.")
            continue
        source = max(sources, key=lambda v: tuple(map(int, v[1:].split("."))))
        tag = "node-" + packages[source]
        record = RELEASES[tag]
        print(f"{version} compared with {tag}  Alpine {record['alpine']}  musl {record['musl']}")


def preflight(plan, repairs, errors):
    """Leave independent metadata repairs and the signed-download audit runnable."""
    builds = list(targets(plan))
    versions = {version for version, _ in builds}
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary, redirect_stdout(summary):
        print("### Release platform review" if builds else "### Daily platform review", "\n")
        print("Builder tools below are available versions. Only Alpine and musl are pinned.\n\n```")
        previous_pins(versions)
        try:
            status = check()
        except CHECK_ERRORS as error:
            # External response bodies and subprocess messages must not become workflow commands.
            print(f"Platform check incomplete ({type(error).__name__}).")
            status = 1
        print("```\n")
        if not status:
            return
        reason = {1: "Platform data or validation incomplete. Check both indexes and the musl notices.",
                  2: "Platform pins differ. Review the new image, packages and licenses in a PR.",
                  3: "Alpine repository support ended. Review a supported branch in a PR."}[status]
        print(reason)
        if builds:
            print("\n**Builds on hold.** After review, start a new run on the updated default branch "
                  "with `node_version` empty, or wait for the daily check. Retry transient failures.")
        else:
            print("\nNo fresh release build is pending. Leave pins unchanged until the next Node release.")

    level = "error" if builds else "warning"
    print(f"::{level}::{reason} See the platform summary.")
    if not builds:
        return
    # Do not finalize a partially deferred version via a repair of its other architecture.
    pending = list(targets(repairs))
    with errors.open("a") as excluded, repairs.open("w") as keep:
        for version, arch in builds + pending:
            print(version, arch, file=excluded if version in versions else keep)
    plan.write_text("")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--alpine", help="candidate branch, e.g. 3.25 (defaults to the pinned branch)")
    group.add_argument("--latest", action="store_true", help="review the latest stable branch without changing any pins")
    group.add_argument("--plan", nargs=3, type=Path, metavar=("BUILDS", "REPAIRS", "FAILURES"),
                       help="apply the platform check to temporary hosted release lists")
    parser.add_argument("--check", action="store_true", help="exit 2 for different pins or 3 for expired support")
    args = parser.parse_args()
    if args.plan:
        return preflight(*args.plan)
    status = check(args.alpine, args.latest)
    if args.check:
        sys.exit(status)


if __name__ == "__main__":
    try:
        main()
    except CHECK_ERRORS as exc:
        sys.exit(f"Platform review failed: {exc}")
