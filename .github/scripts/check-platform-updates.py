#!/usr/bin/env python3
"""Read-only Alpine platform review. Never edits pins or installs packages."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import urllib.request

import node_platform as platform

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"
ARCHES = ("x86_64", "aarch64")
LIMIT = 16 * 1024 * 1024


def fetch(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("upstream response too large")
    return data


def image_pin(series):
    raw = subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", f"docker.io/library/alpine:{series}"],
        timeout=90,
    )
    platforms = [manifest.get("platform", {}) for manifest in json.loads(raw)["manifests"]]
    arches = {p.get("architecture") for p in platforms if p.get("os") == "linux"}
    if not {"amd64", "arm64"} <= arches:
        raise ValueError("the Alpine image index must contain Linux amd64 and arm64")
    return f"{series}@sha256:{hashlib.sha256(raw).hexdigest()}"


def apk_versions(data, arch):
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
    versions = {}
    for record in records:
        if "\nP:musl" not in "\n" + record:
            continue
        fields = dict(line.split(":", 1) for line in record.splitlines())
        name = fields["P"]
        if name in ("musl", "musl-dev"):
            if name in versions or fields["A"] != arch or not platform.MUSL.fullmatch(fields["V"]):
                raise ValueError(f"unexpected {arch} entry for {name}")
            versions[name] = fields["V"]
    if set(versions) != {"musl", "musl-dev"}:
        raise ValueError(f"incomplete musl packages for {arch}")
    return versions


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
    if len(entries) != 1 or not entries[0]:
        raise ValueError("missing or ambiguous musl fixes in SecDB")
    return {version: sorted({cve for note in entries[0][version] for cve in re.findall(r"CVE-[0-9]{4}-[0-9]+", note)})
            for version in sorted(entries[0], key=version_key)}


def review(current, requested=None):
    alpine, musl = current
    branch = ".".join(alpine.partition("@")[0].split(".")[:2])
    series = branch if requested is None else requested
    if not re.fullmatch(r"3\.[0-9]+", series):
        raise ValueError("expected a stable Alpine branch such as 3.24")
    image = image_pin(series)
    packages = {arch: apk_versions(fetch(
        f"https://dl-cdn.alpinelinux.org/alpine/v{series}/main/{arch}/APKINDEX.tar.gz"), arch) for arch in ARCHES}
    versions = {v for pair in packages.values() for v in pair.values()}
    if len(versions) != 1:
        raise ValueError(f"wait for matching musl and musl-dev on both architectures: {packages}")
    candidate = versions.pop()
    url = f"https://secdb.alpinelinux.org/v{series}/main.json"
    fixes = security_fixes(series, json.loads(fetch(url)))
    latest = next(reversed(fixes))
    print(f"Alpine {series} main · x86_64 and aarch64 · {url}")
    print(f"Latest musl fix recorded in this branch: {latest} {' '.join(fixes[latest])}")
    if version_key(candidate) < version_key(latest):
        raise ValueError("the APK indexes lag behind SecDB, retry after the mirrors update")
    if series == branch:
        if version_key(candidate) < version_key(musl):
            raise ValueError("the APK indexes are older than the current musl pin")
        for version, cves in fixes.items():
            if version_key(version) > version_key(musl):
                print(f"Review fixes after {musl}: {version} {' '.join(cves)}")
    print(f"ALPINE_VERSION={image}\nMUSL_VERSION={candidate}")
    platform.validate_pins(image, candidate)
    return (image, candidate) != current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alpine", help="candidate branch, e.g. 3.24 (defaults to the pinned branch)")
    parser.add_argument("--check", action="store_true", help="exit 2 if the candidate differs from the Dockerfile pins")
    args = parser.parse_args()
    changed = review(platform.dockerfile_pins(DOCKERFILE), args.alpine)
    if changed:
        print("Candidate differs. Review the pins and licenses, then rebuild and verify both architectures.")
        if args.check:
            sys.exit(2)
    else:
        print("Dockerfile pins match these indexes. This check covers musl records only.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, EOFError, tarfile.TarError, subprocess.SubprocessError) as exc:
        sys.exit(f"Platform review failed: {exc}")
