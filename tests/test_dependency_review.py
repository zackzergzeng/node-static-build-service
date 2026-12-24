"""Report integration with no network, credentials, package execution or writes to GitHub."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import dependency_review as report
from node_platform import PACKAGES


def target(arch):
    return {"tag": "node-v26.1.0", "source": "v26.1.0", "arch": arch, "revision": 1,
            "evidence": "legacy", "builder": None, "alpine": "3.22", "static": {"musl": "1.2.6-r1"},
            "archive_sha256": "1" * 64, "binary_sha256": "2" * 64, "release_id": 123,
            "runtime": None, "installed": [{"name": "npm", "version": "11.1.0", "path": "lib/node_modules/npm"}],
            "status": "active", "replacement": None}


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.builders = self.temp / "builders"
        self.builders.mkdir()
        self.now = datetime.now(timezone.utc)
        self.input = {"schema": 1, "generated_at": self.now.isoformat(), "repository": report.REPOSITORY,
                      "packages": [target("arm64"), target("x64")]}
        self.files = {}
        for arch, machine in report.alpine.MACHINES.items():
            data = {"arch": machine, "apks": [p + "-1.2.6-r7" for p in PACKAGES],
                    "image": "alpine:3.25", "alpine": "3.25.1"}
            path = self.builders / f"{arch}.json"
            path.write_text(json.dumps(data))
            self.files[arch] = path
        self.enterContext(patch.object(report.alpine, "dockerfile_pins", return_value=("3.25", "1.2.6-r7")))
        for module in (report.alpine, report.node, report.npm):
            self.enterContext(patch.object(module, "fetch" if module != report.npm else "fetch_advisories",
                                           side_effect=TimeoutError("private detail")))
        self.enterContext(patch.object(report.npm, "satisfies", side_effect=ValueError()))
        self.enterContext(patch.object(report.alpine, "compare_versions", return_value={}))

    def raw(self):
        return json.dumps(self.input).encode()

    def run_review(self):
        return report.review(self.raw(), self.builders, self.now)

    def test_fresh_verified_pairs_only(self):
        raw = self.raw()
        for age in (36, 100, -1):
            with self.assertRaises(ValueError):
                report.inventory(raw, self.now + timedelta(hours=age))
        for bad in ({"repository": "other/repo"}, {"schema": 0}, {"packages": [target("x64")]},
                    {"packages": [target("x64"), target("x64"), target("arm64")]}, {"packages": []}):
            with self.assertRaises(ValueError):
                report.inventory(json.dumps(dict(self.input, **bad)), self.now)

    def test_mixed_builder_architectures_remain_separate_from_history(self):
        self.files["arm64"].write_bytes(self.files["x64"].read_bytes())
        result = self.run_review()
        self.assertEqual([p["arch"] for p in result["builders"]], ["x64"])
        self.assertIn("Current arm64 builder (invalid data)", result["sources"]["alpine"]["errors"])
        rows = result["sources"]["alpine"]["packages"]
        self.assertTrue(all(row["alpine"] == "3.22" for row in rows if row["tag"] != "builder"))
        self.assertEqual(sum(p["tag"] == "builder" for p in rows), len(PACKAGES))

    def test_unavailable_upstreams_and_retired_migration(self):
        for arch in report.alpine.MACHINES:
            self.input["packages"].append(dict(target(arch), tag="node-v26.0.0", source="v26.0.0",
                                                status="retired", replacement="v26.1.0"))
        result = self.run_review()
        self.assertEqual(result["maintained"], 2)
        self.assertEqual(result["components_sha256"], hashlib.sha256(self.raw()).hexdigest())
        for source in result["sources"].values():
            self.assertIn("timeout", str(source["errors"]))
            self.assertTrue(source["counts"]["unknown"])
        text = report.summary(result)
        self.assertNotIn("private detail", text)
        self.assertIn("retired", text)
        self.assertIn("v26.1.0", text)
        self.assertIn("Incomplete npm data", text)

    def test_source_deadline_isolated_and_timer_restored(self):
        handler = signal.getsignal(signal.SIGALRM)
        with patch.object(report.node, "review", side_effect=lambda _: signal.raise_signal(signal.SIGALRM)):
            result = self.run_review()
        self.assertEqual(result["sources"]["node"]["errors"], ["Node check (timeout)"])
        self.assertTrue(result["sources"]["npm"]["packages"])
        self.assertEqual(signal.getsignal(signal.SIGALRM), handler)
        self.assertEqual(signal.alarm(0), 0)

    def test_cannot_inject_markdown_or_commands(self):
        injected = "name" + chr(96) + "|\n::warning::private\n[bad](https://example.org)"
        row = {"name": injected, "version": "2.3.0", "locations": [{"tag": injected, "arch": "arm64"}],
               "status": "review", "advisories": {"CVE-2026-1234": [{}]}, "uncertain": []}
        with patch.object(report.npm, "review", return_value={"errors": [], "packages": [row]}):
            result = self.run_review()
        text = report.summary(result)
        self.assertNotIn("\n::", text)
        self.assertNotIn("[bad]", text)
        self.assertEqual(result["sources"]["npm"]["packages"][0]["action"], "npm")
        self.assertEqual(result["sources"]["npm"]["packages"][0]["name"], injected)

    def test_cli_keeps_original_evidence_and_refuses_to_replace_a_report(self):
        source = self.temp / "components.json"
        source.write_bytes(self.raw())
        summary = self.temp / "summary"
        with patch.dict(report.os.environ, GITHUB_STEP_SUMMARY=str(summary)):
            report.main(source, self.builders)
            with self.assertRaises(FileExistsError):
                report.main(source, self.builders)
        self.assertEqual(source.read_bytes(), self.raw())
        self.assertIn("Verified 2 packages", summary.read_text())
        self.assertEqual(json.loads((self.temp / "dependency-review.json").read_bytes())["maintained"], 2)


if __name__ == "__main__":
    unittest.main()
