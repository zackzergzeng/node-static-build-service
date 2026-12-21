"""Exercise read-only inventory preparation and the optional proposal writer offline."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import release_inventory_pr as writer
import release_inventory_update as update
from node_release_inventory import BEFORE_LOCK, RELEASES, REPOSITORY
from release_health import SUFFIXES

TAG, COMMIT = "node-v26.98.1", "a" * 40
SERVICE = "0.98.1"
BASE = "b" * 40


def release(tag, number):
    return dict(id=number, tag_name=tag, draft=False, prerelease=False, immutable=number not in BEFORE_LOCK,
                published_at="2026-12-19T06:12:47Z")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output, self.directory = self.root / "output", self.root / "verified"
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(self.output), GITHUB_STEP_SUMMARY=""))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.records = {tag: release(tag, entry["id"]) for tag, entry in RELEASES.items()}
        self.tags = {tag: entry["commit"] for tag, entry in RELEASES.items()}
        self.node = release(TAG, 301)
        self.node["assets"] = [
            dict(name=f"{TAG}-linux-{arch}.tar.xz{suffix}", id=n, state="uploaded", size=10, digest="sha256:" + "c"*64)
            for n, (arch, suffix) in enumerate(((a, s) for a in ("x64", "arm64") for s in SUFFIXES), 1)]
        self.audit = Mock()
        self.enterContext(patch.object(update, "get", side_effect=self.get))
        self.enterContext(patch.object(update, "git", side_effect=self.git))

    def get(self, repo, path, *, pages):
        self.assertEqual(repo, REPOSITORY)
        self.assertTrue(pages)
        if path == "releases?per_page=100":
            return [list(self.records.values())[:1], list(self.records.values())[1:]]
        self.assertEqual(path, "tags?per_page=100")
        return [[dict(name=t, commit={"sha": c})] for t, c in self.tags.items()]

    def git(self, *args):
        if args == ("rev-list", "--first-parent", "HEAD"):
            return BASE + "\n" + COMMIT
        self.assertEqual(args, ("show", self.tags[TAG] + ":Dockerfile"))
        return "ARG ALPINE_VERSION=3.25.1@sha256:" + "c"*64 + "\nARG MUSL_VERSION=1.2.6-r8"

    def add(self):
        self.records.update({TAG: self.node, SERVICE: release(SERVICE, 302)})
        self.tags.update({TAG: COMMIT, SERVICE: BASE})

    def prepare(self):
        update.prepare(REPOSITORY, self.directory, self.audit)

    def test_no_duplicate_registration_or_ineligible_releases(self):
        for tag, flags in (("node-v26.98.2", {"draft": True}), ("node-v26.98.3", {"prerelease": True}),
                           ("0.98.5-rc.1", {}), ("../x", {})):
            self.records[tag] = release(tag, 500) | flags
        self.prepare()
        self.audit.assert_not_called()
        self.assertFalse(self.directory.exists() or self.output.exists())

    def test_reviewable_patch_is_bound_to_both_architectures_at_the_tag_commit(self):
        self.add()
        self.prepare()
        self.assertEqual(self.audit.call_args_list,
                         [call(REPOSITORY, self.node, arch, commit=COMMIT) for arch in ("x64", "arm64")])
        self.assertRegex(self.output.read_text(), r"^proposal=[0-9a-f]{64}\n$")
        original = self.root / update.PATH
        original.parent.mkdir(parents=True)
        original.write_bytes(update.INVENTORY.read_bytes())
        subprocess.check_call(["git", "apply", self.directory / "inventory.patch"], cwd=self.root)
        self.assertEqual(original.read_bytes(), (self.directory / update.INVENTORY.name).read_bytes())
        self.assertEqual(json.loads(original.read_bytes()), RELEASES | {
            TAG: dict(id=301, commit=COMMIT, alpine="3.25", musl="1.2.6-r8"),
            SERVICE: dict(id=302, commit=BASE)})

    def test_no_proposal_on_partial_proofs_or_metadata_changes(self):
        self.add()
        self.audit.side_effect = [None, ValueError("missing arm64 proof")]
        with self.assertRaisesRegex(ValueError, "arm64"):
            self.prepare()
        for record, change in ((self.node, {"id": 305}), (self.tags, {TAG: BASE}),
                               (self.node["assets"][0], {"digest": "sha256:" + "d"*64})):
            with self.subTest(change=change), patch.dict(record):
                self.audit.side_effect = lambda *args, **kwargs: record.update(change)
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertFalse(self.directory.exists() or self.output.exists())

    def test_no_proposal_on_unknown_locks_incomplete_assets_or_untrusted_commits(self):
        self.add()
        for record, change in ((self.node, {"immutable": None}), (self.node, {"immutable": False}),
                               (self.node, {"assets": self.node["assets"][:-1]}), (self.node, {"id": 302}),
                               (self.tags, {TAG: "d"*40}), (self.tags, {SERVICE: "bad"}),
                               (self.records["0.1.0"], {"id": 700})):
            with self.subTest(change=change), patch.dict(record, change), self.assertRaises(ValueError):
                self.prepare()
        with self.assertRaises(ValueError):
            update.candidates("someone/another-repo")
        self.audit.assert_not_called()
        self.assertFalse(self.directory.exists() or self.output.exists())

    def test_lock_grace_defers_unlocked_release(self):
        self.add()
        self.node.update(immutable=False, published_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.prepare()
        self.audit.assert_not_called()
        self.assertEqual(set(json.loads((self.directory / update.INVENTORY.name).read_bytes())) - RELEASES.keys(),
                         {SERVICE})


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, GITHUB_STEP_SUMMARY=""))
        self.digest = "c" * 64
        self.branch = writer.PREFIX + self.digest[:20]
        self.base = BASE
        self.open, self.prior, self.refs = [], [], []
        self.parent = dict(parents=[{"sha": BASE}], tree={"sha": "new-tree"})
        self.changes = {SERVICE: dict(id=302, commit=BASE)}
        self.enterContext(patch.object(writer, "git", return_value=BASE))
        self.enterContext(patch.object(writer, "get", side_effect=self.get))
        self.enterContext(patch.object(writer, "candidates", return_value=(self.changes, {}, self.digest)))
        self.create = self.enterContext(patch.object(writer, "create", side_effect=self.post))

    def get(self, repo, path, **kwargs):
        self.assertEqual(repo, REPOSITORY)
        return {"git/ref/heads/main": {"object": {"sha": self.base}},
                "pulls?state=open&base=main&per_page=100": [self.open],
                f"pulls?state=all&base=main&head={repo.split('/')[0]}:{self.branch}": self.prior,
                f"git/matching-refs/heads/{self.branch}": self.refs,
                "git/commits/new-commit": self.parent}[path]

    def post(self, repo, path, payload):
        self.assertEqual(repo, REPOSITORY)
        return {"git/trees": {"sha": "new-tree"}, "git/commits": {"sha": "new-commit"},
                "git/refs": {}, "pulls": {"number": 1}}[path]

    def propose(self):
        writer.propose(REPOSITORY, self.digest, BASE, 50)

    def test_create_only_inventory_branch_and_one_review(self):
        self.propose()
        calls = [c.args[1:] for c in self.create.call_args_list]
        self.assertEqual([path for path, _ in calls], ["git/trees", "git/commits", "git/refs", "pulls"])
        entry, = calls[0][1]["tree"]
        self.assertEqual(entry["path"], ".github/scripts/release-inventory.json")
        self.assertEqual(json.loads(entry["content"]), RELEASES | self.changes)
        self.assertEqual(calls[1][1]["parents"], [BASE])
        self.assertEqual(calls[2][1], {"ref": "refs/heads/" + self.branch, "sha": "new-commit"})
        self.assertEqual((calls[3][1]["base"], calls[3][1]["head"]), ("main", self.branch))
        self.create.reset_mock()
        self.open.append(dict(number=1, head=dict(repo=dict(full_name=REPOSITORY), ref=self.branch),
                              user=dict(login="github-actions[bot]")))
        self.propose()
        self.open.clear()
        self.prior.append({"state": "closed"})
        self.propose()
        self.create.assert_not_called()

    def test_no_writes_on_untrusted_or_stale_inputs(self):
        for args in (("fork/repo", self.digest, BASE), (REPOSITORY, "bad", BASE), (REPOSITORY, self.digest, "bad")):
            with self.assertRaises(ValueError):
                writer.propose(*args, 50)
        self.base = COMMIT
        self.propose()
        self.create.assert_not_called()

    def test_retry_after_branch_creation_never_overwrites_existing_ref(self):
        self.refs.append({"ref": "refs/heads/" + self.branch, "object": {"sha": "new-commit"}})
        self.propose()
        self.assertEqual([c.args[1] for c in self.create.call_args_list], ["git/trees", "pulls"])
        self.create.reset_mock()
        self.parent["tree"]["sha"] = "changed"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.propose()
        self.assertEqual([c.args[1] for c in self.create.call_args_list], ["git/trees"])

    def test_only_an_opted_in_job_gets_write_permissions(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/release-health.yml").read_text())["jobs"]
        read, write = jobs["inventory"], jobs["proposal"]
        self.assertEqual(read["needs"], "check")
        self.assertIn("needs.check.outputs.inventory == 'true'", read["if"])
        self.assertEqual(read["permissions"], {"contents": "read", "attestations": "read"})
        self.assertEqual(write["needs"], "inventory")
        self.assertEqual(write["permissions"], {"contents": "write", "pull-requests": "write"})
        self.assertIn("vars.RELEASE_INVENTORY_PRS == 'true'", write["if"])
        self.assertIn("needs.inventory.result == 'success'", write["if"])
        self.assertIn("needs.inventory.outputs.proposal != ''", write["if"])
        for job in read, write:
            self.assertIn(REPOSITORY, job["if"])
            self.assertIn("github.ref == 'refs/heads/main'", job["if"])
            self.assertEqual(job["steps"][0]["with"], {"ref": "${{ github.sha }}", "fetch-depth": 0,
                                                        "persist-credentials": False})
            self.assertNotIn("download-artifact", str(job))


if __name__ == "__main__":
    unittest.main()
