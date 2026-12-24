#!/usr/bin/env python3
"""Sign a smoke-tested archive or independently audit published Node releases."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from node_metadata import check_metadata, parse_json, sha256
from node_policy import Policy, policy, revision
from node_release_inventory import (RELEASES, REPOSITORY, check_history, latest_packages, listed_releases,
                                    predates_lock, recorded, release_tags)

# Only these original bytes predate archive provenance. All six packages
# (including these three) still need a workflow-authenticated GPG signature.
LEGACY_X64 = {
    "node-v22.24.0-linux-x64.tar.xz": "32ffd17511a130a65725e91887978ea20cb569c9fffc0a03f469e2896b445272",
    "node-v24.24.0-linux-x64.tar.xz": "94a1f0685bca4fdba7936dd3f35ecc60185e79ea4409e0fa0a59876a6255c019",
    "node-v26.15.0-linux-x64.tar.xz": "c5eaca9bd8a7b9b77128fdd9f7dd725ec92c4fbd10cecb8d4442299a8c81171e",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True).strip()


def gpg(home, *args):
    return subprocess.check_output(
        ["gpg", "--batch", "--no-options", "--no-tty", "--homedir", home, *args],
        env={"PATH": os.environ["PATH"], "LC_ALL": "C"},
    )


def sign(archive, signature):
    # The public key travels inside the signed packet. Even after an interrupted
    # upload it can be recovered from an authenticated signature alone.
    with tempfile.TemporaryDirectory() as home:
        try:
            gpg(home, "--pinentry-mode", "loopback", "--passphrase", "",
                "--quick-generate-key", f"node-static-build-service ({archive.name})", "ed25519", "sign", "0")
            gpg(home, "--armor", "--detach-sign", "--include-key-block", "--digest-algo", "SHA256",
                "--output", signature, archive)
        finally:
            subprocess.run(["gpgconf", "--homedir", home, "--kill", "gpg-agent"], check=True)


def verify_gpg(archive, signature):
    with tempfile.TemporaryDirectory() as home:
        status = gpg(home, "--no-autostart", "--no-auto-key-retrieve", "--auto-key-import",
                     "--status-fd", "1", "--verify", signature, archive)
        matches = re.findall(rb"^\[GNUPG:\] VALIDSIG ([A-F0-9]{40}) ", status, re.M)
        require(len(matches) == 1, "expected one valid OpenPGP signature")
        fingerprint = matches[0].decode("ascii")
        public = gpg(home, "--no-autostart", "--armor", "--no-emit-version", "--export", fingerprint)
        require(public.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----"), "missing public key")
        print(f"OpenPGP fingerprint for {archive.name}: {fingerprint}")
        return public


def verify_identity(repo, subject_file, bundle, workflow="sign-node", *, commit=None):
    # Authenticate the detached signature (including its public key) before
    # trusting it. Binding the name also prevents relabeling another version.
    identity = f"https://github.com/{repo}/.github/workflows/{workflow}.yml@refs/heads/main"
    subject = gh("attestation", "verify", subject_file, "--repo", repo, "--bundle", bundle,
                 "--cert-identity", identity, "--source-ref", "refs/heads/main",
                 "--deny-self-hosted-runners", *(["--source-digest", commit] if commit else []),
                 "--format", "json", "--jq",
                 ".[].verificationResult.statement.subject[].name")
    require(set(subject.splitlines()) == {subject_file.name}, "unexpected attestation subject")


def verify_download(repo, archive, *, provenance, commit=None):
    signature = Path(f"{archive}.asc")
    verify_identity(repo, signature, Path(f"{signature}.sigstore.json"), commit=commit)
    public = verify_gpg(archive, signature)
    require(Path(f"{archive}.pub.asc").read_bytes() == public, "public key mismatch")
    digest = sha256(archive)
    check_metadata(archive, digest)
    if provenance:
        if not commit and repo == REPOSITORY and LEGACY_X64.get(archive.name) == digest:
            print(f"{archive.name}: pinned first release predates archive attestations")
        else:
            # Use the inline public bundles, keeping temporary signed URLs out of logs.
            result = json.loads(gh("api", f"repos/{repo}/attestations/sha256:{digest}"))
            bundles = [item["bundle"] for item in result["attestations"] if item.get("bundle")]
            require(bundles, "missing archive provenance")
            with tempfile.TemporaryDirectory() as directory:
                proof = Path(directory) / "provenance.jsonl"
                proof.write_text("".join(json.dumps(bundle) + "\n" for bundle in bundles))
                verify_identity(repo, archive, proof, "publish-node", commit=commit)
    print(f"Verified {archive.name} ({digest})")


def revision_commit(package):
    """Read data only from the locked release's commit. Never update the local signing policy."""
    def api(path, *options):
        return gh("api", "--hostname", "github.com", f"repos/{REPOSITORY}/{path}", *options)

    tag = "node-" + package
    release = parse_json(api(f"releases/tags/{tag}"))
    require(isinstance(release, dict) and release.get("tag_name") == tag and
            release.get("draft") is False and release.get("prerelease") is False and
            release.get("published_at") and release.get("immutable") is True,
            f"{tag}: expected a locked public release")
    commit = release.get("target_commitish")
    require(isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit) and
            api(f"commits/refs/tags/{tag}", "--jq", ".sha") == commit,
            f"{tag}: expected the tag to match the workflow commit")
    data = api(f"contents/.github/scripts/release-policy.json?ref={commit}",
               "-H", "Accept: application/vnd.github.raw+json")
    require(Policy(parse_json(data)).allows_release(package),
            f"{tag}: revision was not the approved target at the release commit")
    return commit


