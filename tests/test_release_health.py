"""Offline release health and issue lifecycle tests."""
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import release_health as health
import release_health_issue as issue
from node_policy import Policy
from node_release_inventory import (BEFORE_LOCK, HISTORY, RELEASES, REPOSITORY, check_history,
                                    release_tags, validate_inventory)

REPO = "example/builds"
NOW = datetime(2026, 12, 19, 7, tzinfo=timezone.utc)
TAG = "node-v26.15.1"


def run(number, age, result="success", event="schedule", target="all"):
    return {"id": number, "run_attempt": 1, "event": event, "head_branch": "main",
            "created_at": (NOW - timedelta(hours=age)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "status": "completed" if result else "in_progress", "conclusion": result,
            "display_title": f"Build static Node.js ({target})"}


def release(tag=TAG):
    return {"id": 100, "tag_name": tag, "draft": False, "prerelease": False, "published_at": "2026-12-19T06:12:47Z",
            "assets": [{"name": f"{tag}-linux-{arch}.tar.xz{suffix}", "state": "uploaded",
                        "size": 500, "digest": "sha256:" + "a" * 64}
                       for arch in ("x64", "arm64")
                       for suffix in ("", ".asc", ".asc.sigstore.json", ".pub.asc", ".sha256", ".manifest.json")]}


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.state = "active"
        self.runs = [run(1, 26), run(2, 2)]
        self.changed = self.enterContext(patch.object(health, "policy_changed", return_value=date(2026, 12, 1)))
        self.rules = Policy({"tracked_majors": [26], "verify_only_majors": [22],
                             "regression_version": "v26.13.1"})
        self.sources = [{"version": v, "files": files, "date": "2026-12-17"} for v, files in [
            ("v26.16.0-rc.1", ["src"]), ("v26.15.2", ["linux-x64"]), ("v26.15.1", ["src"]),
            ("v26.15.0", ["src"]), ("v22.24.0", ["src"])]]
        self.releases = [release()]
        self.enterContext(patch.object(health, "policy", return_value=self.rules))
        self.enterContext(patch.object(health, "index", return_value=self.sources))
        self.schedule = self.enterContext(patch.object(health, "fetch", return_value='{"v26":{"end":"2029-04-30"}}'))
        self.enterContext(patch.object(health, "get", side_effect=self.get))
        self.platform = self.enterContext(patch.object(health, "platform_checks", return_value=[]))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = folder / "outputs"
        self.summary = folder / "summary"
        self.enterContext(patch.dict(os.environ, GITHUB_EVENT_NAME="schedule", GITHUB_OUTPUT=str(self.output),
                                     GITHUB_STEP_SUMMARY=str(self.summary)))

    def get(self, repo, path, *, pages=False):
        self.assertEqual(repo, REPO)
        if path == "actions/workflows/build-node.yml":
            return {"state": self.state}
        if path.startswith("actions/workflows/build-node.yml/runs?branch=main&") and pages:
            return [{"workflow_runs": self.runs[:1]}, {"workflow_runs": self.runs[1:]}]
        if path == "releases?per_page=100" and pages:
            return [[release("0.2.0"), release("node-v26.15.0")], self.releases]
        self.fail(path)

    def check(self, expected, now=NOW):
        self.summary.write_text("")
        self.output.write_text("")
        failed = expected not in ("healthy", "pending")
        with redirect_stdout(io.StringIO()) as log:
            self.assertEqual(health.report(REPO, now), int(failed))
        self.assertEqual(self.output.read_text(), f"health={expected}\n")
        self.assertEqual("::error::" in log.getvalue(), failed)
        self.log = log.getvalue()
        return self.summary.read_text()

    def test_newest_stable_source_on_second_page_and_no_historical_backfill(self):
        summary = self.check("healthy")
        self.assertIn(TAG, summary)
        self.assertNotIn("node-v22", summary)
        self.assertNotIn("node-v26.15.0", summary)

    def test_support_notice_does_not_change_the_tracked_policy_or_mask_other_alerts(self):
        for days in (31, 30, 1, 0, -1):
            end = NOW.date() + timedelta(days=days)
            self.schedule.return_value = json.dumps({"v26": {"end": str(end)}})
            summary = self.check("healthy")
            self.assertIn(str(end), summary)
            self.assertEqual("**Notice**" in summary, days <= 30)
            self.assertEqual("::warning::Node.js 26 upstream support" in self.log, days <= 30)
            self.assertEqual("reached its end date" in summary, days <= 0)
            self.assertNotIn("Node.js 22", summary)
            self.assertEqual(self.rules.tracked, ("26",))
        self.releases.clear()
        self.assertIn("verify_only_majors", self.check("alert-lag"))

    def test_missing_or_invalid_schedule_never_hides_other_checks(self):
        for raw in ('{}', 'null', '{"v26":{"end":"20260430"}}', '{"v26":{"end":"invalid"}}',
                    '{"v26":null,"v26":{"end":"2029-04-30"}}'):
            self.schedule.return_value = raw
            self.assertIn("support", self.check("unknown"))
        self.schedule.side_effect = TimeoutError("::error::untrusted")
        self.assertNotIn("untrusted", self.check("unknown"))
        self.releases[0]["assets"].pop()
        self.assertIn("failed the asset check", self.check("alert-assets"))

    def test_historical_findings_have_their_own_section_and_cannot_hide_alerts(self):
        self.platform.return_value = [("historical", "Old package (verify-only)")]
        self.assertIn("### Historical platforms", self.check("healthy"))
        self.platform.return_value.append(("musl", "Active platform"))
        summary = self.check("alert-musl")
        self.assertLess(summary.index("Active platform"), summary.index("### Historical platforms"))
        self.assertLess(summary.index("### Historical platforms"), summary.index("Old package"))

    def test_failures_remain_visible_until_a_new_success(self):
        self.runs += [run(3, 1, "failure"), run(4, 0.5, None),
                      run(5, 0.25, event="workflow_dispatch", target="26")]
        self.assertIn("actions/runs/3", self.check("alert-build"))
        self.runs.append(run(6, 0.1))
        self.check("pending")
        self.runs = [r for r in self.runs if r["status"] == "completed"]
        self.check("healthy")
        self.runs.append(run(7, 0, "cancelled", event="workflow_dispatch", target="22"))
        self.assertIn("actions/runs/7", self.check("alert-build"))

    def test_completion_event_bridges_list_delay_but_cannot_replace_a_newer_attempt(self):
        event = self.output.with_name("event")
        event.write_text(json.dumps({"workflow_run": run(3, 1, "failure")}))
        with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", GITHUB_EVENT_PATH=str(event)):
            self.assertIn("actions/runs/3", self.check("alert-build"))
            self.runs.append(run(3, 1, None))
            self.check("alert-build")
            self.runs[-1] = dict(run(3, 1), run_attempt=2)
            self.check("healthy")

    def test_heartbeat_requires_a_recent_completed_scheduled_run(self):
        self.runs = [run(1, 36), run(2, 1, None), run(3, 0, event="push")]
        self.check("alert-schedule")
        self.runs = [run(1, 46), run(2, 22, "failure")]
        self.check("alert-build")
        self.runs = []
        self.check("alert-schedule")
        self.runs = [run(1, 35), run(2, 1, "failure", "pull_request"),
                     run(3, 0.5, "failure", "workflow_dispatch", "v26.13.1"),
                     dict(run(4, 0, "failure"), head_branch="other")]
        self.check("healthy")
        self.state = "disabled_inactivity"
        self.assertIn("disabled", self.check("alert-schedule"))

    def test_missing_public_release_gets_one_full_utc_day(self):
        self.releases = [dict(release(), draft=True), dict(release(), prerelease=True)]
        deadline = NOW.replace(hour=0)
        self.runs = [run(1, 20)]
        self.assertIn("pending", self.check("pending", deadline - timedelta(seconds=1)))
        self.assertIn("overdue", self.check("alert-lag", deadline))

    def test_revision_must_match_policy_and_gets_its_own_grace_period(self):
        self.rules.rebuilds["v26.15.1"] = 2
        self.changed.return_value = date(2026, 12, 18)
        self.assertIn(TAG + "-r2 is pending", self.check("pending"))
        self.changed.return_value = date(2026, 12, 17)
        self.check("alert-lag")
        self.releases.append(release(TAG + "-r2"))
        self.check("healthy")

    def test_public_release_requires_both_sets_of_six_uploaded_assets(self):
        for change in ({"state": "starter"}, {"digest": None}, {"size": 0},
                       {"name": "other"}, {"name": TAG + "-linux-x64.tar.xz"}):
            self.releases = [release()]
            self.releases[0]["assets"][-1].update(change)
            self.check("alert-assets")
        self.releases[0]["assets"].pop()
        self.assertIn(TAG + "-linux-arm64.tar.xz.manifest.json", self.check("alert-assets"))
        self.releases = [release()]
        self.releases[0]["assets"].append(dict(release()["assets"][0], name="::warning::untrusted"))
        self.assertNotIn("untrusted", self.check("alert-assets"))

    def test_missing_upstream_line_does_not_hide_another_overdue_tag(self):
        health.policy.return_value = Policy({
            "tracked_majors": [24, 26], "verify_only_majors": [], "regression_version": "v26.13.1"})
        self.assertIn("No stable Node.js 24", self.check("unknown"))
        self.releases = []
        self.assertIn("overdue", self.check("alert-lag"))

    def test_upstream_rollback_to_a_retired_source_never_reports_recovery(self):
        self.rules.retirements["v26.15.0"] = "v26.15.1"
        health.index.return_value = self.sources[3:]
        self.assertIn("retired source", self.check("unknown"))

    def test_unreadable_data_cannot_report_recovery_or_mask_a_known_failure(self):
        health.index.side_effect = TimeoutError("::error::untrusted upstream message")
        self.assertNotIn("untrusted", self.check("unknown"))
        self.runs.append(run(3, 0, "failure"))
        self.check("alert-build")
        health.get.side_effect = ValueError("API failure")
        self.check("unknown")

    def test_platform_alerts_and_incomplete_checks_never_report_recovery(self):
        self.platform.return_value = [("alpine", "Overdue"), ("musl", "Security update")]
        self.assertIn("Security update", self.check("alert-alpine-musl"))
        self.platform.return_value = [("unknown", "No SecDB")]
        self.check("unknown")
        self.runs.append(run(3, 0, "failure"))
        self.check("alert-build")


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.public = {tag: dict(release(tag), id=number, immutable=number not in BEFORE_LOCK)
                       for tag, (number, _) in HISTORY.items()}
        self.tags = {tag: sha for tag, (_, sha) in HISTORY.items()}

    def findings(self, repo=REPOSITORY):
        return list(check_history(repo, self.public.values(), self.tags, NOW))

    def test_inventory_and_pre_lock_exceptions_are_separate(self):
        originals = {"0.1.0", "0.2.0", "node-v22.24.0", "node-v24.24.0", "node-v26.15.0", TAG}
        self.assertEqual({tag for tag, (number, _) in HISTORY.items() if number in BEFORE_LOCK}, originals)
        self.assertFalse(self.findings())
        for tag in originals:
            with self.subTest(tag=tag), patch.dict(self.public):
                del self.public[tag]
                self.assertEqual([code for code, _ in self.findings()], ["history"])
                self.assertFalse(self.findings(REPO))
        with patch.dict(self.public[TAG], id=900):
            self.assertEqual({code for code, _ in self.findings()}, {"history", "lock"})
        with patch.dict(self.public[TAG], draft=True):
            self.assertIn("missing release", self.findings()[0][1])
        with patch.dict(self.tags, {TAG: "1" * 40}):
            self.assertIn("recorded commit", self.findings()[0][1])
        del self.tags[TAG]
        self.assertEqual(self.findings()[0][0], "history")

    def test_recorded_ids_commits_and_platforms_cannot_change(self):
        sample = dict(RELEASES[TAG], id=55)
        items = RELEASES | {"node-v26.78.1": sample}
        validate_inventory(items, RELEASES)
        with self.assertRaisesRegex(ValueError, "cannot replace or remove"):
            validate_inventory(RELEASES, items)
        for change in ({"id": True}, {"commit": "z" * 40}, {"commit": "a" * 40},
                       {"alpine": "3.22"}, {"musl": "1.2.6-r9"}, {"musl": "wrong"},
                       {"alpine": "../another"}, {"id": RELEASES[TAG]["id"]}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_inventory(items | {"node-v26.78.1": sample | change}, items)

    def test_new_node_revisions_and_project_releases_must_lock_even_after_recording(self):
        for tag in (TAG + "-r2", "node-v26.99.0", "0.99.0"):
            new = dict(release(tag), immutable=True)
            with (patch.dict(self.public, {tag: new}), patch.dict(self.tags, {tag: "2" * 40}),
                  patch.dict(HISTORY, {tag: (new["id"], "2" * 40)})):
                self.assertFalse(self.findings())
                new["immutable"] = False
                new["published_at"] = "2026-12-19T06:58:01Z"
                self.assertEqual(self.findings()[0][0], "pending")
                new["published_at"] = "2026-12-19T06:58:00Z"
                self.assertEqual(self.findings()[0][0], "lock")
                del new["immutable"]
                self.assertEqual(self.findings()[0][0], "unknown")
                new["immutable"] = "true"
                self.assertEqual(self.findings()[0][0], "unknown")

    def test_unrecorded_node_tags_and_malformed_tag_pages(self):
        self.tags["node-v26.99.0"] = "e" * 40
        self.tags["unrelated"] = "d" * 40
        self.assertEqual(self.findings(), [("history", "node-v26.99.0 has a tag but no public release.")])
        item = {"name": TAG, "commit": {"sha": "b" * 40}}
        for bad in ([], [{}], [[item], [item]], [[dict(item, commit={"sha": "short"})]]):
            with self.assertRaises(ValueError):
                release_tags(bad)

    def test_registration_clock_covers_locked_service_and_node_releases(self):
        output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "outputs"
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=""))
        self.enterContext(patch.object(health, "build_checks", return_value=[]))
        self.enterContext(patch.object(health, "platform_checks", return_value=[]))
        self.enterContext(patch.object(health, "index", return_value=[]))
        self.enterContext(patch.object(health, "policy", return_value=Mock(tracked=[], retirements={})))

        def check(tag, age, result, *, registered=False):
            stamp = (NOW - timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(age, int) else age
            item = dict(release(tag), immutable=True, published_at=stamp)
            tags = [{"name": t, "commit": {"sha": sha}} for t, sha in (self.tags | {tag: "e" * 40}).items()]
            pages = [[*self.public.values()], [item]]
            output.write_text("")
            with (patch.object(health, "get", side_effect=[pages, [tags]]),
                  patch.dict(HISTORY, {tag: (item["id"], "e" * 40)} if registered else {}),
                  redirect_stdout(io.StringIO()) as log):
                self.assertEqual(health.report(REPOSITORY, NOW), int(result not in ("healthy", "pending")))
            inventory = "" if registered or result == "unknown" else "inventory=true\n"
            self.assertEqual(output.read_text(), f"health={result}\n{inventory}")
            self.assertEqual("::warning::" in log.getvalue(), result == "pending")
            self.assertEqual("::error::" in log.getvalue(), result.startswith("alert-") or result == "unknown")
            return log.getvalue()

        for tag in ("0.99.12", "node-v26.99.12-r2"):
            check(tag, 86400 - 1, "healthy")
            self.assertIn(f"{tag} has been unregistered for 24 hours", check(tag, 86400, "pending"))
            check(tag, 2 * 86400 - 1, "pending")
            self.assertIn("release-inventory patch", check(tag, 2 * 86400, "alert-registration"))
            check(tag, 10 * 86400, "alert-registration")
            check(tag, 10 * 86400, "healthy", registered=True)
            for stamp in (None, "bad", -1):
                check(tag, stamp, "unknown")

    def test_history_survives_a_new_patch_and_an_unreadable_api_cannot_clear_an_issue(self):
        source = {"version": "v26.99.0", "files": ["src"], "date": "2026-12-17"}
        tag = "node-" + source["version"]
        self.public[tag] = dict(release(tag), immutable=True)
        self.tags[tag] = "e" * 40
        tags = [[{"name": t, "commit": {"sha": sha}}] for t, sha in self.tags.items()]
        output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "outputs"
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=""))
        self.enterContext(patch.object(health, "build_checks", return_value=[]))
        self.enterContext(patch.object(health, "platform_checks", return_value=[]))
        self.enterContext(patch.object(health, "index", return_value=[source]))
        self.enterContext(patch.object(health, "fetch", return_value='{"v26":{"end":"2029-04-30"}}'))
        self.enterContext(patch.object(health, "policy", return_value=Policy({
            "tracked_majors": [26], "verify_only_majors": [22, 24], "regression_version": "v26.13.1"},
            retirements={"v26.15.0": "v26.15.1"})))

        def check(expected, response=tags, *, inventory=True):
            output.write_text("")
            pages = [[item] for item in self.public.values()]
            with (patch.object(health, "get", side_effect=[pages, response]),
                  redirect_stdout(io.StringIO()) as log):
                self.assertEqual(health.report(REPOSITORY, NOW), int(expected != "healthy"))
            self.assertEqual(output.read_text(), f"health={expected}\n" + ("inventory=true\n" if inventory else ""))
            return log.getvalue()

        self.assertIn("Migration target: node-v26.15.1", check("healthy"))
        with patch.dict(health.policy.return_value.retirements, {"v22.23.0": "v22.24.0-r2"}):
            summary = check("healthy")
            self.assertIn("node-v22.23.0 was replaced by node-v22.24.0-r2", summary)
            self.assertNotIn("Migration target: node-v22", summary)
        historical = "node-v22.24.0"
        with patch.dict(self.public[historical], assets=self.public[historical]["assets"][:-1]):
            self.assertIn(historical + " failed the asset check", check("alert-assets"))
        old = "node-v26.15.0"
        with patch.dict(self.public[old], assets=self.public[old]["assets"][:-1]):
            self.assertIn(old + " failed the asset check", check("alert-assets"))
        with patch.dict(self.public[old], id=1):
            self.assertIn(old + " no longer matches", check("alert-history-lock"))
        check("unknown", TimeoutError(), inventory=False)
        check("unknown", [{}], inventory=False)
        check("unknown", tags[:-1], inventory=False)
        with patch.dict(self.public[TAG], assets=self.public[TAG]["assets"][:-1]):
            self.assertIn(TAG + " failed the asset check", check("alert-assets"))
        self.public[tag]["immutable"] = False
        check("alert-lock", inventory=False)
        del self.public[TAG]
        self.assertIn(TAG + " missing release", check("alert-history-lock", inventory=False))
        self.public[tag]["immutable"] = True
        self.assertIn(TAG + " missing release", check("alert-history", TimeoutError(), inventory=False))


