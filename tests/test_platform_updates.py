"""Offline checks for the Alpine upgrade report. No registry calls or installations."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / ".github/scripts"
sys.path.insert(0, str(SCRIPTS))
import platform_security as security
from node_policy import Policy
spec = importlib.util.spec_from_file_location("report", SCRIPTS / "check-platform-updates.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def index(arch, version, dev):
    data = f"P:musl\nV:{version}\nA:{arch}\n\nP:musl-dev\nV:{dev}\nA:{arch}\n\n".encode()
    # Real APK archives place the signature in a separate gzip stream.
    def entry(name, payload):
        header = tarfile.TarInfo(name)
        header.size = len(payload)
        return gzip.compress(header.tobuf() + payload + b"\0" * (-len(payload) % 512))
    return entry(".SIGN.key", b"test") + entry("APKINDEX", data) + gzip.compress(b"\0" * 1024)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.dumps({"manifests": [{"platform": {"os": "linux", "architecture": arch}}
                                             for arch in ("amd64", "arm64")]}).encode()
        self.current = ("3.22@sha256:" + hashlib.sha256(self.raw).hexdigest(), "1.2.5-r13")
        self.repo = {a: index(a, "1.2.5-r13", "1.2.5-r13") for a in report.ARCHES}
        self.database = {"distroversion": "v3.22", "reponame": "main", "archs": list(report.ARCHES),
                         "packages": [{"pkg": {"name": "musl", "secfixes": {
                             "1.2.5-r13": ["CVE-2026-12345"], "1.2.5-r9": ["CVE-2026-12344"],
                             "1.2.2_pre2-r0": ["CVE-2020-28928"]}}}]}
        self.docker = self.enterContext(patch.object(report.subprocess, "check_output", return_value=self.raw))
        self.enterContext(patch.object(report, "fetch", side_effect=self.fetch))
        self.stream = self.enterContext(redirect_stdout(io.StringIO()))

    def fetch(self, url):
        if url == "https://secdb.alpinelinux.org/v3.22/main.json":
            return json.dumps(self.database).encode()
        self.assertTrue(url.startswith("https://dl-cdn.alpinelinux.org/alpine/v3.22/main/"))
        return self.repo[url.split("/")[-2]]

    def test_candidate_and_numeric_security_order(self):
        self.assertFalse(report.review(self.current))
        self.assertIn(f"ALPINE_VERSION={self.current[0]}\nMUSL_VERSION=1.2.5-r13", self.stream.getvalue())
        self.assertTrue(report.review((self.current[0], "1.2.5-r9")))
        self.assertIn("Review fixes after 1.2.5-r9: 1.2.5-r13 CVE-2026-12345", self.stream.getvalue())
        self.assertNotIn("CVE-2026-12344", self.stream.getvalue())

    def test_ove_only_fix_is_visible_in_platform_preflight(self):
        self.database["packages"][0]["pkg"]["secfixes"]["1.2.5-r14"] = ["OVE-20261229-0001"]
        self.repo = {arch: index(arch, "1.2.5-r14", "1.2.5-r14") for arch in report.ARCHES}
        self.assertTrue(report.review(self.current))
        self.assertIn("Review fixes after 1.2.5-r13: 1.2.5-r14 OVE-20261229-0001", self.stream.getvalue())

    def test_tool_versions_are_context_and_only_trusted_fields_are_printed(self):
        data = [f"P:{name}\nV:{v}\nA:x86_64" for name, v in (
            ("musl", "1.2.5-r13"), ("musl-dev", "1.2.5-r13"), ("gcc", "15.2.0-r3"),
            ("python3", "3.14.0 ::warning::untrusted"))]
        with patch.object(report, "apk_records", return_value=data):
            versions = report.apk_versions(b"", "x86_64")
        self.assertEqual(versions["gcc"], "15.2.0-r3")
        self.assertNotIn("python3", versions)
        with patch.object(report, "apk_versions", return_value=versions):
            self.assertFalse(report.review(self.current))
        self.assertIn("gcc=15.2.0-r3", self.stream.getvalue())

    def test_partial_mirror_update_and_wrong_architecture(self):
        for arch, runtime, dev in [("aarch64", "1.2.5-r12", "1.2.5-r13"),
                                   ("aarch64", "1.2.5-r12", "1.2.5-r12"),
                                   ("x86_64", "1.2.5-r13", "1.2.5-r13")]:
            self.repo["aarch64"] = index(arch, runtime, dev)
            with self.assertRaises(ValueError):
                report.review(self.current)

    def test_community_can_expire_before_main_and_latest_is_read_only(self):
        data = {"latest_stable": "v3.25", "release_branches": [
            {"rel_branch": "v3.22", "eol_date": "2027-05-01",
             "repos": [{"name": "main"}, {"name": "community", "eol_date": "2025-11-01"}]},
            {"rel_branch": "v3.25", "eol_date": "2028-11-01",
             "repos": [{"name": "main"}, {"name": "community", "eol_date": "2027-05-01"}]}]}
        today = report.date(2026, 12, 16)
        self.assertEqual(report.lifecycle(data, None, today), ("3.25", []))
        self.assertEqual(report.lifecycle(data, "3.22", today), ("3.22", ["community"]))
        self.assertEqual(report.lifecycle(data, "3.22", report.date(2027, 5, 1)),
                         ("3.22", ["main", "community"]))
        with self.assertRaisesRegex(ValueError, "unknown"):
            report.lifecycle(data, "3.21", today)
        with self.assertRaisesRegex(ValueError, "stable Alpine"):
            report.lifecycle(data, "edge", today)

    def test_incomplete_image_or_untrusted_series(self):
        with self.assertRaisesRegex(ValueError, "stable Alpine"):
            report.review(self.current, "3.22/other")
        self.docker.assert_not_called()
        self.docker.return_value = b'{"manifests": []}'
        with self.assertRaisesRegex(ValueError, "amd64"):
            report.review(self.current)

    def test_reject_stale_or_wrong_database_and_index_rollback(self):
        with self.assertRaisesRegex(ValueError, "older"):
            report.review((self.current[0], "1.2.5-r14"))
        self.database["packages"][0]["pkg"]["secfixes"]["1.2.5-r14"] = ["CVE-2026-12346"]
        with self.assertRaisesRegex(ValueError, "lag behind"):
            report.review(self.current)
        self.database["distroversion"] = "v3.23"
        with self.assertRaisesRegex(ValueError, "security database"):
            report.review(self.current)


class ReleasePlanTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plan, self.repairs, self.errors, self.summary = (
            self.work / name for name in ("builds", "repairs", "errors", "summary"))
        self.enterContext(patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(self.summary)))
        self.notices = self.enterContext(redirect_stdout(io.StringIO()))
        self.builds = "v22.25.0 arm64\nv24.25.0 x64\nv24.25.0 arm64\n"
        self.related = "v22.25.0 x64\n"
        self.other = "v26.15.1 arm64\n"
        self.previous = "v26.15.1 x64\n"
        self.plan.write_text(self.builds)
        self.repairs.write_text(self.related + self.other)
        self.errors.write_text(self.previous)
        self.records = {
            "node-v22.9.1": {"alpine": "3.21", "musl": "1.2.5-r1"},
            "node-v22.10.0": {"alpine": "3.22", "musl": "1.2.5-r10"},
            "node-v22.10.0-r2": {"alpine": "3.22", "musl": "1.2.5-r13"}}
        self.enterContext(patch.object(report, "RELEASES", self.records))

    def run_check(self, status):
        with patch.object(report, "check", side_effect=[status]) as check:
            report.preflight(self.plan, self.repairs, self.errors)
        check.assert_called_once_with()
        return self.summary.read_text()

    def test_matching_pins_preserve_the_entire_plan(self):
        summary = self.run_check(0)
        self.assertEqual(self.plan.read_text(), self.builds)
        self.assertEqual(self.repairs.read_text(), self.related + self.other)
        self.assertEqual(self.errors.read_text(), self.previous)
        self.assertIn("node-v22.10.0-r2", summary)
        self.assertIn("v24.25.0 has no registered baseline", summary)
        self.assertNotIn("::error::", self.notices.getvalue())

    def test_hold_only_versions_that_need_compilation(self):
        for status in (2, 3, TimeoutError("::warning::untrusted")):
            with self.subTest(status=status):
                self.plan.write_text(self.builds)
                self.repairs.write_text(self.related + self.other)
                self.errors.write_text(self.previous)
                summary = self.run_check(status)
                self.assertEqual(self.plan.read_text(), "")
                self.assertEqual(self.repairs.read_text(), self.other)
                self.assertEqual(self.errors.read_text(), self.previous + self.builds + self.related)
                self.assertIn("Builds on hold", summary)
                self.assertIn("::error::", self.notices.getvalue())
                self.assertNotIn("untrusted", summary + self.notices.getvalue())

    def test_daily_review_without_fresh_builds_only_warns(self):
        self.plan.write_text("")
        self.assertIn("Daily platform review", self.run_check(2))
        self.assertIn("::warning::", self.notices.getvalue())
        self.assertEqual(self.repairs.read_text(), self.related + self.other)
        self.assertEqual(self.errors.read_text(), self.previous)

    def test_unexpected_target_is_not_interpreted_as_a_version(self):
        self.plan.write_text("::warning::untrusted arm64\n")
        with self.assertRaises(ValueError):
            report.preflight(self.plan, self.repairs, self.errors)
        self.assertFalse(self.summary.exists())

    def test_workflow_checks_the_final_release_plan_without_credentials(self):
        # Run the actual step with offline release and platform sources.
        jobs = yaml.safe_load((SCRIPTS.parent / "workflows/build-node.yml").read_text())["jobs"]
        decide = next(s["run"] for s in jobs["plan"]["steps"] if s.get("id") == "decide")
        scripts = self.work / ".github/scripts"
        scripts.mkdir(parents=True)
        (scripts / "node-release.sh").write_text('printf "%s" "$BUILDS"\n')
        (scripts / "node_policy.py").write_text('print("v24.25.0")\n')
        (scripts / "check-platform-updates.py").write_text(
            'import os, sys, pathlib\n'
            'assert "GH_TOKEN" not in os.environ and "GITHUB_TOKEN" not in os.environ\n'
            'assert sys.argv[1] == "--plan"\n'
            'pathlib.Path("called").touch()\n'
            'builds, repairs, failures = map(pathlib.Path, sys.argv[2:])\n'
            'failures.write_text(builds.read_text())\n'
            'builds.write_text("")\n')
        output, called = self.work / "outputs", self.work / "called"
        for event, ref, exact, builds, expected in (
                ("schedule", "main", "", self.builds, True),
                ("schedule", "main", "", "", True),
                ("workflow_dispatch", "main", "", self.builds, True),
                ("push", "main", "", self.builds, True),
                ("workflow_dispatch", "main", "", "", False),
                ("workflow_dispatch", "main", "v24.25.0", "", False),
                ("workflow_dispatch", "other", "", self.builds, False),
                ("pull_request", "main", "", "", False)):
            with self.subTest(event=event, ref=ref, exact=exact, builds=builds):
                output.write_text("")
                called.unlink(missing_ok=True)
                env = dict(PATH=os.environ["PATH"], GITHUB_EVENT_NAME=event, DEFAULT_BRANCH="main", MAJOR_INPUT="all",
                           GITHUB_REF="refs/heads/" + ref, REPO_PRIVATE="false", NODE_VERSION=exact,
                           RUNNER_TEMP=str(self.work), GITHUB_OUTPUT=str(output), GITHUB_REPOSITORY="test/test",
                           GH_TOKEN="test", GITHUB_TOKEN="test", CHECK_RECOVERY="false", BUILDS=builds)
                run = subprocess.run(["bash", "-ec", decide], cwd=self.work, env=env, capture_output=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(called.exists(), expected)
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(json.loads(values["failures"]), builds.splitlines() if expected else [])
                if expected:
                    self.assertEqual(values["has_work"], "false")
                    for key in ("versions", "releases", "finalize"):
                        self.assertEqual(json.loads(values[key]), [])


class PlatformAlertTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 21, tzinfo=timezone.utc)
        self.pins = self.enterContext(patch.object(security, "dockerfile_pins",
                                                  return_value=("3.25@sha256:" + "a" * 64, "1.2.6-r7")))
        self.records = {"node-v26.15.0": {"alpine": "3.22", "musl": "1.2.5-r13"},
                        "node-v26.15.1": {"alpine": "3.25", "musl": "1.2.6-r7"},
                        "0.2.0": {}}
        self.enterContext(patch.object(security, "RELEASES", self.records))
        self.rules = Policy({"tracked_majors": [22, 24, 26], "verify_only_majors": [],
                             "regression_version": "v26.13.1"})
        self.enterContext(patch.object(security, "policy", return_value=self.rules))
        self.lifecycle = {"latest_stable": "v3.26", "release_branches": [
            {"rel_branch": "v3.22", "eol_date": "2027-05-01",
             "repos": [{"name": "main"}, {"name": "community", "eol_date": "2025-11-01"}]},
            {"rel_branch": "v3.25", "eol_date": "2028-11-01",
             "repos": [{"name": "main"}, {"name": "community", "eol_date": "2027-05-01"}]}]}
        self.fixes = {"3.22": {"1.2.5-r13": ["CVE-2026-11111"]},
                      "3.25": {"1.2.6-r6": ["CVE-2026-11111"]}}
        self.errors = set()
        self.requests = self.enterContext(patch.object(security, "fetch", side_effect=self.fetch))

    def fetch(self, url):
        if url == security.LIFECYCLE:
            return json.dumps(self.lifecycle)
        for series, records in self.fixes.items():
            if url == f"https://secdb.alpinelinux.org/v{series}/main.json":
                if series in self.errors:
                    raise TimeoutError("untrusted details")
                return json.dumps({"distroversion": "v" + series, "reponame": "main", "archs": security.ARCHES,
                                   "packages": [{"pkg": {"name": "musl", "secfixes": records}}]})
        self.fail(url)

    def findings(self, repo=security.REPOSITORY):
        return [(code, message) for code, message in security.platform_checks(repo, self.now)
                if code and code != "historical"]

    def verify_only_line(self):
        rules = Policy({"tracked_majors": [24, 26], "verify_only_majors": [22],
                        "regression_version": "v26.13.1"}, retirements={"v26.15.0": "v26.15.1"})
        security.policy.return_value = rules
        self.records["node-v22.24.0"] = self.records["node-v26.15.0"]
        self.fixes["3.22"]["1.2.5-r14"] = ["CVE-2026-77777"]
        self.lifecycle["release_branches"][0]["eol_date"] = "2026-12-21"

    def test_verify_only_and_retired_sources_keep_history_without_extra_vendor_requests(self):
        self.verify_only_line()
        self.records["node-v22.24.0-r2"] = self.records["node-v22.24.0"]
        rows = list(security.platform_checks(security.REPOSITORY, self.now))
        self.assertEqual(self.requests.call_count, 2)  # Alpine lifecycle and the builder's SecDB only.
        self.assertEqual([code for code, _ in rows], ["", "historical", "historical"])
        self.assertIn("node-v22.24.0-r2 (verify-only)", rows[1][1])
        self.assertIn("support ended 2026-12-21", rows[1][1])
        self.assertIn("No current musl comparison", rows[1][1])
        self.assertIn("node-v26.15.0 (retired)", rows[2][1])
        self.assertFalse(any(code == "historical" for code, _ in security.platform_checks("other/repo", self.now)))

    def test_shared_platform_still_alerts_for_the_maintained_line(self):
        self.verify_only_line()
        self.records["node-v24.24.0"] = self.records["node-v22.24.0"]
        rows = list(security.platform_checks(security.REPOSITORY, self.now))
        self.assertEqual(self.requests.call_count, 3)
        self.assertEqual([code for code, _ in rows], ["", "alpine", "musl", "historical", "historical"])
        self.assertIn("(node-v24.24.0)", rows[2][1])
        self.assertNotIn("node-v22", rows[2][1])
        self.assertIn("Predates the 1.2.5-r14 musl security fix", rows[3][1])
        self.errors.add("3.22")
        self.assertEqual([code for code, _ in self.findings()], ["alpine", "unknown"])

    def test_historical_revision_cannot_suppress_builder_or_current_revision_checks(self):
        self.verify_only_line()
        self.records["node-v22.24.0"] = {"alpine": "3.25", "musl": "1.2.6-r4"}
        rows = list(security.platform_checks(security.REPOSITORY, self.now))
        self.assertIn("Predates the 1.2.6-r6", rows[1][1])
        self.assertEqual(self.findings(), [])
        self.fixes["3.25"]["1.2.6-r8"] = ["CVE-2026-88888"]
        alert, = self.findings()
        self.assertIn("(builder, node-v26.15.1)", alert[1])
        self.lifecycle = None
        rows = list(security.platform_checks(security.REPOSITORY, self.now))
        self.assertEqual([code for code, _ in rows], ["unknown", "musl", "historical", "historical"])
        self.assertIn("support date unavailable", rows[-1][1])

    def test_no_alert_for_routine_updates_or_before_legacy_main_expires(self):
        self.assertEqual(self.findings(), [])
        self.assertEqual(self.requests.call_count, 3)
        self.now = self.now.replace(year=2027, month=5, day=1)
        self.assertEqual([code for code, _ in self.findings()], ["alpine", "alpine"])
        self.assertIn("3.25 community", self.findings()[0][1])
        self.assertIn("3.22 main", self.findings()[1][1])

    def test_musl_reports_a_newer_fix_only_in_the_affected_series(self):
        self.fixes["3.22"]["1.2.5-r14"] = ["CVE-2026-77777 ::warning::untrusted"]
        self.fixes["3.25"]["1.2.6-r10"] = ["CVE-2026-88888"]
        current, old = self.findings()
        self.assertEqual([current[0], old[0]], ["musl", "musl"])
        self.assertIn("builder, node-v26.15.1", current[1])
        self.assertIn("CVE-2026-88888", current[1])
        self.assertNotIn("CVE-2026-77777", current[1])
        self.assertIn("node-v26.15.0", old[1])
        self.assertNotIn("untrusted", old[1])
        self.assertNotIn("CVE-2026-11111", old[1])
        self.assertIn("(builder)", self.findings("another/repository")[0][1])

    def test_ove_remains_on_published_packages_until_the_old_sources_are_retired(self):
        self.fixes["3.25"]["1.2.6-r9"] = ["OVE-20261229-0001 ::warning::untrusted"]
        self.fixes["3.22"]["1.2.5-r14"] = ["OVE-20261229-0001"]
        self.records["node-v22.24.0"] = self.records["node-v26.15.0"]
        self.records["node-v24.24.0"] = self.records["node-v26.15.0"]
        self.rules.retirements["v26.15.0"] = "v26.15.1"
        self.pins.return_value = self.pins.return_value[0], "1.2.6-r9"
        current, older = self.findings()
        for code, message in (current, older):
            self.assertEqual(code, "musl")
            self.assertIn("Review OVE-20261229-0001 at", message)
            self.assertNotIn("builder", message)
            self.assertNotIn("untrusted", message)
        self.assertIn("(node-v26.15.1)", current[1])
        self.assertIn("(node-v22.24.0, node-v24.24.0)", older[1])
        for major in (22, 24, 26):
            self.records[f"node-v{major}.99.0"] = {"alpine": "3.25", "musl": "1.2.6-r9"}
        self.assertEqual(self.findings(), [current, older])
        for source in ("v22.24.0", "v24.24.0", "v26.15.1"):
            self.rules.retirements[source] = source.split(".")[0] + ".99.0"
        self.assertEqual(self.findings(), [])

    def test_unrecognized_security_note_still_alerts_without_raw_text(self):
        self.fixes["3.25"]["1.2.6-r10"] = ["upstream notice ::warning::untrusted"]
        (code, message), = self.findings()
        self.assertEqual(code, "musl")
        self.assertIn("Review the SecDB notes at", message)
        self.assertNotIn("untrusted", message)

    def test_missing_community_date_does_not_extend_support_or_hide_expired_main(self):
        old, builder = self.lifecycle["release_branches"]
        old["repos"].pop()  # Historical static musl only depends on main.
        self.assertEqual(self.findings(), [])
        del builder["repos"][1]["eol_date"]
        builder["eol_date"] = "2026-12-21"
        self.assertEqual([code for code, _ in self.findings()], ["alpine", "unknown"])

    def test_supersession_requires_a_recorded_revision_of_the_exact_source(self):
        self.fixes["3.22"]["1.2.5-r14"] = ["CVE-2026-77777"]
        self.assertEqual(self.findings()[0][0], "musl")
        self.records["node-v26.15.0-r2"] = self.records["node-v26.15.0"]
        self.records["node-v26.15.0-r10"] = self.records["node-v26.15.1"]
        self.assertEqual(self.findings(), [])
        self.records["node-v24.0.1"] = self.records["node-v26.15.0"]
        self.assertIn("node-v24.0.1", self.findings()[0][1])

    def test_retirement_excludes_only_that_source_and_its_revisions(self):
        self.records["node-v26.15.0-r2"] = self.records["node-v26.15.0"]
        self.fixes["3.22"]["1.2.5-r14"] = ["CVE-2026-77777"]
        self.assertIn("node-v26.15.0-r2", self.findings()[0][1])
        self.rules.retirements["v26.15.0"] = "v26.15.1"
        self.assertEqual(self.findings(), [])
        self.records["node-v24.24.0"] = self.records["node-v26.15.0"]
        self.fixes["3.25"]["1.2.6-r8"] = ["CVE-2026-88888"]
        active, historical = self.findings()
        self.assertIn("builder, node-v26.15.1", active[1])
        self.assertIn("node-v24.24.0", historical[1])
        self.assertNotIn("node-v26.15.0", historical[1])
        self.assertIn("(builder)", self.findings("another/repository")[0][1])

    def test_unknown_cannot_hide_a_confirmed_alert_or_leak_untrusted_data(self):
        self.errors.add("3.25")
        self.fixes["3.22"]["1.2.5-r14"] = ["CVE-2026-77777"]
        self.lifecycle = None
        findings = self.findings()
        self.assertEqual([code for code, _ in findings], ["unknown", "unknown", "musl"])
        self.assertNotIn("untrusted", str(findings))
        self.fixes["3.22"] = {"1.2.5-r13": []}
        self.assertEqual([code for code, _ in self.findings()], ["unknown"] * 3)


if __name__ == "__main__":
    unittest.main()
