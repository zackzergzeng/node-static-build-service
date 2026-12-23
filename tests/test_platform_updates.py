"""Offline checks for the Alpine upgrade report. No registry calls or installations."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import unittest
from unittest.mock import patch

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
        return [(code, message) for code, message in security.platform_checks(repo, self.now) if code]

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
