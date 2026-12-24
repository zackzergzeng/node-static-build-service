"""Offline Node / installed npm review tests using the host's npm semver."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import advisory_node as node
import advisory_npm as npm


def package(tag="v26.1.0", arch="arm64", status="active"):
    return {"tag": "node-" + tag, "arch": arch, "status": status, "source": tag.partition("-r")[0],
            "installed": [], "runtime": None, "resolved": {"openssl": "3.5.0"}, "source_only": ["openssl"]}


def advisory(r=">= 1.0.0, < 1.0.2", name="@example/module"):
    return {"type": "reviewed", "withdrawn_at": None, "severity": "moderate",
            "ghsa_id": "GHSA-2345-6789-2345", "cve_id": "CVE-2025-1111",
            "vulnerabilities": [{"package": {"name": name, "ecosystem": "npm"},
                                 "vulnerable_version_range": r, "first_patched_version": "1.0.2"}]}


class NpmTests(unittest.TestCase):
    def setUp(self):
        self.sample = package()
        self.sample["installed"] = [{"name": "@example/module", "version": v,
                                     "path": f"lib/node_modules/npm/{i}/node_modules/@example/module"}
                                    for i, v in enumerate(("1.0.0", "1.0.0", "1.0.2"))]
        self.inventory = {"packages": [self.sample, dict(self.sample, arch="x64"),
                                       dict(self.sample, status="retired"), dict(self.sample, status="superseded")]}

    def test_semver_boundaries_and_ambiguous_ranges(self):
        cases = {("1.0.1", ">= 1.0.0, < 1.0.2"): True, ("1.0.2", ">= 1.0.0, < 1.0.2"): False,
                 ("1.0.1", "^0.9.0 || ~1.0.0"): True, ("2.1.0", "^1.1.0"): False,
                 ("1.0.1", ""): None, ("1.0.0", ">1.0.1,"): None, ("2.1.0", "1.x ||"): None,
                 ("1.2.0-rc.0", "< 1.2.1"): None, ("bad", "*"): None, ("1.2.3", "??"): None}
        self.assertEqual(npm.satisfies(cases), cases)

    def test_scoped_names_distinct_paths_versions_revisions_and_withdrawals(self):
        data = [advisory(), advisory(), dict(advisory("*"), withdrawn_at="2026-10-01"),
                advisory("*", "other"), dict(advisory("*"), type="unreviewed")]
        with patch.object(npm, "fetch_advisories", return_value=data) as fetch:
            result = npm.review(self.inventory)
        fetch.assert_called_once_with(["@example/module"])
        first, second = result["packages"]
        self.assertEqual([first["status"], second["status"]], ["review", "no-match"])
        self.assertEqual(len(first["locations"]), 4)
        self.assertEqual(len(second["locations"]), 2)
        self.assertEqual(list(first["advisories"]), ["CVE-2025-1111"])
        self.assertEqual([r["ghsa"] for r in first["advisories"]["CVE-2025-1111"]], ["GHSA-2345-6789-2345"])

    def test_unknown_scope_ghsa_only_and_missing_comparator(self):
        with patch.object(npm, "fetch_advisories", return_value=[advisory("broken"), dict(advisory(), cve_id=None)]):
            first, second = npm.review(self.inventory)["packages"]
            self.assertIn("GHSA-2345-6789-2345", first["advisories"])
            self.assertTrue(first["uncertain"])
            self.assertEqual(second["status"], "unknown")
            with patch.object(npm.shutil, "which", return_value=None):
                self.assertTrue(all(p["status"] == "unknown" for p in npm.review(self.inventory)["packages"]))

    def test_gh_only_receives_names_and_follows_bounded_pages(self):
        pages = [json.dumps([advisory()] * 100).encode(), b"[]"]
        with patch.object(subprocess, "check_output", side_effect=pages) as run:
            self.assertEqual(len(npm.fetch_advisories(["@example/module", "npm"])), 100)
        for i, call in enumerate(run.call_args_list, 1):
            query = parse_qs(urlsplit(call.args[0][-1]).query)
            self.assertEqual(query["affects"], ["@example/module,npm"])
            self.assertEqual(query["page"], [str(i)])
        with patch.object(subprocess, "check_output", return_value=pages[0]) as run:
            with self.assertRaises(ValueError):
                npm.fetch_advisories(["npm"])
            self.assertEqual(run.call_count, 5)

    def test_partial_failure_and_rate_limit_are_not_clean(self):
        self.sample["installed"] = [{"name": f"m{i:02}", "version": "1.0.0", "path": "lib"} for i in range(43)]
        limit = subprocess.CalledProcessError(1, ["gh"], stderr=b"rate limit exceeded private detail")
        with patch.object(npm, "fetch_advisories", side_effect=[[], limit]) as fetch:
            result = npm.review({"packages": [self.sample]})
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("rate limited", str(result["errors"]))
        self.assertNotIn("private detail", str(result))
        self.assertEqual(sum(p["status"] == "unknown" for p in result["packages"]), 23)

    def test_invalid_name_no_execution_and_no_unreviewed_fallback(self):
        self.sample["installed"] = [{"name": "a,b", "version": "1.0.0", "path": "lib"}]
        with patch.object(npm, "fetch_advisories", return_value=[{}]) as fetch:
            result = npm.review({"packages": [self.sample]})
            fetch.assert_not_called()
            self.assertEqual(result["packages"][0]["status"], "unknown")
            self.sample["installed"][0]["name"] = "npm"
            self.assertTrue(npm.review({"packages": [self.sample]})["errors"])


def feed(*links):
    return ("<rss><channel>" + "".join(f"<item><link>{url}</link></item>" for url in links)
            + "</channel></rss>").encode()


class NodeTests(unittest.TestCase):
    def setUp(self):
        self.source = package()
        self.fixed = package("v26.1.1-r2", "x64", "unregistered")
        self.fixed["runtime"] = {"openssl": "3.5.7", "v8": "", "uv": "1.52.1"}
        self.inventory = {"packages": [self.source, self.fixed, package(status="retired")]}
        self.ref = node.BLOG + "test-notice"
        self.index = [{"version": "v26.1.0", "security": False}, {"version": "v26.1.1", "security": False},
                      {"version": "v27.1.2", "security": True}, {"version": "v26.2.0-rc.0", "security": True}]
        self.core = {"1": {"cve": ["CVE-2026-1001"], "patched": "^26.1.1", "vulnerable": "26.x",
                           "ref": self.ref + "/"}}
        self.data = {node.FEED: feed(self.ref)}
        self.fetch = self.enterContext(patch.object(node, "fetch", side_effect=self.read))

    def read(self, url):
        if url == node.INDEX:
            return json.dumps(self.index)
        if url == node.CORE:
            return json.dumps(self.core)
        if url in self.data:
            return self.data[url]
        raise TimeoutError("internal detail")

    def test_patched_range_and_runtime_only_evidence(self):
        result = node.review(self.inventory)
        self.assertFalse(result["errors"])
        before, after = result["packages"]
        self.assertEqual(before["status"], "review")
        self.assertEqual(before["advisories"][0]["cve"], ["CVE-2026-1001"])
        self.assertIsNone(before["manual_review"]["openssl"])
        self.assertEqual(after["status"], "no-match")
        self.assertEqual(after["manual_review"]["openssl"], "3.5.7")
        self.assertIsNone(after["manual_review"]["v8"])
        self.assertIsNone(after["manual_review"]["sqlite"])

    def test_security_line_only_and_ambiguous_scope(self):
        self.index[1]["security"] = True
        self.core["1"]["vulnerable"] = "???"
        before, after = node.review(self.inventory)["packages"]
        self.assertTrue(before["newer"])
        self.assertEqual(before["uncertain"], ["1"])
        self.assertEqual(before["advisories"], [])
        self.assertEqual(after["latest_security"], "v26.1.1")
        self.assertFalse(after["newer"])

    def test_official_notice_without_security_flag_requires_manual_review(self):
        self.core["1"]["vulnerable"] = "24.x"
        self.data[node.FEED] = feed(node.BLOG + "new", self.ref)
        self.data[node.SOURCE + "new.md"] = (
            b"- [Node.js 26.1.1](https://nodejs.org/en/blog/release/v26.1.1)\n"
            b"- [Node.js v24.9.0](/blog/release/v24.9.0/)\n"
            b"- [Node.js v26.1.3](/blog/release/v26.1.4/)\n")
        result = node.review(self.inventory)
        self.assertEqual(result["unindexed_notices"][0]["releases"], ["v24.9.0", "v26.1.1"])
        before, after = result["packages"]
        self.assertEqual(before["status"], "review")
        self.assertEqual(before["advisories"], [])
        self.assertEqual(after["status"], "unknown")

    def test_invalid_links_never_followed_or_mistaken_for_coverage(self):
        for bad in ("https://example.org/not-a-notice", node.BLOG + "../../outside", node.BLOG + "a?q=x"):
            self.data[node.FEED] = feed(bad)
            self.fetch.reset_mock()
            result = node.review(self.inventory)
            self.assertEqual(self.fetch.call_count, 3)
            self.assertTrue(result["errors"])
            self.assertEqual(result["packages"][-1]["status"], "unknown")

    def test_missing_index_data_bad_core_ranges_or_unavailable_feed(self):
        self.index.pop(1)
        self.core.clear()
        self.data.clear()
        result = node.review(self.inventory)
        self.assertEqual(len(result["errors"]), 3)
        self.assertIn("timeout", str(result["errors"]))
        self.assertNotIn("internal detail", str(result))
        self.assertEqual(result["packages"][0]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
