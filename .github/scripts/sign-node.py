#!/usr/bin/env python3
"""Sign a smoke-tested archive without sharing a key between Actions runs."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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


def verify_identity(repo, signature, bundle):
    # Authenticate the detached signature (including its public key) before
    # trusting it. Binding the name also prevents relabeling another version.
    identity = f"https://github.com/{repo}/.github/workflows/sign-node.yml@refs/heads/main"
    subject = gh("attestation", "verify", signature, "--repo", repo, "--bundle", bundle,
                 "--cert-identity", identity, "--source-ref", "refs/heads/main",
                 "--deny-self-hosted-runners", "--format", "json", "--jq",
                 ".[].verificationResult.statement.subject[].name")
    require(subject == signature.name, "unexpected attestation subject")


def check_metadata(archive, expected):
    checksum = Path(f"{archive}.sha256").read_text(encoding="ascii")
    require(checksum.splitlines() == [f"{expected}  {archive.name}"], "checksum mismatch")
    data = json.loads(Path(f"{archive}.manifest.json").read_bytes())
    require(isinstance(data, dict) and data.get("archive") == archive.name and data.get("distribution") == "full"
            and data.get("sha256") == expected and data.get("npm") is True
            and data.get("npx") is True and data.get("licenses") == ["LICENSE", "LICENSE.npm", "NOTICE"],
            "invalid distribution manifest")


class Release:
    def __init__(self, repo, version, expected):
        require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII), "invalid repository")
        require(re.fullmatch(r"v(22|24|26)\.[0-9]+\.[0-9]+", version), "invalid Node version")
        require(re.fullmatch(r"[0-9a-f]{64}", expected), "expected a lowercase SHA-256")
        self.repo, self.tag, self.expected = repo, f"node-{version}", expected
        self.archive = Path(f"{self.tag}-linux-x64.tar.xz")
        self.inputs = [self.archive, Path(f"{self.archive}.sha256"), Path(f"{self.archive}.manifest.json")]
        self.signature = Path(f"{self.archive}.asc")
        self.bundle = Path(f"{self.signature}.sigstore.json")
        self.public = Path(f"{self.archive}.pub.asc")
        self.outputs = [self.signature, self.bundle, self.public]

    def snapshot(self):
        release = json.loads(gh("api", f"repos/{self.repo}/releases/tags/{self.tag}"))
        require(release["tag_name"] == self.tag and not release["draft"] and not release["prerelease"],
                "expected a published stable release")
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


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "verify":
        archive = Path(sys.argv[2]).absolute()
        require(re.fullmatch(r"node-v(22|24|26)\.[0-9]+\.[0-9]+-linux-x64\.tar\.xz", archive.name),
                "expected the original archive name")
        signature = Path(f"{archive}.asc")
        verify_identity("zackzergzeng/node-static-build-service", signature, Path(f"{signature}.sigstore.json"))
        public = verify_gpg(archive, signature)
        require(Path(f"{archive}.pub.asc").read_bytes() == public, "public key mismatch")
        check_metadata(archive, sha256(archive))
        print(f"Verified {archive.name}")
        return
    require(sys.argv[1:] in (["prepare"], ["publish"]), "expected prepare, publish or verify ARCHIVE")
    release = Release(os.environ["GITHUB_REPOSITORY"], os.environ["NODE_VERSION"],
                      os.environ["ARCHIVE_SHA256"])
    if sys.argv[1:] == ["prepare"]:
        release.prepare()
    else:
        release.publish(os.environ.get("BUNDLE_PATH"))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Signing check failed: {exc}")
