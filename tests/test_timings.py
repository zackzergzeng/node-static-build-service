"""Offline checks for the Actions summary, including the 61-minute queue delay."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github/scripts/workflow-timings.py"
PLAN = {"name": "Plan pinned versions", "started_at": "2026-12-15T05:24:38Z"}


def summary(*jobs, created="2026-12-15T04:23:38Z"):
    pages = [{"jobs": [PLAN]}, {"jobs": jobs}]
    return subprocess.check_output([sys.executable, "-B", SCRIPT, created],
                                   input=json.dumps(pages), text=True)


def timed(name, end="2026-12-15T06:01:10Z", conclusion="success"):
    return dict(name=name, started_at="2026-12-15T06:00:00Z",
                completed_at=end, conclusion=conclusion)


class Timings(unittest.TestCase):
    def test_queue_build_and_publish(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/build-node.yml").read_text())
        names = [s["name"] for s in workflow["jobs"]["compile"]["steps"]]
        build = dict(name="Compile v26.13.1 (arm64)", created_at="2026-12-15T07:59:58+02:00",
                     started_at="2026-12-15T06:00:00Z", steps=[timed(n) for n in names])
        publish = dict(name="Release v26.13.1 (arm64) / publish",
                       steps=[timed("Publish missing assets")])
        result = summary(build, publish)
        self.assertIn("61m 00s", result)
        self.assertIn("v26.13.1 (arm64) | 0m 02s | 1m 10s | 1m 10s | 1m 10s | —", result)
        self.assertIn("v26.13.1 (arm64) | — | — | — | — | 1m 10s", result)

    def test_reruns_missing_data_and_skips(self):
        job = dict(name="Compile v24.1.2 (x64)", steps=[
            timed("Compile the pinned source version", conclusion="failure"),
            timed("Smoke test the extracted release archive", None),
            timed("Upload package artifact", conclusion="skipped")])
        result = summary(job, dict(name="Compile v22.1.1 (arm64)", conclusion="skipped"),
                         dict(name="Compile <img> (arm64)"), created="")
        self.assertNotIn("Initial queue", result)
        self.assertNotIn("arm64", result)
        self.assertIn("v24.1.2 (x64) | — | 1m 10s | — | — | —", result)
        self.assertNotIn("Target", summary())
        self.assertNotIn("-", summary(created="2026-12-16T00:00:00Z"))


if __name__ == "__main__":
    unittest.main()
