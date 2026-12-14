"""Exercise real OpenPGP operations with GitHub and Sigstore offline doubles."""

import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / ".github/scripts/sign-node.py"
spec = importlib.util.spec_from_file_location("sign_node", script)
signing = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(script.parent), *sys.path]):
    spec.loader.exec_module(signing)

REPO = "example/node-static-build-service"
VERSION = "v24.24.0"


class SigningTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(directory))
        self.enterContext(patch.dict(os.environ, {"GITHUB_OUTPUT": "outputs"}))
        self.enterContext(patch.object(signing, "gh", side_effect=self.github))
        self.files = {}
        self.uploads = []
        self.approved = {}
        self.package(b"approved smoke-tested archive")
        self.release = signing.Release(REPO, VERSION, self.hash)

    def package(self, data, arch="x64"):
        self.hash = hashlib.sha256(data).hexdigest()
        name = f"node-{VERSION}-linux-{arch}.tar.xz"
        self.files[name] = data
        self.files[name + ".sha256"] = f"{self.hash}  {name}\n".encode()
        self.files[name + ".manifest.json"] = json.dumps({
            "archive": name, "sha256": self.hash, "distribution": "full",
            "npm": True, "npx": True, "licenses": ["LICENSE", "LICENSE.npm", "NOTICE"],
        }).encode()

    def github(self, *args):
        if args[0] == "api":
            self.assertEqual(args[1], f"repos/{REPO}/releases/tags/node-{VERSION}")
            return json.dumps({
                "tag_name": f"node-{VERSION}", "draft": False, "prerelease": False,
                "assets": [{"name": k, "size": len(v), "state": "uploaded",
                            "digest": "sha256:" + hashlib.sha256(v).hexdigest()}
                           for k, v in self.files.items()],
            })
        if args[:2] == ("release", "download"):
            name = args[args.index("--pattern") + 1]
            Path(name).write_bytes(self.files[name])
        elif args[:2] == ("release", "upload"):
            self.assertNotIn("--clobber", args)
            self.assertNotIn(args[3], self.files)
            self.files[args[3]] = Path(args[3]).read_bytes()
            self.uploads.append(args[3])
        elif args[:2] == ("attestation", "download"):
            digest = signing.sha256(args[2])
            Path(f"sha256:{digest}.jsonl").write_bytes(self.approved[digest])
        elif args[:2] == ("attestation", "verify"):
            self.assertEqual(args[args.index("--cert-identity") + 1],
                             f"https://github.com/{REPO}/.github/workflows/sign-node.yml@refs/heads/main")
            self.assertEqual(args[args.index("--source-ref") + 1], "refs/heads/main")
            self.assertIn("--deny-self-hosted-runners", args)
            bundle = args[args.index("--bundle") + 1].read_bytes()
            digest = signing.sha256(args[2])
            if self.approved.get(digest) != bundle:
                raise ValueError("untrusted attestation")
            return self.release.signature.name
        else:
            self.fail(args)

    def attest(self):
        self.release.prepare()
        self.assertEqual(Path("outputs").read_text(), f"signature={self.release.signature.name}\n")
        self.approved[signing.sha256(self.release.signature)] = b"verified test bundle"
        Path("bundle").write_bytes(b"verified test bundle")

    def test_reject_bad_input(self):
        with self.assertRaisesRegex(ValueError, "architecture"):
            signing.Release(REPO, VERSION, self.hash, "armv7")
        for version, digest in [("v23.4.5", self.hash), ("v24.1.2\nx", self.hash),
                                (VERSION, "X" * 64), ("../v26.1.0", self.hash)]:
            with self.assertRaises(ValueError):
                signing.Release(REPO, version, digest)

    def test_arm64_signature_is_bound_to_its_own_archive(self):
        original = self.files.copy()
        x64_hash = self.hash
        self.package(b"arm64 smoke-tested archive", "arm64")
        with self.assertRaisesRegex(ValueError, "approved archive"):
            signing.Release(REPO, VERSION, x64_hash, "arm64").prepare()
        self.release = signing.Release(REPO, VERSION, self.hash, "arm64")
        self.attest()
        self.release.publish("bundle")
        self.assertCountEqual(self.uploads, [path.name for path in self.release.outputs])
        self.assertTrue(all("-linux-arm64." in name for name in self.uploads))
        self.assertEqual(original, {name: self.files[name] for name in original})

    def test_reject_other_bytes_even_with_matching_sidecars(self):
        self.package(b"replacement")
        with self.assertRaisesRegex(ValueError, "approved archive"):
            self.release.prepare()
        self.assertFalse(self.uploads)

    def test_reject_incomplete_manifest(self):
        name = self.release.inputs[2].name
        good = json.loads(self.files[name])
        for field, bad in (("licenses", None), ("npm", 1), ("npx", False), ("sha256", self.hash.upper())):
            with self.subTest(field=field):
                data = good.copy()
                if bad is None:
                    del data[field]
                else:
                    data[field] = bad
                self.files[name] = json.dumps(data).encode()
                with self.assertRaisesRegex(ValueError, "manifest"):
                    self.release.prepare()
                self.assertFalse(self.release.signature.exists())

    def test_reject_changed_bytes_before_upload(self):
        self.attest()
        self.package(b"changed after approval")
        with self.assertRaisesRegex(ValueError, "approved archive"):
            self.release.publish("bundle")
        self.assertFalse(self.uploads)

    def test_reject_invalid_proof_even_for_a_good_signature(self):
        self.attest()
        Path("bundle").write_bytes(b"forged")
        with self.assertRaisesRegex(ValueError, "untrusted"):
            self.release.publish("bundle")
        self.assertFalse(self.uploads)

    def test_attestation_must_name_this_signature(self):
        with patch.object(signing, "gh", return_value="node-v22.24.0-linux-x64.tar.xz.asc"):
            with self.assertRaisesRegex(ValueError, "unexpected attestation subject"):
                signing.verify_identity(REPO, self.release.signature, self.release.bundle)

    def test_no_resigning_orphaned_public_key(self):
        self.files[self.release.public.name] = b"orphaned key"
        with self.assertRaisesRegex(ValueError, "orphaned"):
            self.release.prepare()
        self.assertFalse(self.release.signature.exists())

    def test_reject_bad_signature_and_wrong_file(self):
        self.attest()
        self.release.archive.write_bytes(b"other bytes")
        with self.assertRaises(subprocess.CalledProcessError):
            signing.verify_gpg(self.release.archive, self.release.signature)
        self.release.signature.write_bytes(b"invalid")
        with self.assertRaises(subprocess.CalledProcessError):
            signing.verify_gpg(self.release.archive, self.release.signature)

    def test_publish_retry_and_resume_from_signature(self):
        self.attest()
        before = self.files.copy()
        self.release.publish("bundle")
        self.assertEqual(self.uploads, [p.name for p in self.release.outputs])
        for name, data in before.items():
            self.assertEqual(self.files[name], data)
        complete = self.files.copy()
        with patch.object(signing, "sign", side_effect=AssertionError("resigned")):
            for count in (3, 1, 2):
                for path in self.release.outputs[count:]:
                    del self.files[path.name]
                self.uploads.clear()
                with tempfile.TemporaryDirectory() as d, contextlib.chdir(d):
                    self.release.prepare()
                    self.release.publish(None)
                self.assertEqual(self.uploads, [p.name for p in self.release.outputs[count:]])
                self.assertEqual(self.files, complete)

    def test_reject_conflicting_key(self):
        self.attest()
        self.files[self.release.public.name] = b"unexpected public key"
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.release.publish("bundle")
        self.assertFalse(self.uploads)


if __name__ == "__main__":
    unittest.main()
