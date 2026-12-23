"""Exercise real hosted entry points with a future policy and no network."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".github/scripts"
sys.path.insert(0, str(SCRIPTS))
from node_policy import Policy, policy, retirement_targets
from node_release_inventory import BEFORE_LOCK, RELEASES

FUTURE = {"tracked_majors": [24, 26, 28], "verify_only_majors": [22],
          "regression_version": "v28.0.1"}


class PolicyTests(unittest.TestCase):
    def test_checked_in_policy(self):
        rules = policy()
        self.assertTrue(rules.allows(rules.regression))
        self.assertEqual(rules.majors("all"), rules.tracked)
        for name in runpy.run_path(str(SCRIPTS / "sign-node.py"))["LEGACY_X64"]:
            self.assertTrue(rules.allows(name.split("-")[1], verify=True), name)
        self.assertIn("/.github/scripts/ @zackzergzeng", (ROOT / ".github/CODEOWNERS").read_text())

    def test_invalid_policies(self):
        for data in [None, [], {}, {**FUTURE, "extra": 1},
                     {**FUTURE, "verify_only_majors": [24]},
                     {**FUTURE, "verify_only_majors": [22, 22]},
                     *({**FUTURE, "tracked_majors": x} for x in
                       ([], "28", [28, 28], [True, 28], [0, 28], [28.0], ["28"], [None])),
                     *({**FUTURE, "regression_version": x} for x in
                       ("v22.1.1", "v28.1", "v28.1.1-rc.1", "v28.00.1", "v28.0.1\n", None))]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                Policy(data)

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scripts = self.work / ".github/scripts"
        shutil.copytree(SCRIPTS, self.scripts)
        self.config = self.scripts / "release-policy.json"
        self.config.write_text(json.dumps(FUTURE))
        self.retirements = self.scripts / "release-retirements.json"
        self.retirements.write_text("{}")
        self.inventory = self.scripts / "release-inventory.json"
        self.originals = {tag: item for tag, item in RELEASES.items() if item["id"] in BEFORE_LOCK}
        self.inventory.write_text(json.dumps(self.originals))
        (self.work / "index").write_text(json.dumps([
            {"version": f"v{major}.0.1", "files": ["src"]} for major in [22, 24, 26, 28]]))
        self.env = dict(PATH=os.environ["PATH"], REPO_PRIVATE="false", RUNNER_TEMP=str(self.work),
                        GITHUB_OUTPUT="outputs", DEFAULT_BRANCH="main", GITHUB_REPOSITORY="example/repo",
                        GITHUB_REF="refs/heads/test", MAJOR_INPUT="all", NODE_VERSION="",
                        RELEASE_FIXTURE_DIR=str(self.work), NODE_DEPS_FILE="/ignored.json")
        self.cli = ["bash", self.scripts / "node-release.sh"]
        self.plan = self.cli + ["plan", "--repo", "example/repo", "--index", "index", "--build-only", "--arch", "all"]
        self.publish = self.cli + ["publish", "--repo", "example/repo", "--assets-dir", ".", "--version"]

    def call(self, args, *, error=None, **env):
        result = subprocess.run(args, cwd=self.work, env={**self.env, **env}, text=True, capture_output=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_add_and_retire(self):
        expected = "".join(f"v{m}.0.1 {a}\n" for m in (24, 26, 28) for a in ("x64", "arm64"))
        self.assertEqual(self.call(self.plan), expected)
        self.assertEqual(self.call(self.plan + ["--majors", "28,28"]), "v28.0.1 x64\nv28.0.1 arm64\n")
        self.call(self.plan + ["--majors", "22"], error="unsupported major")
        self.call(self.publish + ["v22.0.1"], error="tracked major")
        self.assertTrue(Policy(FUTURE).allows("v22.0.1", verify=True))
        self.assertFalse(Policy(FUTURE).allows("v22.0.1"))

    def test_only_recorded_forward_moves_within_a_line_can_retire_a_source(self):
        records = {f"node-v26.{n}.0": {} for n in (8, 9, 10)}
        records.update({"node-v26.10.0-r10": {}, "node-v26.10.0-r2": {}, "node-v28.0.0": {}})
        mapping = {"v26.8.0": "v26.9.0", "v26.9.0": "v26.10.0"}
        self.assertEqual(retirement_targets(mapping, records), dict.fromkeys(mapping, "v26.10.0-r10"))
        self.assertEqual(retirement_targets({}, records), {})
        for bad in (None, [], {"v26.7.0": "v26.9.0"}, {"v26.9.0": "v26.8.0"},
                    *({"v26.8.0": t} for t in (None, [], "v26.8.0", "v26.9.0-r2", "v26.08.0",
                                                "v26.11.1", "v28.0.0", "v26.9.0\n", "0.2.0"))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                retirement_targets(bad, records)

    def test_retired_sources_remain_verifiable_but_cannot_be_rebuilt_or_published(self):
        node, target = "v26.15.0", "v26.15.1"
        self.retirements.write_text(json.dumps({node: target}))
        self.config.write_text(json.dumps({**FUTURE, "rebuilds": {node: 2}}))
        rules = Policy(json.loads(self.config.read_bytes()), retirements={node: target})
        for package in (node, node + "-r2"):
            self.assertTrue(rules.allows_release(package, verify=True))
            self.assertFalse(rules.allows_release(package))
            self.call(self.publish + [package], error="approved package")
        with self.assertRaisesRegex(ValueError, "increment"):
            rules.check_transition(Policy(FUTURE))
        self.assertTrue(rules.allows_release(target))
        self.assertFalse(rules.allows_release(node + "-r3", verify=True))
        with self.assertRaisesRegex(ValueError, "regression_version"):
            Policy({**FUTURE, "regression_version": node}, retirements={node: target})
        # An upstream index rollback must never turn retirement into a fresh build.
        (self.work / "index").write_text(json.dumps([{"version": node, "files": ["src"]}]))
        self.call(self.plan + ["--majors", "26"], error="tracked major")

    def test_retirement_requires_both_sources_in_the_base_inventory(self):
        self.retirements.write_text('{"v26.15.0":"v26.15.1"}')
        previous = self.work / "previous.json"
        previous.write_text(self.inventory.read_text())
        cmd = [sys.executable, self.scripts / "node_policy.py", "transition", self.config, previous]
        self.call(cmd)
        self.retirements.write_text('{"v26.15.0":"v26.99.0"}')
        self.inventory.write_text(json.dumps(self.originals | {
            "node-v26.99.0": dict(self.originals["node-v26.15.1"], id=99)}))
        self.call(cmd, error="previously recorded")
        self.retirements.write_text('{"v26.15.0":"v26.15.1","v26.15.0":"v26.99.0"}')
        self.call(cmd, error="duplicate key")
        self.retirements.write_text("{}")
        self.config.write_text(json.dumps({**FUTURE, "verify_only_majors": []}))
        self.call(cmd, error="must remain verifiable")

    def test_revisions_apply_to_one_upstream_and_both_architectures(self):
        node = "v24.0.1"
        pins = {**FUTURE, "rebuilds": {node: 2}}
        rules = Policy(pins)
        rules.check_transition(Policy(FUTURE))
        rules.check_transition(rules)
        self.config.write_text(json.dumps(pins))
        self.assertEqual(self.call(self.plan + ["--majors", "24,28"]),
                         "v24.0.1-r2 x64\nv24.0.1-r2 arm64\nv28.0.1 x64\nv28.0.1 arm64\n")
        source = [sys.executable, self.scripts / "node_policy.py", "source"]
        self.assertEqual(self.call(source + [node + "-r2"]).strip(), node)
        self.assertFalse(rules.allows_release(node))
        self.assertTrue(rules.allows_release(node, verify=True))
        self.assertTrue(rules.allows_release(node + "-r2"))
        self.assertEqual(rules.target("v24.0.2"), "v24.0.2")
        self.call(self.publish + [node], error="approved package")
        for suffix in ("-r1", "-r0", "-r02", "-r3", "-r2-r2", "-r2\n", "-rc.1", "-r"):
            with self.subTest(suffix=suffix):
                self.assertFalse(rules.allows_release(node + suffix, verify=True))
                self.call(self.publish + [node + suffix], error="approved package")
        for mapping in ({}, {node: 4}, {"v22.0.0": 2}, {node: 2, "v22.1.1": 2}):
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ValueError, "increment"):
                Policy({**FUTURE, "rebuilds": mapping}).check_transition(rules)
        next_rules = Policy({**FUTURE, "rebuilds": {node: 3}})
        next_rules.check_transition(rules)
        self.assertTrue(next_rules.allows_release(node + "-r2", verify=True))
        self.assertFalse(next_rules.allows_release(node + "-r2"))
        for mapping in ([], None, {"v20.0.0": 2}, {"v24.0.1-rc.1": 2},
                        *({node: v} for v in (1, 0, "2", 2.0, True, 10000))):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                Policy({**FUTURE, "rebuilds": mapping})

    def test_invalid_files_stop_planning_and_publication(self):
        self.config.unlink()
        for content in (None, "{", "{}", '{"a":1,"a":2}', '{"tracked_majors": [28]}'):
            if content is not None:
                self.config.write_text(content)
            for args in (self.plan, self.publish + ["v28.0.1"]):
                with self.subTest(content=content, args=args):
                    self.call(args, error="Invalid hosted release policy")

    def test_real_workflow_uses_policy_for_pr_and_manual_input(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/build-node.yml").read_text())
        steps = workflow["jobs"]["plan"]["steps"]
        decide = ["bash", "-ec", next(s["run"] for s in steps if s.get("id") == "decide")]
        self.call(decide, GITHUB_EVENT_NAME="pull_request", NODE_VERSION="v22.1.0")
        outputs = dict(line.split("=", 1) for line in (self.work / "outputs").read_text().splitlines())
        self.assertEqual(json.loads(outputs["versions"]), [
            {"version": FUTURE["regression_version"], "arch": a} for a in ("x64", "arm64")])
        self.call(decide, NODE_VERSION="v28.2.3", MAJOR_INPUT="28")
        self.call(decide, NODE_VERSION="v28.2.3", MAJOR_INPUT="24", error="tracked major")
        self.call(decide, NODE_VERSION="v22.2.3", error="tracked major")
        self.call(decide, NODE_VERSION="v28.2.3", MAJOR_INPUT="24,28", error="one tracked major")


if __name__ == "__main__":
    unittest.main()