def verify_archive(archive, *, provenance):
    rules = policy()
    match = re.fullmatch(r"node-(v[^-]+(?:-r[0-9]+)?)-linux-(?:x64|arm64)\.tar\.xz", archive.name)
    require(match, "expected the original archive name")
    package = match[1]
    source = package.partition("-r")[0]
    commit = None
    if not rules.allows_release(package, verify=True):
        require(rules.allows(source, verify=True) and revision(package) >= 2,
                "expected a valid revision of a locally verifiable source")
        commit = revision_commit(package)
    verify_download(REPOSITORY, archive, provenance=provenance, commit=commit)
    if target := rules.retirements.get(source):
        reason = f"node-{source} is retired from platform maintenance"
    else:
        target = latest_packages(RELEASES).get(source)
        if not target or revision(target) <= revision(package):
            return
        reason = f"node-{package} has been superseded"
    print(f"Warning: {reason}. Migrate to https://github.com/{REPOSITORY}/releases/tag/node-{target}",
          file=sys.stderr)


def lookup(repo, tag, commit):
    """The public tag endpoint omits drafts. A write-scoped caller sees both."""
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "invalid repository")
    require(tag.startswith("node-") and policy().allows_release(tag[5:]), "unapproved release")
    require(re.fullmatch(r"[0-9a-f]{40}", commit), "expected the workflow commit")
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"))
    matches = [item for item in listed_releases(pages) if item["tag_name"] == tag]
    require(len(matches) <= 1, f"ambiguous release for {tag}")
    recorded(repo, tag, matches[0] if matches else None)
    if not matches:
        return None
    release = matches[0]
    require(release["prerelease"] is False, "unexpected prerelease")
    if release["draft"]:
        require(release["target_commitish"] == commit and
                f"<!-- node-static-build-service {tag} {commit} -->" in release["body"],
                f"{tag}: unrelated draft or different build commit. Resume the original run.")
    return release


