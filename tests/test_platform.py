"""Exercise reviewed platform pins, package names, cache evidence and dispatch guards."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import node_platform as platform


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.alpine, self.musl = platform.dockerfile_pins(ROOT / "Dockerfile")
        self.packages = [f"{name}-{self.musl}" for name in platform.PACKAGES]
        self.release = self.alpine.split("@")[0]
        if self.release.count(".") == 1:
            self.release += ".0"
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_exact_versions_and_multiarch_pin(self):
        for alpine, musl in [
            ("latest", self.musl), ("edge", self.musl), ("3.24", self.musl),
            ("3.24@sha256:" + "0"*63, self.musl), ("3.24@sha256:" + "0"*64 + "\n", self.musl),
            (self.alpine, "1.2.5"), (self.alpine, ""), (self.alpine, "*"), (self.alpine, "1.2.6-r1 abc"),
            (self.alpine, "../../file"), (self.alpine, "9.8.7-r0"),
        ]:
            with self.subTest(alpine=alpine, musl=musl), self.assertRaises(ValueError):
                platform.validate_pins(alpine, musl)
        for a, m in [("", ""), ("3.24@sha256:" + "a"*64, "1.2.6-r3")]:
            with redirect_stdout(io.StringIO()) as output:
                platform.main(["pins", str(ROOT / "Dockerfile"), a, m])
            self.assertEqual(output.getvalue().split(), [a or self.alpine, m or self.musl])

    def test_detect_mismatched_packages_or_base(self):
        for changes in [self.packages[:-1], self.packages * 2,
                        ["musl-1.2.5-r0", *self.packages[1:]],
                        [self.packages[0], "musl-dev-1.2.5-r0", *self.packages[2:]]]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                platform.platform_record(self.alpine, self.musl, self.release, changes)
        with self.assertRaisesRegex(ValueError, "does not match"):
            platform.platform_record(self.alpine, self.musl, "3.1.1", self.packages)

    def test_builder_refresh_checks_the_branch_floor_with_apk(self):
        order = self.enterContext(patch.object(platform.subprocess, "check_output"))
        platform.check_busybox("3.22.3", [])
        order.assert_not_called()
        for version, result in (("1.38.0-r13", "="), ("1.38.0-r14", ">")):
            order.return_value = result + "\n"
            with redirect_stdout(io.StringIO()):
                platform.check_busybox("3.25.0", [n + "-" + version for n in platform.BUSYBOX_PACKAGES])
            order.assert_called_with(["apk", "--no-network", "version", "-t", version, "1.38.0-r13"], text=True)
        old = [n + "-1.38.0-r9" for n in platform.BUSYBOX_PACKAGES]
        for result in ("<", "?", ""):
            order.return_value = result
            with self.assertRaisesRegex(ValueError, "minimum"):
                platform.check_busybox("3.25.1", old)
        for invalid in (old[:-1], old * 2, old[:-1] + ["ssl_client-1.38.0-r13"]):
            with self.assertRaises(ValueError):
                platform.check_busybox("3.25.1", invalid)
        # Re-verifying a historical archive must not enforce today's builder policy.
        platform.platform_record(self.alpine, self.musl, self.release, self.packages + old)

    def test_split_static_packages(self):
        record = platform.platform_record(self.alpine, self.musl, self.release,
                                          [*self.packages, "libgcc-static-" + self.musl])
        self.assertEqual(record["packages"]["libgcc-static"], self.musl)
        with self.assertRaisesRegex(ValueError, "mixed"):
            platform.platform_record(self.alpine, self.musl, self.release,
                                     [*self.packages, "libgcc-static-1.0.0-r99"])

    def test_record_and_notice_integrity(self):
        record = platform.platform_record(self.alpine, self.musl, self.release, self.packages)
        image = self.work / "image.json"
        image.write_text(json.dumps(record))
        self.enterContext(patch.object(platform, "IMAGE_RECORD", image))
        platform.write_runtime(self.work)
        platform.main(["verify", str(self.work), self.alpine, self.musl])
        platform.main(["check", str(self.work)])
        with self.assertRaisesRegex(ValueError, "differs"):
            platform.main(["verify", str(self.work), self.alpine, "1.2.5-r999"])
        bad = self.work / "licenses/GCC-COPYING.RUNTIME.txt"
        bad.write_text("stale")
        with self.assertRaisesRegex(ValueError, "notice"):
            platform.main(["check", str(self.work)])
        bad.unlink()
        bad.symlink_to(platform.LICENSES / bad.name)
        with self.assertRaisesRegex(ValueError, "notice"):
            platform.main(["check", str(self.work)])

    def test_npm_notices_follow_exact_installed_versions_and_declarations(self):
        record = platform.platform_record(self.alpine, self.musl, self.release, self.packages)
        image = self.work / "image.json"
        image.write_text(json.dumps(record))
        self.enterContext(patch.object(platform, "IMAGE_RECORD", image))
        self.assertFalse(platform.npm_notices(self.work))
        modules = self.work / "lib/node_modules/npm/node_modules"
        for (name, version), license_id in platform.NPM_NOTICES.items():
            folder = modules / name
            folder.mkdir(parents=True)
            (folder / "package.json").write_text(json.dumps({"name": name, "version": version, "license": license_id}))
        platform.write_runtime(self.work)
        platform.check_runtime(self.work, record)
        files = list((self.work / "licenses").glob("npm-*.txt"))
        self.assertEqual(len(files), 5)
        cc = self.work / "licenses/npm-spdx-exceptions-2.5.0.txt"
        self.assertIn("2010-2015 Linux Foundation", cc.read_text())
        self.assertIn("creativecommons.org/licenses/by/3.0/", cc.read_text())
        pkg = modules / "spdx-exceptions/package.json"
        changed = json.loads(pkg.read_bytes())
        pkg.write_text(json.dumps({**changed, "license": "MIT"}))
        with self.assertRaisesRegex(ValueError, "license changed"):
            platform.check_runtime(self.work, record)
        pkg.write_text(json.dumps({**changed, "version": "2.6.0"}))
        warning = io.StringIO()
        with redirect_stderr(warning), self.assertRaisesRegex(ValueError, "unexpected npm notice"):
            platform.check_runtime(self.work, record)
        self.assertIn("Review the license", warning.getvalue())
        pkg.write_text(json.dumps(changed))
        cc.unlink()
        with self.assertRaisesRegex((OSError, ValueError), "spdx-exceptions"):
            platform.check_runtime(self.work, record)

    def test_override_without_node_version_cannot_plan_a_release(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/build-node.yml").read_text())["jobs"]
        decide = next(s for s in jobs["plan"]["steps"] if s.get("id") == "decide")
        for variable, arg in [("TEST_ALPINE", "alpine_version"), ("TEST_MUSL", "musl_version")]:
            result = subprocess.run(["bash", "-ec", decide["run"]], cwd=self.work,
                                    env={"REPO_PRIVATE": "false", "NODE_VERSION": "", variable: "test"},
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Overrides cannot be published", result.stderr)
            self.assertIn("!inputs." + arg, jobs["release"]["if"])
            self.assertIn("inputs." + arg, decide["env"][variable])


if __name__ == "__main__":
    unittest.main()
