#!/usr/bin/env python3
"""Sign a smoke-tested archive or independently audit published Node releases."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from node_metadata import check_metadata, sha256
from node_policy import policy

REPOSITORY = "zackzergzeng/node-static-build-service"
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


def lookup(repo, tag, commit):
    """The public tag endpoint omits drafts. A write-scoped caller sees both."""
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "invalid repository")
    require(tag.startswith("node-") and policy().allows_release(tag[5:]), "unapproved release")
    require(re.fullmatch(r"[0-9a-f]{40}", commit), "expected the workflow commit")
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"))
    matches = [item for page in pages for item in page if item["tag_name"] == tag]
    require(len(matches) <= 1, f"ambiguous release for {tag}")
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
        require(release and release["tag_name"] == self.tag and not release["prerelease"] and
                (not release["draft"] or commit), "expected a stable release or a verified workflow draft")
        assets = {a["name"]: a for a in release["assets"]}
        require(len(assets) == len(release["assets"]), "duplicate release asset")
        for path in self.inputs + self.outputs:
            asset = assets.get(path.name)
            if not asset and path in self.outputs:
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


def audit_package(repo, release, arch):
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
                        commit=release["target_commitish"] if release["draft"] else None)


def finalize(repo, version, commit):
    """Publish a new workflow draft only after authenticating all twelve files."""
    tag = f"node-{version}"
    release = lookup(repo, tag, commit)
    require(release, f"{tag}: release missing")
    if not release["draft"]:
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


def audit(repo):
    """Read-only. Never execute release contents or authorize a new signature."""
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "invalid repository")
    rules = policy()
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/releases?per_page=100"))
    failures, checked = [], 0
    # A deleted release would otherwise disappear from the list being checked.
    required = {name.split("-linux-")[0] for name in LEGACY_X64} if repo == REPOSITORY else set()
    for page in pages:
        for release in page:
            tag = release["tag_name"]
            if release["draft"] or not tag.startswith("node-") or not rules.allows_release(tag[5:], verify=True):
                continue
            required.discard(tag)
            for arch in ("x64", "arm64"):
                try:
                    audit_package(repo, release, arch)
                    checked += 1
                except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
                    failures.append(f"{tag} {arch}")
                    print(f"::error::{tag} {arch} failed release verification")
                    print(f"Verification error: {error}", file=sys.stderr)
    for tag in sorted(required):
        failures.append(f"{tag} missing release")
        print(f"::error::Missing published release {tag}")
    message = f"Verified {checked} packages. Failed {len(failures)}."
    print(message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print("### Release audit\n", message, file=summary)
            for target in failures:
                print(f"- {target}", file=summary)
    require(not failures, "invalid or incomplete releases. Inspect the failed targets before retrying.")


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
    if len(sys.argv) == 3 and sys.argv[1] in ("verify", "verify-all"):
        archive = Path(sys.argv[2]).absolute()
        match = re.fullmatch(r"node-(v[^-]+(?:-r[0-9]+)?)-linux-(?:x64|arm64)\.tar\.xz", archive.name)
        require(match and policy().allows_release(match[1], verify=True),
                "expected the original archive name")
        verify_download(REPOSITORY, archive, provenance=sys.argv[1] == "verify-all")
        return
    require(sys.argv[1:] in (["prepare"], ["publish"]), "expected prepare, publish, audit, verify or verify-all ARCHIVE")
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