class Release:
    def __init__(self, repo, version, expected, arch="x64"):
        require(arch in ("x64", "arm64"), "invalid architecture")
        require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "invalid repository")
        require(policy().allows_release(version, verify=True), "invalid Node version")
        self.can_sign = policy().allows_release(version)
        require(re.fullmatch(r"[0-9a-f]{64}", expected), "expected a lowercase SHA-256")
        self.repo, self.tag, self.expected = repo, f"node-{version}", expected
        self.archive = Path(f"{self.tag}-linux-{arch}.tar.xz")
        self.inputs = [self.archive, Path(f"{self.archive}.sha256"), Path(f"{self.archive}.manifest.json")]
        self.signature = Path(f"{self.archive}.asc")
        self.bundle = Path(f"{self.signature}.sigstore.json")
        self.public = Path(f"{self.archive}.pub.asc")
        self.outputs = [self.signature, self.bundle, self.public]

    def snapshot(self, release=None):
        commit = os.getenv("NODE_STAGE_COMMIT")
        if release is None:
            release = (lookup(self.repo, self.tag, commit) if commit else
                       json.loads(gh("api", f"repos/{self.repo}/releases/tags/{self.tag}")))
        recorded(self.repo, self.tag, release)
        require(release and release["tag_name"] == self.tag and not release["prerelease"] and
                (not release["draft"] or commit), "expected a stable release or a verified workflow draft")
        assets = {a["name"]: a for a in release["assets"]}
        require(len(assets) == len(release["assets"]), "duplicate release asset")
        for path in self.inputs + self.outputs:
            asset = assets.get(path.name)
            if not asset and path in self.outputs:
                require(release.get("immutable") is not True, f"{self.tag}: immutable release is missing {path}")
                continue
            limit = 256 * 1024 * 1024 if path == self.archive else 1024 * 1024
            require(asset and asset["state"] == "uploaded" and 0 < asset["size"] <= limit
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""),
                    f"missing or invalid asset: {path}")
        require(assets[self.archive.name]["digest"] == "sha256:" + self.expected,
                "release differs from approved archive, refusing to sign")
        return assets

    @staticmethod
    def check(path, assets):
        require(assets[path.name]["digest"] == "sha256:" + sha256(path),
                f"GitHub digest mismatch: {path}")

    def prepare(self):
        require(self.can_sign, "verify-only versions cannot be signed")
        assets = self.snapshot()
        for path in self.inputs + self.outputs:
            if path.name in assets:
                gh("release", "download", self.tag, "--repo", self.repo, "--pattern", path.name)
                self.check(path, assets)
        check_metadata(self.archive, self.expected)
        if self.signature.exists():
            if not self.bundle.exists():
                gh("attestation", "download", self.signature, "--repo", self.repo)
                Path(f"sha256:{sha256(self.signature)}.jsonl").rename(self.bundle)
            return
        require(not self.public.exists() and not self.bundle.exists(), "orphaned signing assets")
        sign(self.archive, self.signature)
        verify_gpg(self.archive, self.signature)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as outputs:
            print(f"signature={self.signature.name}", file=outputs)

    def publish(self, bundle_path):
        require(self.can_sign, "verify-only versions cannot be signed")
        if bundle_path:
            require(not self.bundle.exists(), "refusing to replace an existing attestation")
            shutil.copyfile(bundle_path, self.bundle)
        verify_identity(self.repo, self.signature, self.bundle)
        key = verify_gpg(self.archive, self.signature)
        if self.public.exists():
            require(self.public.read_bytes() == key, "published public key mismatch")
        else:
            self.public.write_bytes(key)
        assets = self.snapshot()
        for path in self.inputs + self.outputs:
            if path.name in assets:
                self.check(path, assets)
        # Never overwrite on a race. Publish the self-contained signature first.
        for path in self.outputs:
            if path.name not in assets:
                gh("release", "upload", self.tag, path.name, "--repo", self.repo)
        assets = self.snapshot()
        for path in self.inputs + self.outputs:
            self.check(path, assets)
        print(f"Verified signed release {self.tag} ({self.expected})")


def audit_package(repo, release, arch, *, commit=None, components=None):
    tag = release["tag_name"]
    name = f"{tag}-linux-{arch}.tar.xz"
    asset = next((a for a in release["assets"] if a["name"] == name), None)
    require(asset and asset.get("digest"), f"missing archive or digest for {name}")
    package = Release(repo, tag.removeprefix("node-"), asset["digest"].removeprefix("sha256:"), arch)
    assets = package.snapshot(release)
    files = package.inputs + package.outputs
    for path in files:
        require(path.name in assets, f"missing {path.name}")
    with tempfile.TemporaryDirectory() as directory:
        options = [arg for path in files for arg in ("--pattern", path.name)]
        gh("release", "download", tag, "--repo", repo, "--dir", directory, *options)
        for path in files:
            package.check(Path(directory) / path, assets)
        verify_download(repo, Path(directory) / name, provenance=True,
                        commit=release["target_commitish"] if release["draft"] else commit)
        if components is not None:
            from component_inventory import collect
            components.append(collect(repo, release, arch, Path(directory) / name, package.expected))


def confirm_lock(repo, release):
    """After publication only GET the same release. Never repeat the PATCH."""
    if repo.casefold() != REPOSITORY:
        return
    tag, release_id = release["tag_name"], release["id"]
    recorded(repo, tag, release)
    if predates_lock(tag, release_id):
        return
    require(type(release_id) is int and release_id > 0, "invalid release id")
    for delay in (0, 1, 2, 4, 8, 15, 30):
        if delay:
            time.sleep(delay)
        try:
            current = json.loads(gh("api", f"repos/{repo}/releases/{release_id}"))
        except (OSError, subprocess.CalledProcessError, ValueError) as error:
            raise ValueError(f"{tag} is already public, lock state unknown. Retry the read-only check.") from error
        require(isinstance(current, dict) and current.get("id") == release_id and current.get("tag_name") == tag and
                current.get("draft") is False and current.get("prerelease") is False,
                f"{tag}: published release identity changed during lock verification")
        if current.get("immutable") is True:
            print(f"Confirmed GitHub release lock for {tag}")
            return
    reason = "still mutable" if current.get("immutable") is False else "lock state unknown"
    raise ValueError(f"{tag} is already public, {reason}. Inspect GitHub release settings. Do not republish.")


