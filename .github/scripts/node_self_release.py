"""Stage verified, self-hosted packages. No private keys or package execution here."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from node_metadata import parse_json, sha256
from node_release_inventory import listed_releases

PREFIX = "<!-- node-static-build-service self-hosted-v1 "
ARCHES = ("x64", "arm64")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def api(endpoint, *args, payload=None):
    # The CLI supplies credentials. Never put a token in arguments or follow a
    # draft-provided upload URL. All uploads address the checked release ID.
    if os.getenv("RELEASE_FIXTURE_DIR") and not os.getenv("GH_BIN"):
        raise ValueError("offline release fixtures require a simulated GitHub CLI")
    cmd = [os.getenv("GH_BIN") or "gh", "api", endpoint, *args]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "--input", "-"]
    return parse_json(subprocess.check_output(
        cmd, input=json.dumps(payload).encode() if payload is not None else None, timeout=600))


def lookup(base, tag):
    pages = api(f"{base}/releases?per_page=100", "--paginate", "--slurp")
    matches = [r for r in listed_releases(pages) if r["tag_name"] == tag]
    require(len(matches) <= 1, f"{tag}: ambiguous releases. Inspect the drafts.")
    return matches[0] if matches else None


def check_tag(base, tag):
    refs = api(f"{base}/git/matching-refs/tags/{tag}")
    require(isinstance(refs, list) and all(r["ref"] != f"refs/tags/{tag}" for r in refs),
            f"{tag}: tag already exists. Inspect it before publishing.")


def filenames(tag, arch, signed):
    archive = f"{tag}-linux-{arch}.tar.xz"
    return [archive, archive + ".sha256", archive + ".manifest.json"] + ([archive + ".asc"] if signed else [])


def identity(item):
    return tuple(item[k] for k in ("id", "tag_name", "target_commitish", "name", "body", "draft", "prerelease"))


def snapshot(item, expected, optional=()):
    files = {}
    ids = set()
    for asset in item["assets"]:
        name = asset["name"]
        require(name not in files and (name in expected or name in optional),
                "unexpected or duplicate asset in self-hosted draft")
        require(type(asset["id"]) is int and asset["id"] > 0 and asset["id"] not in ids and
                asset["state"] == "uploaded" and
                type(asset["size"]) is int and asset["size"] > 0 and
                re.fullmatch("sha256:[0-9a-f]{64}", asset.get("digest") or ""),
                f"{name}: incomplete upload. Inspect the draft.")
        if name in expected:
            require(asset["digest"] == "sha256:" + expected[name], f"{name}: conflicting draft bytes")
        files[name] = (asset["id"], asset["size"], asset["digest"])
        ids.add(asset["id"])
    return files


def stage(repo, tag, arch, directory, notes, known_id):
    mode = os.getenv("PUBLISH_ARCHES") or "current"
    require(mode in ("current", "all") and arch in ARCHES, "expected current or all and a supported architecture")
    signed = bool(os.getenv("SIGN_KEY_ID"))
    base = f"repos/{repo}"
    arches = list(ARCHES) if mode == "all" else [arch]
    # The caller has checked the tar, sidecars and optional local GPG signature.
    local = {name: sha256(directory / name) for name in filenames(tag, arch, signed)}
    plan = {"repo": repo, "tag": tag, "arches": arches, "signed": signed}
    title = f"Node.js {tag.removeprefix('node-')} static (unofficial build)"
    text = notes.read_text().rstrip()
    require(text and PREFIX not in text, "invalid self-hosted release notes")
    item = lookup(base, tag)
    if known_id:
        require(item and str(item["id"]) == known_id, f"{tag}: release lookup changed")
    if not item:
        check_tag(base, tag)
        target = api(f"{base}/commits/HEAD")["sha"]
        require(re.fullmatch("[0-9a-f]{40}", target), "cannot pin the target commit")
        receipt = dict(plan, first=arch, sha256=local, target=target)
        body = text + "\n\n" + PREFIX + json.dumps(receipt, sort_keys=True) + " -->"
        item = api(f"{base}/releases", "--method", "POST", payload={
            "draft": True, "prerelease": False, "tag_name": tag, "target_commitish": target,
            "name": title, "body": body})
        require(item["body"].strip() == body and item["target_commitish"] == target,
                "created draft does not match the verified inputs")
        # Allow delayed visibility. Never repeat a release creation on a missed GET.
        for delay in (0, 1, 2, 4, 8, 15, 30):
            if delay:
                time.sleep(delay)
            current = lookup(base, tag)
            if current:
                break
        require(current and identity(current) == identity(item), f"{tag}: cannot confirm the new draft")
        item = current

    rid = item["id"]
    require(type(rid) is int and rid > 0 and item["tag_name"] == tag and item["name"] == title and
            item["prerelease"] is False, f"{tag}: unexpected release identity")
    body = item["body"]
    require(body.count(PREFIX) == 1 and body.rstrip().endswith(" -->"), "unrelated draft")
    original_notes, marker = body.rstrip().split(PREFIX)
    receipt = parse_json(marker[:-4])
    first, approved = receipt["first"], receipt["sha256"]
    require(all(receipt[k] == v for k, v in plan.items()) and first in arches and
            re.fullmatch("[0-9a-f]{40}", receipt["target"]) and receipt["target"] == item["target_commitish"] and
            set(approved) == set(filenames(tag, first, signed)) and
            all(re.fullmatch("[0-9a-f]{64}", sha) for sha in approved.values()), "draft plan mismatch")
    if first == arch:
        require(local == approved, "original package changed. Retry with the original verified files.")
    expected = approved | local
    waiting = mode == "all" and first == arch
    optional = {name for a in arches if a not in (first, arch) for name in filenames(tag, a, signed)}
    before = snapshot(item, expected, optional)
    if item["draft"] is False:
        require(set(before) == set(expected).union(optional), f"{tag}: incomplete published release")
        print(f"{tag} is already public. Verified the matching {arch} package.")
        return
    require(item.get("immutable") is not True and original_notes.rstrip() == text,
            "draft is locked or release notes differ between hosts")
    if first != arch:
        require(approved.keys() <= before.keys(), f"finish staging {first} before retrying {arch}")
    endpoint = f"{base}/releases/{rid}"
    check_tag(base, tag)
    for name in local:
        if name not in before:
            path = directory / name
            uploaded = api(f"https://uploads.github.com/{endpoint}/assets?name={name}", "--method", "POST",
                           "-H", "Content-Type: application/octet-stream", "-H", f"Content-Length: {path.stat().st_size}",
                           "--input", str(path))
            before.update(snapshot({"assets": [uploaded]}, {name: local[name]}))

    current = api(endpoint)
    require(identity(current) == identity(item), "draft changed while staging")
    verified = snapshot(current, expected, optional)
    require(expected.keys() <= verified.keys() and all(verified.get(k) == v for k, v in before.items()),
            "missing or replaced draft assets. Retry with the original files.")
    if waiting:
        print(f"Staged {tag} {arch} in draft {rid}. Run the other host with PUBLISH_ARCHES=all to publish.")
        return

    check_tag(base, tag)
    final = lookup(base, tag)
    require(final and identity(final) == identity(item) and snapshot(final, expected) == verified,
            "draft changed before publication")
    published = api(endpoint, "--method", "PATCH", payload={"draft": False, "make_latest": "false"})
    require(identity(published) == identity(dict(item, draft=False)) and snapshot(published, expected) == verified,
            "unexpected publication result. Inspect this release before retrying.")
    print(f"Published {tag} ({', '.join(arches)}) with {len(verified)} verified files.")


if __name__ == "__main__":
    try:
        stage(*sys.argv[1:4], Path(sys.argv[4]), Path(sys.argv[5]), sys.argv[6])
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, subprocess.SubprocessError) as error:
        sys.exit(f"Self-hosted publication stopped: {error}")
