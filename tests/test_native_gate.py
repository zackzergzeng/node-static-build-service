"""Run the actual workflow path filter and status check in an isolated Git repository."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
JOBS = yaml.safe_load((ROOT / ".github/workflows/build-node.yml").read_text())["jobs"]
SCOPE = next(step for step in JOBS["plan"]["steps"] if step.get("id") == "scope")["run"]
GATE = JOBS["native"]["steps"][0]["run"]
BOTH = [{"arch": arch, "version": "v24.0.1-r2"} for arch in ("x64", "arm64")]


class GateTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.work / "outputs"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.work), "GITHUB_OUTPUT": str(self.output)}

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.work, env=self.env, text=True).strip()

    def commit(self, path):
        (self.work / path).parent.mkdir(exist_ok=True, parents=True)
        (self.work / path).write_text("example")
        self.git("add", "--all")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    def scope(self, base):
        self.output.write_text("")
        result = subprocess.run(["bash", "-c", SCOPE], cwd=self.work, env={**self.env, "BASE": base},
                                capture_output=True)
        return result.returncode, self.output.read_text().strip()

    def test_docs_changes_skip_native_and_renames_include_the_old_path(self):
        self.git("init", "-q")
        base = self.commit("README.md")
        docs = self.commit("README.zh-CN.md")
        self.assertEqual(self.scope(base), (0, "native=false"))
        for path in ("Dockerfile", ".github/scripts/node_platform.py", ".github/scripts/licenses/musl.txt",
                     ".github/scripts/sign-node.py", ".github/workflows/build-node.yml"):
            previous = self.commit(path)
            self.assertEqual(self.scope(docs), (0, "native=true"))
            (self.work / path).unlink()
            docs = self.commit("docs/" + Path(path).name)
            self.assertEqual(self.scope(previous), (0, "native=true"))
        self.assertNotEqual(self.scope("unknown-commit")[0], 0)

    def gate(self, required="true", compile_result="success", versions=BOTH, plan="success"):
        values = dict(PLAN=plan, REQUIRED=required, VERSIONS=json.dumps(versions), COMPILE=compile_result)
        return subprocess.run(["bash", "-c", GATE], cwd=self.work, env={**self.env, **values},
                              capture_output=True).returncode

    def test_only_correct_pairs_or_explicitly_skipped_docs_pass(self):
        self.assertEqual(self.gate(), 0)
        self.assertEqual(self.gate("false", "skipped", []), 0)
        self.assertNotEqual(self.gate("", "skipped", []), 0)
        self.assertNotEqual(self.gate(plan="failure"), 0)
        for result in ("failure", "cancelled", "skipped"):
            self.assertNotEqual(self.gate(compile_result=result), 0)
        for matrix in ([], BOTH[:1], BOTH * 2, [BOTH[0]] * 2, [BOTH[0], {**BOTH[1], "version": "other"}]):
            self.assertNotEqual(self.gate(versions=matrix), 0)


if __name__ == "__main__":
    unittest.main()
