"""Exercise real OpenPGP operations with GitHub and Sigstore offline doubles."""

import contextlib
import hashlib
import importlib.util
import io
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
    import component_inventory
    from node_policy import Policy
    from node_release_inventory import BEFORE_LOCK, HISTORY

REPO = "example/node-static-build-service"
VERSION = "v24.24.0"
FIXTURE = Path(__file__).resolve().parent / "fixtures/node-workflow/release-policy.json"


class SigningTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(directory))
        self.enterContext(patch.dict(os.environ, {"GITHUB_OUTPUT": "outputs"}))
        self.enterContext(patch.object(signing, "policy", return_value=Policy(json.loads(FIXTURE.read_bytes()))))
        self.enterContext(patch.object(signing, "gh", side_effect=self.github))
        self.files = {}
        self.uploads = []
        self.approved = {}
        self.provenance = []
        self.package(b"approved smoke-tested archive")
        self.release = signing.Release(REPO, VERSION, self.hash)

    def package(self, data, arch="x64", version=VERSION):
        self.hash = hashlib.sha256(data).hexdigest()
        name = f"node-{version}-linux-{arch}.tar.xz"
        self.files[name] = data
        self.files[name + ".sha256"] = f"{self.hash}  {name}\n".encode()
        self.files[name + ".manifest.json"] = json.dumps({
            "archive": name, "sha256": self.hash, "distribution": "full",
            "npm": True, "npx": True, "licenses": ["LICENSE", "LICENSE.npm", "NOTICE"],
        }).encode()

    def github(self, *args):
        if args[0] == "api":
            if args[1] == f"repos/{REPO}/attestations/sha256:{self.hash}":
                return json.dumps({"attestations": self.provenance})
            self.assertEqual(args[1], f"repos/{REPO}/releases/tags/node-{VERSION}")
            return json.dumps({
                "tag_name": f"node-{VERSION}", "draft": False, "prerelease": False,
                "assets": [{"name": k, "size": len(v), "state": "uploaded",
                            "digest": "sha256:" + hashlib.sha256(v).hexdigest()}
                           for k, v in self.files.items()],
            })
        if args[:2] == ("release", "download"):
            directory = Path(args[args.index("--dir") + 1]) if "--dir" in args else Path(".")
            for i, option in enumerate(args):
                if option == "--pattern":
                    name = args[i + 1]
                    (directory / name).write_bytes(self.files[name])
        elif args[:2] == ("release", "upload"):
            self.assertNotIn("--clobber", args)
            self.assertNotIn(args[3], self.files)
            self.files[args[3]] = Path(args[3]).read_bytes()
            self.uploads.append(args[3])
        elif args[:2] == ("attestation", "download"):
            digest = signing.sha256(args[2])
            Path(f"sha256:{digest}.jsonl").write_bytes(self.approved[digest])
        elif args[:2] == ("attestation", "verify"):
            workflow = "publish-node" if args[2].name.endswith(".tar.xz") else "sign-node"
            self.assertEqual(args[args.index("--cert-identity") + 1],
                             f"https://github.com/{REPO}/.github/workflows/{workflow}.yml@refs/heads/main")
            self.assertEqual(args[args.index("--source-ref") + 1], "refs/heads/main")
            self.assertIn("--deny-self-hosted-runners", args)
            bundle = args[args.index("--bundle") + 1].read_bytes()
            digest = signing.sha256(args[2])
            if self.approved.get(digest) != bundle:
                raise ValueError("untrusted attestation")
            return args[2].name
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

    def test_new_revision_is_the_only_signable_target_and_has_no_legacy_exception(self):
        signing.policy.return_value = Policy({**json.loads(FIXTURE.read_bytes()), "rebuilds": {VERSION: 2}})
        previous = signing.Release(REPO, VERSION, self.hash)
        with self.assertRaisesRegex(ValueError, "verify-only"):
            previous.prepare()
        current = signing.Release(REPO, VERSION + "-r2", self.hash)
        self.assertTrue(current.can_sign)
        self.assertEqual(current.tag, f"node-{VERSION}-r2")
        self.assertNotIn(current.archive.name, signing.LEGACY_X64)
        with patch.object(sys, "argv", ["sign-node.py", "verify-all", current.archive.name]), \
                patch.object(signing, "verify_download") as verify:
            signing.main()
            verify.assert_called_once_with(signing.REPOSITORY, current.archive.absolute(), provenance=True, commit=None)
        signing.gh.assert_not_called()
        with self.assertRaisesRegex(ValueError, "invalid Node version"):
            signing.Release(REPO, VERSION + "-r3", self.hash)

    def test_retirement_warns_only_after_success_and_never_permits_signing(self):
        rules = signing.policy.return_value
        rules.retirements[VERSION] = "v24.25.0-r2"
        rules.rebuilds[VERSION] = 2
        for version in (VERSION, VERSION + "-r2"):
            package = signing.Release(REPO, version, self.hash)
            with self.assertRaisesRegex(ValueError, "verify-only"):
                package.prepare()
            with self.assertRaisesRegex(ValueError, "verify-only"):
                package.publish(None)
            with self.assertRaisesRegex(ValueError, "unapproved"):
                signing.lookup(REPO, package.tag, "a" * 40)
            with (patch.object(signing, "verify_download") as verify,
                  contextlib.redirect_stderr(io.StringIO()) as warning):
                verify.side_effect = ValueError("bad signature")
                with self.assertRaisesRegex(ValueError, "bad signature"):
                    signing.verify_archive(package.archive, provenance=True)
                self.assertEqual(warning.getvalue(), "")
                verify.side_effect = None
                signing.verify_archive(package.archive, provenance=True)
                self.assertIn(f"node-{VERSION} is retired", warning.getvalue())
                self.assertIn("/releases/tag/node-v24.25.0-r2", warning.getvalue())
        signing.gh.assert_not_called()

    def test_only_a_recorded_newer_revision_triggers_a_same_source_migration(self):
        signing.policy.return_value.rebuilds[VERSION] = 3
        records = {f"node-{VERSION}": {}}
        with (patch.object(signing, "RELEASES", records), patch.object(signing, "verify_download"),
              contextlib.redirect_stderr(io.StringIO()) as warning):
            signing.verify_archive(self.release.archive, provenance=True)
            self.assertEqual(warning.getvalue(), "")
            records[f"node-{VERSION}-r2"] = {}
            signing.verify_archive(self.release.archive, provenance=True)
            signing.verify_archive(Path(f"node-{VERSION}-r2-linux-arm64.tar.xz"), provenance=True)
            signing.verify_archive(Path(f"node-{VERSION}-r3-linux-arm64.tar.xz"), provenance=True)
            self.assertEqual(warning.getvalue().count("Migrate to"), 1)
            self.assertIn(f"/releases/tag/node-{VERSION}-r2", warning.getvalue())
        signing.gh.assert_not_called()

    def test_new_revision_checks_the_locked_commit_and_both_proofs_without_changing_policy(self):
        commit, version = "a" * 40, VERSION + "-r2"
        tag = "node-" + version
        data = {**json.loads(FIXTURE.read_bytes()), "rebuilds": {VERSION: 2}}
        self.package(b"revised package", "arm64", version)
        archive = Path(tag + "-linux-arm64.tar.xz")
        for name, content in self.files.items():
            if name.startswith(tag):
                Path(name).write_bytes(content)
        signature = Path(f"{archive}.asc")
        signing.sign(archive, signature)
        Path(f"{archive}.pub.asc").write_bytes(signing.verify_gpg(archive, signature))
        Path(f"{signature}.sigstore.json").write_bytes(b"signature bundle")
        self.approved[signing.sha256(signature)] = b"signature bundle"
        self.approved[self.hash] = b'{"test": true}\n'
        self.provenance.append({"bundle": {"test": True}})
        release = dict(tag_name=tag, immutable=True, draft=False, prerelease=False,
                       target_commitish=commit, published_at="2026-12-22T01:00:00Z")
        reads = {
            (f"repos/{REPO}/releases/tags/{tag}",): json.dumps(release),
            (f"repos/{REPO}/commits/refs/tags/{tag}", "--jq", ".sha"): commit,
            (f"repos/{REPO}/contents/.github/scripts/release-policy.json?ref={commit}",
             "-H", "Accept: application/vnd.github.raw+json"): json.dumps(data),
        }
        proofs = []

        def api(*args):
            if args[:3] == ("api", "--hostname", "github.com"):
                return reads[args[3:]]
            if args[:2] == ("attestation", "verify"):
                self.assertEqual(args[args.index("--source-digest") + 1], commit)
                proofs.append(args[2].name)
            return self.github(*args)

        signing.gh.side_effect = api
        with patch.object(signing, "REPOSITORY", REPO), patch.dict(os.environ, GITHUB_REPOSITORY="other/repo"):
            for command in ("verify", "verify-all"):
                with patch.object(sys, "argv", ["sign-node.py", command, str(archive)]):
                    signing.main()
            self.assertEqual(proofs, [signature.name, signature.name, archive.name])
            self.provenance.clear()
            with self.assertRaisesRegex(ValueError, "missing archive provenance"):
                signing.verify_archive(archive, provenance=True)
            Path(f"{signature}.sigstore.json").write_bytes(b"forged")
            with self.assertRaisesRegex(ValueError, "untrusted attestation"):
                signing.verify_archive(archive, provenance=False)
        self.assertFalse(signing.policy().rebuilds)
        with self.assertRaisesRegex(ValueError, "invalid Node version"):
            signing.Release(REPO, version, self.hash)
        self.assertFalse(self.uploads)

    def test_revision_lookup_fails_closed_before_trusting_any_download(self):
        tag, commit = f"node-{VERSION}-r2", "b" * 40
        archive = Path(tag + "-linux-x64.tar.xz")
        release = dict(tag_name=tag, immutable=True, draft=False, prerelease=False,
                       target_commitish=commit, published_at="2026-12-22T01:00:00Z")
        verify = self.enterContext(patch.object(signing, "verify_download"))
        for version in ("v28.0.0-r2", "v24.01.0-r2", "v24.1.0-rc.1", VERSION + "-r1", VERSION + "-r02",
                        VERSION + "-r10000", VERSION + "-r2-r3", VERSION + "-r0"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                signing.verify_archive(Path(f"node-{version}-linux-x64.tar.xz"), provenance=True)
        signing.gh.assert_not_called()
        for change in ({"tag_name": tag + "1"}, {"draft": True}, {"immutable": 1}, {"immutable": False},
                       {"prerelease": True}, {"published_at": None}, {"target_commitish": "main"}):
            signing.gh.side_effect = [json.dumps(release | change)]
            with self.subTest(change=change), self.assertRaises(ValueError):
                signing.verify_archive(archive, provenance=True)
        wrong = {**json.loads(FIXTURE.read_bytes()), "rebuilds": {VERSION: 3}}
        for responses in (["c" * 40], [commit, json.dumps(wrong)], [commit, FIXTURE.read_text()],
                          [commit, '{"rebuilds":{},"rebuilds":{}}'], [commit, "invalid JSON"]):
            signing.gh.side_effect = [json.dumps(release), *responses]
            with self.subTest(responses=responses), self.assertRaises(ValueError):
                signing.verify_archive(archive, provenance=True)
        signing.gh.side_effect = subprocess.CalledProcessError(1, "gh")
        with self.assertRaises(subprocess.CalledProcessError):
            signing.verify_archive(archive, provenance=True)
        verify.assert_not_called()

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

    def test_audit_authenticates_all_six_files_and_both_proofs_without_uploads(self):
        self.attest()
        self.release.publish("bundle")
        self.uploads.clear()
        bundle = {"verified": self.hash}
        self.approved[self.hash] = (json.dumps(bundle) + "\n").encode()
        self.provenance.append({"bundle": bundle})

        def snapshot():
            return json.loads(self.github("api", f"repos/{REPO}/releases/tags/node-{VERSION}"))

        good = snapshot()
        signing.policy.return_value = Policy({"tracked_majors": [28], "verify_only_majors": [24],
                                              "regression_version": "v28.0.0"})
        signing.audit_package(REPO, good, "x64")
        # Only authenticated bytes are passed to the optional reader. The
        # existing download must still be present while the reader runs.
        rows = []
        with patch.object(component_inventory, "collect",
                          side_effect=lambda repo, r, a, path, h: (a, path.is_file(), h)) as collect:
            signing.audit_package(REPO, good, "x64", components=rows)
            self.assertEqual(rows, [("x64", True, self.hash)])
            with patch.object(signing, "verify_download", side_effect=ValueError("bad proof")), \
                    self.assertRaisesRegex(ValueError, "bad proof"):
                signing.audit_package(REPO, good, "x64", components=rows)
            collect.assert_called_once()
        # Inventory registration must bind both proofs to the peeled public tag.
        signing.gh.reset_mock()
        signing.audit_package(REPO, good, "x64", commit="a" * 40)
        proofs = [c.args for c in signing.gh.call_args_list if c.args[:2] == ("attestation", "verify")]
        self.assertEqual([args[args.index("--source-digest") + 1] for args in proofs], ["a" * 40] * 2)
        with patch.object(sys, "argv", ["sign-node.py", "verify-all", str(self.release.archive)]), \
                patch.object(signing, "REPOSITORY", REPO):
            signing.main()
        retired = signing.Release(REPO, VERSION, self.hash)
        with self.assertRaisesRegex(ValueError, "verify-only"):
            retired.prepare()
        with self.assertRaisesRegex(ValueError, "verify-only"):
            retired.publish(None)
        for path in self.release.inputs + self.release.outputs:
            with self.subTest(name=path.name), patch.dict(self.files):
                del self.files[path.name]
                with self.assertRaisesRegex(ValueError, "missing"):
                    signing.audit_package(REPO, snapshot(), "x64")
                self.files[path.name] = b"changed"
                with self.assertRaisesRegex(ValueError, "GitHub digest mismatch"):
                    signing.audit_package(REPO, good, "x64")

        for path, error in ((self.release.public, "public key mismatch"),
                            (self.release.bundle, "untrusted attestation"),
                            (self.release.inputs[1], "checksum mismatch")):
            with self.subTest(name=path.name), patch.dict(self.files, {path.name: b"other bytes"}):
                with self.assertRaisesRegex(ValueError, error):
                    signing.audit_package(REPO, snapshot(), "x64")
        self.provenance.clear()
        with self.assertRaisesRegex(ValueError, "missing archive provenance"):
            signing.audit_package(REPO, good, "x64")
        self.provenance.append({"bundle": {"other": self.hash}})
        with self.assertRaisesRegex(ValueError, "untrusted attestation"):
            signing.audit_package(REPO, good, "x64")
        self.assertFalse(self.uploads)

    def test_legacy_exception_is_bound_to_the_original_repo_filename_and_hash(self):
        self.attest()
        self.release.publish("bundle")
        archive = self.release.archive
        with patch.object(signing, "REPOSITORY", REPO), patch.dict(signing.LEGACY_X64, {archive.name: self.hash}):
            signing.verify_download(REPO, archive, provenance=True)
            signing.LEGACY_X64[archive.name] = "0" * 64
            with self.assertRaisesRegex(ValueError, "missing archive provenance"):
                signing.verify_download(REPO, archive, provenance=True)
        with patch.dict(signing.LEGACY_X64, {archive.name: self.hash}):
            with self.assertRaisesRegex(ValueError, "missing archive provenance"):
                signing.verify_download(REPO, archive, provenance=True)


    def test_workflow_draft_requires_both_signatures_and_commit_bound_provenance_before_one_patch(self):
        commit = "a" * 40
        self.enterContext(patch.dict(os.environ, NODE_STAGE_COMMIT=commit))
        tag = self.release.tag
        published, proofs, checks = [], {}, []
        draft = {"id": 42, "draft": True, "name": "example", "target_commitish": commit,
                 "body": f"<!-- node-static-build-service {tag} {commit} -->"}

        def api(*args):
            if args[:3] == ("api", "--paginate", "--slurp"):
                snapshot = json.loads(self.github("api", f"repos/{REPO}/releases/tags/{tag}"))
                for i, asset in enumerate(snapshot["assets"]):
                    asset["id"] = i + 1
                return json.dumps([[], [snapshot | draft]])
            if args[:3] == ("api", "--method", "PATCH"):
                self.assertEqual(args[3:], (f"repos/{REPO}/releases/42", "-F", "draft=false", "-f", "make_latest=false"))
                published.append(tag)
                draft["draft"] = False
                return json.dumps(draft | {"tag_name": tag, "prerelease": False})
            if args == ("api", f"repos/{REPO}/git/matching-refs/tags/{tag}"):
                return "[]"
            if args[0] == "api" and "/attestations/sha256:" in args[1]:
                digest = args[1].split(":")[-1]
                return json.dumps({"attestations": proofs.get(digest, [])})
            if args[:2] == ("attestation", "verify") and "--source-digest" in args:
                self.assertEqual(args[args.index("--source-digest") + 1], commit)
                checks.append(args[2].name)
            return self.github(*args)

        signing.gh.side_effect = api
        for arch in ("x64", "arm64"):
            if arch == "arm64":
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    signing.finalize(REPO, VERSION, commit)
                self.package(b"arm64 static", arch)
                self.release = signing.Release(REPO, VERSION, self.hash, arch)
            with tempfile.TemporaryDirectory() as d, contextlib.chdir(d):
                self.attest()
                self.release.publish("bundle")
            if arch == "arm64":
                with self.assertRaisesRegex(ValueError, "missing archive provenance"):
                    signing.finalize(REPO, VERSION, commit)
            proof = {"verified": self.hash}
            proofs[self.hash] = [{"bundle": proof}]
            self.approved[self.hash] = (json.dumps(proof) + "\n").encode()
        with self.assertRaisesRegex(ValueError, "different build commit"):
            signing.finalize(REPO, VERSION, "b" * 40)
        with patch.dict(draft, body="unrelated draft"), self.assertRaisesRegex(ValueError, "unrelated draft"):
            signing.finalize(REPO, VERSION, commit)
        with patch.dict(self.files, extra=b"unexpected"), self.assertRaisesRegex(ValueError, "extra assets"):
            signing.finalize(REPO, VERSION, commit)
        with patch.object(signing, "audit_package", side_effect=lambda *_: draft.update(name="changed")):
            with self.assertRaisesRegex(ValueError, "changed"):
                signing.finalize(REPO, VERSION, commit)
        self.assertFalse(published)
        checks.clear()
        signing.finalize(REPO, VERSION, commit)
        self.assertCountEqual(checks, [name for name in self.files if name.endswith((".tar.xz", ".tar.xz.asc"))])
        signing.finalize(REPO, VERSION, commit)
        self.assertEqual(published, [tag])

    def test_reject_ambiguous_draft_and_existing_tag(self):
        commit, tag = "a" * 40, self.release.tag
        release = {"id": 45, "draft": True, "name": "test", "tag_name": tag,
                   "prerelease": False, "target_commitish": commit,
                   "body": f"<!-- node-static-build-service {tag} {commit} -->",
                   "assets": [{"id": i, "name": str(i), "state": "uploaded", "size": 1,
                               "digest": self.hash} for i in range(12)]}
        signing.gh.side_effect = [json.dumps([[release], [release]])]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            signing.finalize(REPO, VERSION, commit)
        signing.gh.side_effect = [json.dumps([[release]])] * 2 + [json.dumps([{"ref": f"refs/tags/{tag}"}])]
        with patch.object(signing, "audit_package"), self.assertRaisesRegex(ValueError, "tag already exists"):
            signing.finalize(REPO, VERSION, commit)

    def test_publish_once_then_only_read_the_same_release_until_immutable(self):
        repo, tag, commit = signing.REPOSITORY, "node-v26.99.0", "a" * 40
        draft = {"id": 42, "tag_name": tag, "target_commitish": commit, "draft": True, "prerelease": False,
                 "name": "test", "body": f"<!-- node-static-build-service {tag} {commit} -->",
                 "assets": [{"id": i, "name": str(i), "state": "uploaded", "size": 1,
                             "digest": self.hash} for i in range(12)]}
        public = dict(draft, draft=False, immutable=False)
        locked = dict(public, immutable=True)
        signing.gh.side_effect = map(json.dumps, ([[draft]], [[draft]], [], public, public, locked,
                                                  [[locked]], locked))
        with (patch.object(signing, "audit_package") as audit, patch.object(signing.time, "sleep") as sleep,
              contextlib.redirect_stdout(io.StringIO())):
            signing.finalize(repo, "v26.99.0", commit)
            signing.finalize(repo, "v26.99.0", commit)
        self.assertEqual([call.args[-1] for call in audit.call_args_list], ["x64", "arm64"])
        calls = [call.args for call in signing.gh.call_args_list]
        self.assertEqual([call for call in calls if "--method" in call], [
            ("api", "--method", "PATCH", f"repos/{repo}/releases/42", "-F", "draft=false", "-f", "make_latest=false")])
        self.assertEqual([calls[4], calls[5], calls[7]], [("api", f"repos/{repo}/releases/42")] * 3)
        sleep.assert_called_once_with(1)

    def test_lock_deadline_and_unreadable_or_changed_release_fail_without_writes(self):
        repo = signing.REPOSITORY
        public = {"id": 42, "tag_name": "node-v26.99.0", "draft": False, "prerelease": False}
        for state, error in (({}, "unknown"), ({"immutable": False}, "still mutable")):
            with (patch.object(signing, "gh", return_value=json.dumps(public | state)) as read,
                  patch.object(signing.time, "sleep") as sleep, self.assertRaisesRegex(ValueError, error)):
                signing.confirm_lock(repo, public)
            self.assertEqual([c.args for c in read.call_args_list], [("api", f"repos/{repo}/releases/42")] * 7)
            self.assertEqual(sum(c.args[0] for c in sleep.call_args_list), 60)
        for response, error in ((json.dumps(dict(public, id=43, immutable=True)), "identity changed"),
                                (subprocess.CalledProcessError(1, "gh"), "unknown")):
            with (patch.object(signing, "gh", side_effect=[response]) as read,
                  self.assertRaisesRegex(ValueError, error)):
                signing.confirm_lock(repo, public)
            read.assert_called_once_with("api", f"repos/{repo}/releases/42")

    def test_cannot_recreate_a_recorded_release_or_sign_missing_locked_assets(self):
        tag = "node-v26.15.1"
        signing.gh.side_effect = ["[[]]", json.dumps([[{"id": 42, "tag_name": tag, "draft": False,
                                                        "prerelease": False, "immutable": True}]])]
        for error in ("missing release", "release ID"):
            with self.assertRaisesRegex(ValueError, error):
                signing.lookup(signing.REPOSITORY, tag, "a" * 40)
        signing.confirm_lock(signing.REPOSITORY, {"tag_name": tag, "draft": False, "prerelease": False,
                                                 "id": HISTORY[tag][0], "immutable": False})
        self.assertEqual(signing.gh.call_count, 2)
        snapshot = json.loads(self.github("api", f"repos/{REPO}/releases/tags/node-{VERSION}"))
        signing.gh.side_effect = [json.dumps(dict(snapshot, immutable=True))]
        with patch.object(signing, "sign") as sign, self.assertRaisesRegex(ValueError, "immutable"):
            self.release.prepare()
        sign.assert_not_called()

    def test_audit_reports_failure_after_checking_later_pages_and_architectures(self):
        signing.policy.return_value.retirements["v26.15.0"] = "v26.15.1"
        originals = {tag: item for tag, item in HISTORY.items() if item[0] in BEFORE_LOCK}
        self.enterContext(patch.dict(HISTORY, originals, clear=True))
        pages = [[{"draft": False, "prerelease": False, "tag_name": tag, "id": number, "immutable": False}]
                 for tag, (number, _) in HISTORY.items() if tag != "node-v26.15.1"]
        tags = [[{"name": tag, "commit": {"sha": sha}} for tag, (_, sha) in HISTORY.items()]]
        with (patch.object(signing, "gh", side_effect=[json.dumps(pages), json.dumps(tags)]),
              patch.dict(os.environ, GITHUB_STEP_SUMMARY="summary"),
              patch.object(signing, "audit_package", side_effect=[ValueError("bad")] + [None] * 5) as check,
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
              self.assertRaisesRegex(ValueError, "incomplete releases")):
            signing.audit(signing.REPOSITORY, Path("components.json"))
        self.assertFalse(Path("components.json").exists())
        self.assertEqual([c.args[-1] for c in check.call_args_list], ["x64", "arm64"] * 3)
        self.assertEqual([c.args[-1] for c in check.call_args_list
                          if c.args[1]["tag_name"] == "node-v26.15.0"], ["x64", "arm64"])
        summary = Path("summary").read_text()
        self.assertIn("Verified 5 packages. Failed 2.", summary)
        self.assertIn("node-v22.24.0 x64", summary)
        self.assertIn("node-v26.15.1 missing release", summary)
        self.assertEqual(len(signing.LEGACY_X64), 3)
        self.assertNotIn("node-v26.15.1-linux-x64.tar.xz", signing.LEGACY_X64)


if __name__ == "__main__":
    unittest.main()
