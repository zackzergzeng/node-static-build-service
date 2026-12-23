"""Replay post-build failures with metadata only. No GitHub or artifact downloads."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import release_recovery as recovery

REPO = "example/builds"
NOW = datetime(2026, 12, 19, 7, tzinfo=timezone.utc)
SHA = "a" * 40
VERSION = "v26.15.1"
OTHER = "v24.24.0-r2 x64\n"
BOTH = f"{VERSION} x64\n{VERSION} arm64\n"


def job(name, result, attempt=1):
    return dict(name=name, run_id=42, head_sha=SHA, run_attempt=attempt, conclusion=result)


def artifact(arch):
    return dict(name=f"node-{VERSION}-linux-{arch}", size_in_bytes=123, expired=False,
                expires_at="2026-12-25T05:46:59Z",
                workflow_run=dict(id=42, head_sha=SHA, head_branch="main", repository_id=1, head_repository_id=1))


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plan, self.errors, self.summary = (work / name for name in ("plan", "errors", "summary"))
        self.enterContext(patch.dict(os.environ, GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="55",
                                     GITHUB_STEP_SUMMARY=str(self.summary)))
        self.get = self.enterContext(patch.object(recovery, "get", side_effect=self.api))
        self.run_info = dict(id=42, path=".github/workflows/build-node.yml", head_branch="main", head_sha=SHA,
                             event="schedule", status="completed", conclusion="failure",
                             repository={"full_name": REPO}, head_repository={"full_name": REPO})
        # The first v26.15.1 run compiled both, published ARM64 to a draft
        # and failed to read it back during the x64 publish step.
        self.jobs = [job(f"Compile {VERSION} ({a})", "success") for a in ("x64", "arm64")]
        self.jobs += [job(f"Release {VERSION} (arm64) / publish", "success"),
                      job(f"Release {VERSION} (x64) / publish", "failure"),
                      job(f"Verify both architectures before publishing {VERSION}", "failure")]
        self.files = [artifact("arm64"), artifact("x64")]

    def api(self, repo, path, *, pages):
        self.assertEqual(repo, REPO)
        self.assertTrue(pages)
        if path.startswith("actions/workflows/build-node.yml/runs?branch=main&created="):
            return [{"workflow_runs": []}, {"workflow_runs": [self.run_info]}]
        if path == "actions/runs/42/jobs?filter=all&per_page=100":
            return [{"jobs": self.jobs[:2]}, {"jobs": self.jobs[2:]}]
        if path == "actions/runs/42/artifacts?per_page=100":
            return [{"artifacts": self.files[:1]}, {"artifacts": self.files[1:]}]
        self.fail(f"unexpected request or download: {path}")

    def check(self, keep=OTHER, excluded=BOTH):
        self.errors.write_text("v22.24.0 x64\n")
        self.plan.write_text(BOTH + OTHER)
        self.summary.write_text("")
        with redirect_stdout(io.StringIO()) as log:
            recovery.filter_plan(self.plan, self.errors, NOW)
        self.assertEqual(self.plan.read_text(), keep)
        self.assertEqual(self.errors.read_text(), "v22.24.0 x64\n" + excluded)
        self.assertEqual("::error::" in log.getvalue(), bool(excluded))
        return self.summary.read_text()

    def test_defer_only_affected_version_and_link_the_original_run(self):
        summary = self.check()
        for text in ("/actions/runs/42", SHA, "2026-12-25 05:46 UTC", "gh run rerun 42 --failed --repo example/builds"):
            self.assertIn(text, summary)
        self.assertEqual(self.get.call_count, 3)
        self.plan.write_text("")
        recovery.filter_plan(self.plan, self.errors, NOW)
        self.assertEqual(self.get.call_count, 3)

    def test_unrelated_builds_and_current_run_cannot_hold_work(self):
        for change in (dict(event="pull_request"), dict(event="workflow_dispatch", display_title="Build static Node.js (v26.15.1)"),
                       dict(head_branch="feature"), dict(head_repository={"full_name": "other/fork"}),
                       dict(path=".github/workflows/else.yml"), dict(status="in_progress"), dict(id=55),
                       dict(conclusion="success"), dict(head_sha="invalid")):
            with self.subTest(change=change), patch.dict(self.run_info, change):
                self.assertEqual(self.check(BOTH + OTHER, ""), "")
        self.assertTrue(all("workflows/build-node" in call.args[1] for call in self.get.call_args_list))

    def test_successful_retries_and_failures_of_other_versions_do_not_defer(self):
        self.jobs.extend([job(self.jobs[i]["name"], "success", 2) for i in (3, 4)])
        self.jobs.extend([job("Release v26.15.1-r2 (x64) / publish", "failure"),
                          job("Verify releases and report failed targets", "failure")])
        self.jobs.reverse()
        self.check(BOTH + OTHER, "")

    def test_signing_provenance_and_finalization_failures(self):
        self.run_info.update(event="workflow_dispatch", display_title="Build static Node.js (26)")
        for name in ("Release v26.15.1 (x64) / sign / sign", "Release v26.15.1 (arm64) / provenance",
                     "Verify both architectures before publishing v26.15.1"):
            self.jobs[2:] = [job(name, "failure", 2)]
            self.check()
        self.jobs = [job("Compile v26.15.1 (arm64)", "failure")]
        self.check(BOTH + OTHER, "")

    def test_incomplete_or_expired_builds_cannot_be_offered_as_ready(self):
        for change in (dict(expired=True), dict(expires_at="2026-12-19T07:00:00Z"),
                       dict(size_in_bytes=0), dict(name="compile-log-v26.15.1-linux-x64")):
            with patch.dict(self.files[1], change):
                summary = self.check()
                self.assertNotIn("gh run rerun", summary)
                self.assertIn("Could not confirm all artifacts", summary)
        self.files.clear()
        self.check(BOTH + OTHER, "")

    def test_unavailable_or_mismatched_metadata_cannot_silently_clear_the_check(self):
        with patch.dict(self.files[0]["workflow_run"], head_sha="b" * 40):
            self.assertNotIn("gh run rerun", self.check())
        with patch.dict(self.jobs[0], head_sha="b" * 40):
            self.check("", BOTH + OTHER)
        self.get.side_effect = TimeoutError()
        self.check("", BOTH + OTHER)

    def test_only_real_release_plans_use_actions_read_access(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/build-node.yml").read_text())
        plan = workflow["jobs"]["plan"]
        self.assertEqual(plan["permissions"], {"actions": "read", "contents": "read"})
        decide = next(s for s in plan["steps"] if s.get("id") == "decide")
        gate = decide["env"]["CHECK_RECOVERY"]
        for text in ("refs/heads/main", "github.event.repository.default_branch == 'main'",
                     "github.event_name != 'pull_request'", "github.event_name == 'workflow_dispatch'",
                     "inputs.rebuild_after_review"):
            self.assertIn(text, gate)
        self.assertIn('release_recovery.py "$list" "$errors"', decide["run"])
        self.assertNotIn("download-artifact", str(plan))
        inputs = workflow.get("on", workflow.get(True))["workflow_dispatch"]["inputs"]
        self.assertIs(inputs["rebuild_after_review"]["default"], False)
        self.assertIn("Re-run failed jobs", str(workflow["jobs"]["audit"]))


if __name__ == "__main__":
    unittest.main()
