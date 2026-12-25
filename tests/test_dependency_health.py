"""Offline coverage of both sides of the dependency review status handoff."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import dependency_health as checks
import dependency_triage as triage
import release_health as health
import release_health_issue as issue
from node_release_inventory import REPOSITORY

NOW = datetime(2026, 12, 26, 6, tzinfo=timezone.utc)
SHA = "a" * 40


def stamp(hours):
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Signals(unittest.TestCase):
    def setUp(self):
        self.npm = {"name": "tar", "version": "1.1.0", "status": "review"}
        self.rule = {"scope": "npm", "package": "tar", "version": "1.1.0", "decision": "confirmed"}
        self.result = {"findings": [], "unmatched": []}
        self.data = {"triage": self.result, "builders": [{"arch": "arm64"}, {"arch": "x64"}],
                     "sources": {"alpine": {"packages": [], "errors": []},
                                 "node": {"packages": [{"source": "v26.1.0", "status": "unknown"}], "errors": []},
                                 "npm": {"packages": [self.npm], "errors": []}}}

    def signal(self, impact="none", coverage="complete"):
        self.assertEqual(checks.signal(self.data), {"impact": impact, "coverage": coverage})

    def test_unknown_ranges_and_unconfirmed_matches_do_not_page(self):
        for decision in ("review", "tracking", "not-applicable"):
            self.result["findings"] = [{"decision": decision}]
            self.signal()
        self.result["findings"].append({"decision": "confirmed"})
        self.signal("confirmed")
        for source in self.data["sources"].values():
            with patch.dict(source, errors=["timeout"]):
                self.signal("confirmed", "incomplete")
        self.data["builders"].pop()
        self.signal("confirmed", "incomplete")

    def test_changed_expired_or_unreadable_decisions_cannot_prove_recovery(self):
        with patch.dict(self.result, error="invalid policy"):
            self.signal(coverage="incomplete")
        for reason in ("changed", "expired", "future"):
            self.result["findings"] = [{"decision": "review", "invalidated": reason, "review": self.rule}]
            self.signal(coverage="incomplete")
        self.result["findings"] = []
        self.result["unmatched"] = [self.rule]
        self.signal(coverage="incomplete")
        self.npm["version"] = "1.2.0"
        self.signal()
        self.rule.update(scope="node", package="node", version="v26.1.0")
        self.signal(coverage="incomplete")
        self.rule.update(scope="builder", package="tool", version="1-r0")
        self.data["sources"]["alpine"]["packages"] = [{"scope": "build-tool", "package": "tool", "installed": "1-r0"}]
        self.signal()
        self.rule["scope"] = "build-tool"
        self.signal(coverage="incomplete")


class Handoff(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.output = directory / "output"
        self.enterContext(patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", GITHUB_STEP_SUMMARY="",
                                     GITHUB_OUTPUT=str(self.output)))
        self.enterContext(patch.object(health, "package_checks", return_value=[]))
        self.enterContext(patch.object(health, "platform_checks", return_value=[]))
        self.current = self.enterContext(patch.object(checks, "current_policy", return_value=True))
        self.enterContext(patch.object(health, "get", side_effect=self.get))
        self.run_data = {"id": 12, "run_attempt": 2, "event": "schedule", "status": "completed",
                         "created_at": stamp(4), "conclusion": "success", "head_sha": SHA, "head_branch": "main",
                         "path": ".github/workflows/build-node.yml",
                         "head_repository": {"id": 101, "full_name": REPOSITORY}}
        self.other = []
        job = {"run_id": 12, "run_attempt": 2, "head_sha": SHA, "head_branch": "main", "conclusion": "success"}
        self.verify = {"name": checks.VERIFY, "started_at": stamp(3), "conclusion": "success"}
        self.audit = dict(job, steps=[self.verify], name=checks.AUDIT)
        self.upload = {"name": checks.UPLOAD, "conclusion": "success"}
        self.review = dict(job, name=checks.REVIEW)
        self.select()
        self.artifact = {"name": "dependency-review-2", "expired": False, "created_at": stamp(2),
                         "digest": "sha256:" + "b" * 64, "size_in_bytes": 40,
                         "workflow_run": {"id": 12, "head_sha": SHA, "head_branch": "main",
                                          "head_repository_id": 101, "repository_id": 101}}
        self.artifacts = [self.artifact]

    def select(self, confirmed=False, partial=False):
        steps = [self.upload]
        for pair, value in ((checks.IMPACT, confirmed), (checks.COVERAGE, partial)):
            steps.extend({"name": name, "conclusion": "success" if i == value else "skipped"}
                         for i, name in enumerate(pair))
        self.review["steps"] = steps

    def get(self, repo, path, *, pages=False):
        self.assertEqual(repo, REPOSITORY)
        if path == "actions/workflows/build-node.yml":
            return {"state": "active"}
        self.assertTrue(pages)
        if path.startswith("actions/workflows/build-node.yml/runs?branch=main&"):
            return [{"workflow_runs": [self.run_data, *self.other]}]
        if path == "actions/runs/12/attempts/2/jobs?per_page=100":
            return [{"jobs": [self.audit]}, {"jobs": [self.review]}]
        if path == "actions/runs/12/artifacts?per_page=100":
            return [{"artifacts": [{"name": "dependency-review-1"}]}, {"artifacts": self.artifacts}]
        self.fail(path)  # In particular, never download an archive, log or cache.

    def expect(self, result):
        self.output.write_text("")
        with redirect_stdout(io.StringIO()) as captured:
            code = health.report(REPOSITORY, NOW)
        self.assertEqual(self.output.read_text(), f"health={result}\n")
        self.assertEqual(code, int(result not in ("healthy", "pending")))
        self.assertNotIn("untrusted", captured.getvalue())
        return captured.getvalue()

    def test_only_a_fresh_complete_result_can_close_the_single_bot_issue(self):
        self.select(True, True)
        self.assertIn("sources", self.expect("alert-dependency"))
        self.select(True)
        self.assertIn("attempts/2", self.expect("alert-dependency"))
        with (patch.object(issue, "get", return_value=[[]]) as listed, patch.object(issue, "write") as write,
              redirect_stdout(io.StringIO())):
            issue.sync(REPOSITORY, "alert-dependency", 40)
            write.assert_called_once()
            payload = write.call_args.args[-1]
            self.assertIn(health.ALERTS["dependency"], payload["body"])
            listed.return_value = [[dict(payload, user={"login": "github-actions[bot]"}, number=5, state="open")]]
            issue.sync(REPOSITORY, "alert-dependency", 41)
            self.select(partial=True)
            self.expect("unknown")
            with self.assertRaises(ValueError):
                issue.sync(REPOSITORY, "unknown", 42)
            write.assert_called_once()
            self.select()
            self.expect("healthy")
            issue.sync(REPOSITORY, "healthy", 43)
            self.assertEqual(write.call_count, 2)
            self.assertEqual(write.call_args.args[1:3], ("PATCH", "issues/5"))

    def test_missing_expired_ambiguous_or_mismatched_evidence(self):
        self.expect("healthy")
        for obj, change in ((self.artifact, {"expired": True}), (self.artifact, {"digest": "untrusted"}),
                            (self.artifact, {"name": "dependency-review-1"}), (self.artifact, {"created_at": stamp(-1)}),
                            (self.artifact["workflow_run"], {"head_repository_id": 99}),
                            (self.artifact["workflow_run"], {"head_sha": "b" * 40}),
                            (self.review, {"run_attempt": 1}), (self.review, {"head_branch": "untrusted"}),
                            (self.audit, {"conclusion": "skipped"}), (self.upload, {"conclusion": "failure"}),
                            (self.verify, {"started_at": stamp(36)}), (self.verify, {"started_at": stamp(-1)}),
                            (self.run_data, {"head_repository": {"full_name": "other/fork", "id": 101}}),
                            (self.run_data, {"path": ".github/workflows/untrusted.yml"}),
                            (self.review["steps"][2], {"conclusion": "success"}),
                            (self.review["steps"][3], {"conclusion": "skipped"}),
                            (self.review["steps"][3], {"name": "untrusted"})):
            with self.subTest(change=change), patch.dict(obj, change):
                self.expect("unknown")
        self.artifacts.append(self.artifact)
        self.expect("unknown")
        self.artifacts.clear()
        self.expect("unknown")

    def test_skip_nonrelease_runs_and_keep_old_policy_pending(self):
        self.other = [dict(self.run_data, id=99, event="workflow_dispatch", created_at=stamp(1),
                           display_title="Build static Node.js (v26.1.0)"),
                      dict(self.run_data, id=98, event="pull_request", created_at=stamp(1))]
        self.select(True)
        self.expect("alert-dependency")
        self.current.return_value = False
        self.expect("pending")
        self.other.append(dict(self.run_data, id=97, event="push", created_at=stamp(1), conclusion="failure"))
        self.expect("alert-build")

    def test_decision_expiring_between_audit_and_health(self):
        self.select(True)
        self.run_data["created_at"], self.verify["started_at"] = stamp(9), stamp(8)
        rule = dict(scope="npm", package="tool", version="1.0.0", advisory="GHSA-2345-6789-2345",
                    evidence_sha256="f" * 64, decision="confirmed", reason="Verified on Linux.",
                    expires="2026-12-26", reviewed="2026-12-10")
        with patch.object(triage, "read_json", return_value=[rule]):
            self.assertIn("expired", self.expect("unknown"))

    def test_workflow_steps_emit_only_fixed_metadata_after_upload(self):
        workflows = ROOT / ".github/workflows"
        jobs = yaml.safe_load((workflows / "build-node.yml").read_text())["jobs"]
        self.assertEqual(jobs["audit"]["name"], checks.AUDIT)
        self.assertIn(checks.VERIFY, [s.get("name") for s in jobs["audit"]["steps"]])
        job = jobs["advisories"]
        self.assertEqual(job["name"], checks.REVIEW)
        self.assertEqual(job["permissions"], {"contents": "read"})
        self.assertTrue(job["continue-on-error"])
        names = [s.get("name") for s in job["steps"]]
        upload = names.index(checks.UPLOAD)
        for pair, key, values in ((checks.IMPACT, "impact", ("none", "confirmed")),
                                  (checks.COVERAGE, "coverage", ("complete", "incomplete"))):
            for name, value in zip(pair, values, strict=True):
                index = names.index(name)
                self.assertGreater(index, upload)
                self.assertEqual(job["steps"][index]["if"], f"steps.assess.outputs.{key} == '{value}'")
        health_jobs = yaml.safe_load((workflows / "release-health.yml").read_text())["jobs"]
        for caller in health_jobs.values():
            self.assertNotIn("download-artifact", str(caller))


if __name__ == "__main__":
    unittest.main()
