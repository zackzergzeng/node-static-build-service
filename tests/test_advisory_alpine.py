"""Exercise the read-only Alpine report with small offline vendor responses."""
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import advisory_alpine as alpine
from node_platform import PACKAGES


def archive(records):
    data = "\n\n".join(f"P:{n}\nV:{v}\no:{o}\nA:{a}" for n, v, o, a in records).encode()
    out = BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        index = tarfile.TarInfo("APKINDEX")
        index.size = len(data)
        tar.addfile(index, BytesIO(data))
    return out.getvalue()


def secdb(repo, entries, branch="3.25"):
    return json.dumps({"distroversion": "v" + branch, "reponame": repo, "archs": ["aarch64", "x86_64"],
                       "packages": [{"pkg": {"name": k, "secfixes": v}} for k, v in entries.items()]}).encode()


class AdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.packages = [{"tag": "node-v26.15.1", "status": "active", "arch": a, "alpine": "3.25",
                          "builder": {"apks": ["musl-1.2.6-r7", "libstdc++-15.2.0-r9",
                                               "libcrypto3-3.5.10-r0", "github-cli-2.106.0-r0"]}}
                         for a in ("x64", "arm64")]
        self.main = {"musl": {"1.2.6-r6": ["CVE-2026-1111"]},
                     "gcc": {"15.2.0-r10": ["CVE-2026-1234 CVE-2026-1324"]},
                     "openssl": {"0": ["CVE-2026-4567"], "3.5.10-r1": ["CVE-2026-2345"]}}
        self.unavailable = ""
        self.sources = self.enterContext(patch.object(alpine, "fetch", side_effect=self.fetch))
        self.apk = self.enterContext(patch.object(alpine.subprocess, "check_output", side_effect=self.apktest))

    def fetch(self, url):
        if self.unavailable and self.unavailable in url:
            raise OSError("offline")
        if url.endswith("main.json"):
            return secdb("main", self.main)
        if url.endswith("community.json"):
            return secdb("community", {"other": {"1-r1": ["CVE-2026-3456"]}})
        arch = url.split("/")[-2]
        if "community" in url:
            return archive([("github-cli", "2.106.0-r0", "github-cli", arch)])
        return archive([("libstdc++", "15.2.0-r10" if arch == "x86_64" else "15.2.0-r9", "gcc", arch),
                        ("libcrypto3", "3.5.10-r1", "openssl", arch), ("musl", "1.2.6-r7", "musl", arch)])

    def apktest(self, cmd, *, input, **kw):
        self.assertIn("--read-only", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "none")
        self.assertTrue(any(a.startswith("alpine:") and "@sha256:" in a for a in cmd))
        # All fixture comparisons are within an upstream version.
        def revision(v):
            return int(v.split("-r")[-1])
        return "\n".join("<" if revision(a) < revision(b) else ">" if revision(a) > revision(b) else "="
                         for a, b in (line.split() for line in input.splitlines()))

    def review(self):
        result = alpine.review({"packages": self.packages})
        return {(p["arch"], p["package"]): p for p in result["packages"]}, result["errors"]

    def test_origin_revisions_static_build_tools_and_split_mirror_availability(self):
        rows, errors = self.review()
        self.assertFalse(errors)
        self.assertEqual(len(rows), 8)
        self.assertEqual(self.sources.call_count, 6)  # Two shared feeds, four architecture indexes.
        self.apk.assert_called_once()
        for arch in ("x64", "arm64"):
            self.assertEqual(rows[arch, "musl"]["status"], "no-newer-fix")
            lib = rows[arch, "libstdc++"]
            self.assertEqual((lib["origin"], lib["scope"], lib["status"]), ("gcc", "static", "review"))
            self.assertEqual(lib["fixes"], [{"fixed": "15.2.0-r10", "ids": ["CVE-2026-1234", "CVE-2026-1324"],
                                             "in_index": arch == "x64"}])
            ssl = rows[arch, "libcrypto3"]
            self.assertEqual((ssl["origin"], ssl["scope"]), ("openssl", "build-tool"))
            self.assertEqual(ssl["unversioned"], ["CVE-2026-4567"])
            self.assertEqual(len(ssl["fixes"]), 1)
            self.assertEqual(rows[arch, "github-cli"]["status"], "no-versioned-record")

    def test_one_failing_index_never_uses_the_other_architecture(self):
        self.unavailable = "main/aarch64"
        rows, errors = self.review()
        self.assertTrue(errors)
        self.assertEqual(rows["arm64", "musl"]["status"], "unknown")
        self.assertEqual(rows["x64", "musl"]["status"], "no-newer-fix")
        self.assertEqual(rows["arm64", "github-cli"]["repository"], "community")

    def test_ove_ids_survive_secdb_review_and_are_deduplicated(self):
        self.main["musl"]["1.2.6-r9"] = ["OVE-20261229-0001", "OVE-20261229-0001 (CVE-2026-12345)"]
        self.main["openssl"]["0"] = ["GHSA-2345-abcd-6789 ALPINE-987 OVE-20261229-0002"]
        rows, errors = self.review()
        self.assertFalse(errors)
        for arch in ("x64", "arm64"):
            self.assertEqual(rows[arch, "musl"]["fixes"], [
                {"fixed": "1.2.6-r9", "ids": ["CVE-2026-12345", "OVE-20261229-0001"], "in_index": False}])
            self.assertEqual(rows[arch, "libcrypto3"]["unversioned"],
                             ["ALPINE-987", "GHSA-2345-abcd-6789", "OVE-20261229-0002"])
        self.assertEqual(alpine.fix_ids(["OVE-2026-0001 OVE-20261229-00012 xOVE-20261229-0001"]), [])

    def test_retired_and_legacy_never_inherit_todays_apks(self):
        self.packages[0]["status"] = "retired"
        self.packages[1].update(builder=None, static={"musl": "1.2.6-r7"})
        rows, errors = self.review()
        self.assertFalse(errors)
        self.assertEqual(list(rows), [("arm64", "musl")])
        self.assertEqual(self.sources.call_count, 2)

    def test_missing_and_malformed_vendor_data_and_tool_errors_are_unknown(self):
        for failure in ["main.json", "invalid", "no_comparator", "wrong_branch"]:
            with self.subTest(failure=failure), patch.dict(self.main):
                self.apk.side_effect = self.apktest
                self.unavailable = failure
                if failure == "invalid":
                    self.main["musl"] = {"3.6.1-r2": []}
                elif failure == "no_comparator":
                    self.apk.side_effect = subprocess.TimeoutExpired("docker", 30)
                elif failure == "wrong_branch":
                    self.sources.side_effect = lambda url: (secdb("main", self.main, "3.22")
                                                            if url.endswith("main.json") else self.fetch(url))
                rows, errors = self.review()
                self.assertEqual(rows["arm64", "musl"]["status"], "unknown")
                if failure == "no_comparator":
                    self.assertIn("timeout", " ".join(errors))
                if failure == "wrong_branch":
                    self.assertIn("invalid data", " ".join(errors))

    def test_damaged_index_does_not_consume_records_for_another_architecture(self):
        self.sources.side_effect = lambda url: (b"\x1f\x8b\x08\x00" + bytes(6) + b"\xff" * 30
                                                if "/aarch64/" in url else self.fetch(url))
        rows, errors = self.review()
        self.assertTrue(errors)
        self.assertEqual(rows["arm64", "musl"]["status"], "unknown")
        self.assertEqual(rows["x64", "musl"]["status"], "no-newer-fix")

    def test_ambiguous_index_versions_and_untrusted_apk_inputs(self):
        with self.assertRaises(ValueError):
            alpine.lookup({"main": {"a": {("one", "1-r0"), ("two", "1-r0")}}}, "a", "1-r0")
        with self.assertRaises(ValueError):
            alpine.compare_versions({("1-r0\nother", "2-r0")})
        self.apk.assert_not_called()
        for values in [["bad"], ["name-3-r1", "name-3-r2"], []]:
            with self.assertRaises(ValueError):
                alpine.packages({"builder": {"apks": values}})

    def test_live_builder_requires_actual_arch_and_pins(self):
        apks = [name + "-1.2.6-r7" for name in PACKAGES]
        snapshot = {"alpine": "3.25.1", "apks": apks, "image": "alpine:3.25", "arch": "x86_64"}
        with patch.object(alpine, "dockerfile_pins", return_value=("3.25", "1.2.6-r7")):
            self.assertEqual(alpine.builder("x64", snapshot)["tag"], "builder")
            with self.assertRaises(ValueError):
                alpine.builder("arm64", snapshot)
            with self.assertRaises(ValueError):
                alpine.builder("x64", dict(snapshot, image="alpine:3.22"))


if __name__ == "__main__":
    unittest.main()