class IssueTests(unittest.TestCase):
    def setUp(self):
        self.items = []
        self.enterContext(patch.object(issue, "get", return_value=[[], self.items]))
        self.write = self.enterContext(patch.object(issue, "write"))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_one_bot_issue_until_full_recovery(self):
        issue.sync(REPO, "healthy", 1)
        self.write.assert_not_called()
        issue.sync(REPO, "alert-build-lag", 2)
        self.write.assert_called_once()
        repo, method, path, payload = self.write.call_args.args
        self.assertEqual((repo, method, path), (REPO, "POST", "issues"))
        self.assertIn("actions/runs/2", payload["body"])
        payload["body"] = payload["body"].replace("\n", "\r\n")
        self.items.append(dict(payload, number=12, state="open", user={"login": "github-actions[bot]"}))
        self.write.reset_mock()
        issue.sync(REPO, "alert-lag", 3)
        issue.sync(REPO, "alert-alpine-musl", 3)
        issue.sync(REPO, "alert-history-lock", 3)
        issue.sync(REPO, "alert-registration", 3)
        for bad in ("unknown", "pending", "", "alert-bogus"):
            with self.assertRaises(ValueError):
                issue.sync(REPO, bad, 4)
        self.write.assert_not_called()
        issue.sync(REPO, "healthy", 5)
        self.write.assert_called_once_with(REPO, "PATCH", "issues/12", {"state": "closed", "state_reason": "completed"})

    def test_leave_forged_markers_pull_requests_and_ambiguous_matches_alone(self):
        original = dict(number=9, user={"login": "github-actions[bot]"}, state="open", body=issue.MARKER + "\n")
        self.items.extend([dict(original, user={"login": "someone"}), dict(original, pull_request={}),
                           dict(original, state="closed"), dict(original, body="user text")])
        issue.sync(REPO, "healthy", 1)
        self.items.extend([original, dict(original, number=10)])
        with self.assertRaisesRegex(ValueError, "multiple"):
            issue.sync(REPO, "healthy", 2)
        self.write.assert_not_called()