def finalize(repo, version, commit):
    """Publish a new workflow draft only after authenticating all twelve files."""
    tag = f"node-{version}"
    release = lookup(repo, tag, commit)
    require(release, f"{tag}: release missing")
    if not release["draft"]:
        confirm_lock(repo, release)
        print(f"{tag} is already public. The read-only audit checks existing releases.")
        return
    release_id = release["id"]
    require(type(release_id) is int and release_id > 0, "invalid release id")
    require(len(release["assets"]) == 12, f"{tag}: incomplete or extra assets")
    for arch in ("x64", "arm64"):
        audit_package(repo, release, arch)

    # Refuse to publish changed assets or a replacement draft. Downloads can
    # change download_count, so compare identifiers, digests and states.
    def snapshot(item):
        return (item["id"], item["draft"], item["name"], item["body"],
                sorted((a["id"], a["name"], a["state"], a["size"], a["digest"]) for a in item["assets"]))

    current = lookup(repo, tag, commit)
    require(current and snapshot(current) == snapshot(release), f"{tag}: draft changed during verification")
    refs = json.loads(gh("api", f"repos/{repo}/git/matching-refs/tags/{tag}"))
    require(not any(ref["ref"] == f"refs/tags/{tag}" for ref in refs), f"{tag}: tag already exists")
    published = json.loads(gh("api", "--method", "PATCH", f"repos/{repo}/releases/{release_id}",
                              "-F", "draft=false", "-f", "make_latest=false"))
    require(published["id"] == release_id and published["tag_name"] == tag and
            not published["draft"] and not published["prerelease"], "unexpected publication result")
    print(f"Published {tag} after verifying both architectures at {commit}")
    confirm_lock(repo, published)


def audit(repo, components_path=None):
    """Read-only. Never execute release contents or authorize a new signature."""
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "invalid repository")
    rules = policy()
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"))
    releases = listed_releases(pages)
    failures, checked = [], 0
    components = [] if components_path is not None else None
    if repo.casefold() == REPOSITORY:
        try:
            tags = release_tags(json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/tags?per_page=100")))
        except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError):
            tags = None  # Still audit the releases and their signatures.
        for code, message in check_history(repo, releases, tags, datetime.now(timezone.utc)):
            if code == "pending":
                print(f"::warning::{message}")
            else:
                failures.append(message)
                print(f"::error::{message}")
    for release in releases:
        tag = release["tag_name"]
        if release["draft"] or not tag.startswith("node-") or not rules.allows_release(tag[5:], verify=True):
            continue
        for arch in ("x64", "arm64"):
            try:
                audit_package(repo, release, arch, components=components)
                checked += 1
            except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.CalledProcessError) as error:
                failures.append(f"{tag} {arch}")
                print(f"::error::{tag} {arch} failed release verification")
                print(f"Verification error: {str(error)!r}", file=sys.stderr)
    message = f"Verified {checked} packages. Failed {len(failures)}."
    print(message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print("### Release audit\n", message, file=summary)
            for target in failures:
                print(f"- {target}", file=summary)
    require(not failures, "invalid or incomplete releases. Inspect the failed targets before retrying.")
    if components_path is not None:
        from component_inventory import write_inventory
        write_inventory(components_path, repo, components)


def main():
    if len(sys.argv) == 3 and sys.argv[1] in ("lookup", "finalize"):
        repo, version, commit = os.environ["GITHUB_REPOSITORY"], sys.argv[2], os.environ["NODE_STAGE_COMMIT"]
        if sys.argv[1] == "lookup":
            release = lookup(repo, f"node-{version}", commit)
            if release:
                print(json.dumps(release))
        else:
            finalize(repo, version, commit)
        return
    if sys.argv[1:] == ["audit"]:
        audit(os.environ["GITHUB_REPOSITORY"])
        return
    if len(sys.argv) == 4 and sys.argv[1:3] == ["audit", "--components"]:
        audit(os.environ["GITHUB_REPOSITORY"], Path(sys.argv[3]))
        return
    if len(sys.argv) == 3 and sys.argv[1] == "inventory":
        from release_inventory_update import prepare
        prepare(os.environ["GITHUB_REPOSITORY"], Path(sys.argv[2]), audit_package)
        return
    if len(sys.argv) == 3 and sys.argv[1] in ("verify", "verify-all"):
        verify_archive(Path(sys.argv[2]).absolute(), provenance=sys.argv[1] == "verify-all")
        return
    require(sys.argv[1:] in (["prepare"], ["publish"]),
            "expected prepare, publish, audit [--components FILE], inventory DIR or verify[-all] ARCHIVE")
    release = Release(os.environ["GITHUB_REPOSITORY"], os.environ["NODE_VERSION"],
                      os.environ["ARCHIVE_SHA256"], os.environ.get("NODE_ARCH", "x64"))
    if sys.argv[1:] == ["prepare"]:
        release.prepare()
    else:
        release.publish(os.environ.get("BUNDLE_PATH"))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Signing check failed: {exc}")
