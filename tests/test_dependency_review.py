"""Report integration with no network, credentials, package execution or writes to GitHub."""
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
import hashlib
from io import StringIO
import json
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import dependency_review as report
import dependency_triage as triage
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
        self.assertLess(text.index("Incomplete npm data"), text.index("<details>"))
        self.assertNotIn("Act on the confirmed", text)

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
        output = self.temp / "outputs"
        with patch.dict(report.os.environ, GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output)):
            report.main(source, self.builders)
            with self.assertRaises(FileExistsError):
                report.main(source, self.builders)
        self.assertEqual(output.read_text(), "impact=none\ncoverage=incomplete\n")
        self.assertEqual(source.read_bytes(), self.raw())
        self.assertIn("Verified 2 packages", summary.read_text())
        saved = json.loads((self.temp / "dependency-review.json").read_bytes())
        self.assertEqual(saved["maintained"], 2)
        self.assertEqual(set(saved["triage"]["categories"]), set(triage.CATEGORIES))

    def test_historical_tool_comparison_is_per_architecture_and_keeps_the_original(self):
        def row(arch, scope, installed):
            return dict(arch=arch, scope=scope, installed=installed, package="tool", origin="source",
                        mapping="exact", fixes=[{"fixed": "1-r2"}], status="review",
                        tag="builder" if scope == "builder" else "node-v26.1.0")
        tools = [row(arch, "build-tool", "1-r1") for arch in ("x64", "arm64")]
        current = [dict(row("arm64", "builder", "1-r2"), status="no-newer-fix")]
        lines = report.alpine_summary(tools + current)
        self.assertEqual(len(lines), 2)
        self.assertTrue(any("`x64`" in line and "fresh builder `unknown`" in line for line in lines))
        self.assertTrue(any("`arm64`" in line and "fresh builder `1-r2`" in line for line in lines))
        current.append(dict(current[0], arch="x64"))
        combined, = report.alpine_summary(tools + current)
        self.assertIn("`arm64/x64`", combined)
        self.assertIn("`1-r1`", combined)
        self.assertIn("fresh builder `1-r2`", combined)
        self.assertEqual([p["installed"] for p in tools], ["1-r1", "1-r1"])

    def test_actions_warning_only_contains_counts_and_leaves_health_outputs_alone(self):
        source = self.temp / "components.json"
        source.write_bytes(self.raw())
        result = self.run_review()
        finding = dict(scope="npm", package="tar", version="1", advisory="GHSA-123",
                       review=dict(decision="tracking", expires="2027-01-08", reason="A | %0A::error:: record"))
        result["triage"]["findings"] = [
            dict(finding, decision="review", invalidated="expired", review_days_left=0),
            dict(finding, decision="tracking", review_days_left=5),
            dict(finding, decision="tracking", review_days_left=8)]
        triage.categorize(result["triage"]["findings"])
        summary, output = self.temp / "summary", self.temp / "outputs"
        with patch.dict(report.os.environ, GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output)), \
                patch.object(report, "review", return_value=result), redirect_stdout(StringIO()) as log:
            report.main(source, self.builders)
        self.assertEqual(log.getvalue().splitlines(), [
            "::warning::Dependency assessments due within 7 UTC days (1) or expired (1). "
            "Recheck the evidence before renewing decisions."])
        self.assertNotIn("A | %0A", summary.read_text())
        self.assertLess(summary.read_text().index("expired today"), summary.read_text().index("5 days left"))
        self.assertEqual(output.read_text(), "impact=none\ncoverage=incomplete\n")

    def test_bundled_npm_table_keeps_nested_paths_and_architectures_separate(self):
        root = "lib/node_modules/npm/node_modules/"
        extra = [
            {"name": "tar", "version": "7.0.0", "path": root + "tar"},
            {"name": "pacote", "version": "19.0.2", "path": root + "pacote"},
            {"name": "pacote", "version": "20.0.1", "path": root + "other/node_modules/pacote"},
            {"name": "tar", "version": "1.0.0", "path": "lib/node_modules/corepack/node_modules/tar"}]
        for target in self.input["packages"]:
            target["installed"].extend(extra)
        result = self.run_review()
        rows = report.bundled_npm_summary(result)
        self.assertIn("| `node-v26.1.0` | `arm64/x64` | `11.1.0` | `7.0.0` | `19.0.2`, `20.0.1` |", rows)
        self.assertIn("### Bundled npm tree", report.summary(result))
        self.input["packages"][0]["installed"].append(
            {"name": "tar", "version": "7.0.0", "path": root + "other/node_modules/tar"})
        rows = report.bundled_npm_summary(self.run_review())
        self.assertEqual(sum("node-v26.1.0" in line for line in rows), 2)
        self.assertNotIn("arm64/x64", "\n".join(rows))
        result["sources"]["npm"]["packages"].clear()
        self.assertIn("| `node-v26.1.0` | `arm64/x64` | — | — | — |", report.bundled_npm_summary(result))

    def test_alpine_summary_groups_only_identical_advisory_ids(self):
        row = dict(tag="node-v26.15.1", scope="static", package="musl", installed="1.2.6-r7", origin="musl",
                   mapping="current-index", status="review", fixes=[{"fixed": "1.2.6-r9", "ids": ["OVE-20261229-0001"]}])
        packages = [dict(row, arch=arch) for arch in ("arm64", "x64")]
        combined, = report.alpine_summary(packages)
        self.assertIn("arm64/x64", combined)
        self.assertIn("1.2.6-r9 OVE-20261229-0001", combined)
        packages[1]["fixes"] = [{"fixed": "1.2.6-r9", "ids": ["CVE-2026-12345"]}]
        self.assertEqual(len(report.alpine_summary(packages)), 2)


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 25)
        self.targets = [target(arch) for arch in ("arm64", "x64")]
        self.advisory = {"ghsa": "GHSA-2345-6789-2345", "fixed": "3.1.2", "range": "< 3.1.2"}
        self.npm = {"name": "tar", "version": "3.1.0", "advisories": {"CVE-2026-12345": [self.advisory]},
                    "locations": [{"tag": p["tag"], "arch": p["arch"], "path": "lib/node_modules/npm/node_modules/tar"}
                                  for p in self.targets]}
        self.sources = {name: {"packages": []} for name in ("node", "alpine", "npm")}
        self.sources["npm"]["packages"].append(self.npm)
        self.data = {"packages": self.targets, "builders": [], "sources": self.sources}
        row, = triage.assess(self.data, self.today, {})["findings"]
        self.rule = {k: row[k] for k in (*triage.KEY, "evidence_sha256")}
        self.rule.update(decision="not-applicable", reason="This advisory requires Windows.",
                         reviewed="2026-12-25", expires="2027-01-08")

    def assess(self):
        return triage.assess(self.data, self.today, triage.rules([self.rule]))

    def test_repository_reviews_are_exact_and_valid(self):
        triage.rules(triage.read_json(triage.REVIEWS))
        for change in ({"expires": "2026-12-25"}, {"expires": "2027-03-26"}, {"reviewed": "20261225"},
                       {"decision": "ignore"}, {"version": "*"}, {"extra": 1}, {"reason": " "},
                       {"reason": "not\npublic"}, {"evidence_sha256": "invalid"}, {"scope": "all"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                triage.rules([dict(self.rule, **change)])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            triage.rules([self.rule, dict(self.rule, decision="confirmed")])

    def test_each_advisory_and_version_remains_separate(self):
        self.npm["locations"].reverse()
        self.npm["advisories"]["CVE-2026-12346"] = [dict(self.advisory, ghsa="GHSA-4567-4567-4567")]
        self.sources["npm"]["packages"].append(dict(self.npm, version="3.1.1"))
        for decision in triage.DECISIONS:
            self.rule["decision"] = decision
            result = self.assess()
            self.assertEqual(result["counts"], {decision: 1, "review": 3})
            categories = result["categories"]
            self.assertEqual(sum(v["total"] for v in categories.values()), 4)
            self.assertEqual(categories["upstream"]["distinct_ids"], 2)
            self.assertEqual(categories["upstream"]["total"], 4 if decision == "tracking" else 3)
            text = "\n".join(report.decision_summary(result))
            self.assertIn("Prioritize npm tar", text)
            self.assertIn("4 (3 review, 1 tracking)" if decision == "tracking" else "| 3 review |", text)
            self.assertEqual(len(self.npm["advisories"]), 2)
        self.sources["npm"]["packages"].clear()
        self.assertEqual(self.assess()["unmatched"], [self.rule])

    def test_only_active_explicit_decisions_override_the_scope(self):
        for decision, category in (("confirmed", "confirmed"), ("tracking", "upstream"),
                                   ("not-applicable", "not-applicable")):
            self.rule["decision"] = decision
            result = self.assess()
            item, = result["findings"]
            self.assertEqual(item["category"], category)
            self.assertEqual(item["evidence_sha256"], self.rule["evidence_sha256"])
            self.assertEqual(result["categories"][category],
                             {"counts": {decision: 1}, "total": 1, "distinct_ids": 1})
            text = "\n".join(report.decision_summary(result))
            self.assertEqual("Prioritize npm tar" in text, decision == "tracking")
            self.assertEqual("Confirmed Linux impact" in text, decision == "confirmed")
            self.assertEqual(self.advisory["ghsa"] in text, decision != "not-applicable")
            self.assertIn(self.rule["expires"], text)
            with patch.dict(self.advisory, fixed="3.1.3"):
                changed = self.assess()
            self.assertEqual(changed["categories"]["confirmed"]["total"], 0)
            self.assertEqual(changed["categories"]["not-applicable"]["total"], 0)
            self.assertEqual(changed["categories"]["upstream"]["counts"], {"review": 1})
            self.assertIn("review again (changed)", "\n".join(report.decision_summary(changed)))

    def test_expiry_and_changes_reopen_the_review(self):
        def invalidated(reason):
            row, = self.assess()["findings"]
            self.assertEqual((row["decision"], row["invalidated"]), ("review", reason))
            self.assertEqual(row["category"], "upstream")
        self.today = date(2027, 1, 8)
        invalidated("expired")
        self.today = date(2026, 12, 24)
        invalidated("future")
        self.today = date(2027, 1, 7)
        self.assertEqual(self.assess()["counts"], {"not-applicable": 1})
        for obj, key, value in ((self.targets[0], "archive_sha256", "b" * 64),
                                (self.npm["locations"][0], "path", "lib/node_modules/other"),
                                (self.advisory, "range", "< 3.1.3"), (self.advisory, "fixed", "3.1.3")):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                invalidated("changed")
        self.npm["locations"].pop()
        invalidated("changed")

    def test_deadline_window_and_expiry_use_the_report_utc_date(self):
        for decision in triage.DECISIONS:
            self.rule["decision"] = decision
            for days, label in ((8, "8 days left"), (7, "7 days left"), (1, "1 day left"),
                                (0, "expired today"), (-1, "1 day overdue"), (-2, "2 days overdue")):
                with self.subTest(decision=decision, days=days):
                    self.today = date(2027, 1, 8) - timedelta(days=days)
                    result = self.assess()
                    item, = result["findings"]
                    self.assertEqual(item["review_days_left"], days)
                    self.assertEqual(item["decision"], "review" if days <= 0 else decision)
                    self.assertEqual(item["evidence_sha256"], self.rule["evidence_sha256"])
                    text = "\n".join(report.decision_summary(result))
                    self.assertIn(label, text)
                    self.assertEqual("#### Review deadlines" in text, days <= 7)
                    if days <= 7:
                        self.assertEqual(text.count(self.rule["advisory"]), 1)
                        self.assertIn(f"| {decision} | 2027-01-08 |", text)
                        self.assertIn(self.rule["reason"], text)

    def test_invalid_or_missing_evidence_does_not_get_an_upcoming_deadline(self):
        self.today = date(2027, 1, 2)
        for change, reason in (({"reviewed": "2027-01-03"}, "future"), ({"evidence_sha256": "f" * 64}, "changed")):
            with patch.dict(self.rule, **change):
                result = self.assess()
            self.assertEqual(report.due_reviews(result), [])
            self.assertIn(f"review again ({reason})", "\n".join(report.decision_summary(result)))
        self.npm["locations"].clear()
        self.assertEqual(report.due_reviews(self.assess()), [])

    def test_runtime_and_builder_matches_never_share_decisions(self):
        current = self.targets[0]
        tag = current["tag"]
        self.data["builders"] = [{"arch": "arm64", "builder": {"image": "alpine:3.25"}}]
        self.sources["node"]["packages"] = [{"tag": tag, "arch": "arm64", "source": current["source"],
            "newer": True, "latest_security": "v26.1.1", "references": ["release"], "advisories": [{"id": "1"}]}]
        for scope in ("builder", "build-tool", "static"):
            self.sources["alpine"]["packages"].append({
                "tag": "builder" if scope == "builder" else tag, "arch": "arm64", "scope": scope,
                "package": "tool", "origin": "tool", "installed": "1-r1", "repository": "main",
                "alpine": "3.25", "mapping": "exact", "status": "review",
                "fixes": [{"fixed": "1-r2", "ids": ["CVE-2026-12345"]}]})
        findings = self.assess()["findings"]
        self.assertEqual(len(findings), 6)
        self.assertEqual({f["scope"] for f in findings}, set(triage.SCOPES))
        self.assertEqual(len({f["evidence_sha256"] for f in findings}), 6)
        groups = triage.assess(self.data, self.today, {})["categories"]
        self.assertEqual(groups["upstream"]["total"], 3)
        self.assertEqual(groups["platform"], {"counts": {"review": 2}, "total": 2, "distinct_ids": 1})
        self.assertEqual(groups["historical"]["total"], 1)
        historical = next(f for f in findings if f["scope"] == "build-tool")
        rule = {k: historical[k] for k in (*triage.KEY, "evidence_sha256")}
        confirmed = triage.rules([dict(self.rule, **rule, decision="confirmed")])
        result = triage.assess(self.data, self.today, confirmed)
        self.assertEqual(result["categories"]["confirmed"]["total"], 1)
        self.assertEqual(result["categories"]["historical"]["total"], 0)
        self.assertEqual(report.dependency_health.signal(dict(self.data, triage=result))["impact"], "confirmed")
        self.assertIn("**confirmed** `build-tool`", "\n".join(report.decision_summary(result)))

    def test_failed_classification_preserves_source_results(self):
        with patch.object(triage, "read_json", side_effect=ValueError("untrusted details")):
            result = triage.classify(self.data, self.today)
        self.assertIn("error", result)
        self.assertNotIn("untrusted", str(report.decision_summary(result)))
        self.assertEqual(self.sources["npm"]["packages"], [self.npm])


if __name__ == "__main__":
    unittest.main()