class WorkflowTests(unittest.TestCase):
    def test_policy_grace_starts_at_merge_even_after_a_long_review(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def git(*args, day=1):
            stamp = f"2026-12-{day:02d}T12:00:00Z"
            env = dict(PATH=os.environ["PATH"], HOME=str(folder), GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
            subprocess.check_call(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                                  cwd=folder, env=env)

        git("init", "-q", "-b", "main")
        policy_file = folder / "release-policy.json"
        policy_file.write_text("before")
        git("add", ".")
        git("commit", "-qm", "Initial policy")
        git("switch", "-qc", "revision")
        policy_file.write_text("after")
        git("commit", "-qam", "Review", day=2)
        git("switch", "-q", "main")
        git("merge", "-q", "--no-ff", "revision", "-m", "Adopt revision", day=9)
        git("commit", "-q", "--allow-empty", "-m", "Unrelated", day=10)
        self.assertEqual(health.policy_changed(folder), date(2026, 12, 9))

    def test_only_trusted_default_branch_and_opt_in_writer(self):
        workflows = ROOT / ".github/workflows"
        workflow = yaml.safe_load((workflows / "release-health.yml").read_text())
        build = yaml.safe_load((workflows / "build-node.yml").read_text())
        events = workflow[True]  # YAML 1.1 parses 'on' as True
        self.assertEqual(set(events), {"schedule", "workflow_dispatch", "workflow_run"})
        self.assertEqual(events["workflow_run"]["workflows"], [build["name"]])
        self.assertEqual(events["workflow_run"]["branches"], ["main"])
        self.assertFalse(workflow["concurrency"]["cancel-in-progress"])
        self.assertEqual(workflow["permissions"], {})
        check, writer = workflow["jobs"]["check"], workflow["jobs"]["issue"]
        self.assertEqual(check["permissions"], {"actions": "read", "contents": "read"})
        self.assertEqual(check["steps"][0]["with"]["fetch-depth"], 0)
        self.assertIn("workflow_run.head_repository.full_name == github.repository", check["if"])
        self.assertIn("workflow_run.path == '.github/workflows/build-node.yml'", check["if"])
        self.assertNotIn("pull_request", check["if"])
        self.assertEqual(writer["needs"], ["check", "inventory"])
        self.assertIn("needs.inventory.result == 'success'", writer["if"])
        self.assertIn("vars.RELEASE_HEALTH_ISSUES == 'true'", writer["if"])
        self.assertIn("needs.check.outputs.health == 'healthy'", writer["if"])
        self.assertEqual(writer["permissions"], {"contents": "read", "issues": "write"})
        for job in (check, writer):
            self.assertIn("github.ref == 'refs/heads/main'", job["if"])
            checkout = job["steps"][0]
            self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
            self.assertFalse(checkout["with"]["persist-credentials"])


if __name__ == "__main__":
    unittest.main()
