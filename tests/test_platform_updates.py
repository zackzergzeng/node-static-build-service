"""Offline checks for the Alpine upgrade report. No registry calls or installations."""
from contextlib import redirect_stdout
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


if __name__ == "__main__":
    unittest.main()
