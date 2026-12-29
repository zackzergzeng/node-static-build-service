"""The reporting path consumes data from verified archives, never executable code."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import component_inventory as inventory
from node_platform import PACKAGES
from node_policy import Policy, retirement_targets


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tag = "node-v26.15.1"
        self.npm = "lib/node_modules/npm"
        child = self.npm + "/node_modules/@team/demo"
        installed = [{"path": child, "name": "@team/demo", "version": "1.2.3"},
                     {"path": self.npm, "name": "npm", "version": "11.0.0"}]
        resolved = {"openssl": "3.5.0", "v8": "14.0.0", "uv": "1.50.0", "npm": "11.0.0"}
        deps = {"node": "v26.15.1", "resolved": dict(resolved, nghttp3="1.19.0"),
                "runtime": dict(resolved, node="26.15.1", nghttp3="", npx="11.0.0"),
                "installed": installed, "source_only": ["nghttp3"]}
        static = dict.fromkeys(PACKAGES, "1.2.6-r7")
        platform = {"base_image": "alpine:3.25", "alpine": "3.25.1", "packages": static}
        info = {"node": deps["node"], "arch": "x64", "platform": "linux", "package_version": deps["node"],
                "builder_revision": inventory.RELEASES[self.tag]["commit"], "static_packages": static,
                "base_image": platform["base_image"], "alpine": platform["alpine"],
                "packages": [f"{k}-{v}" for k, v in static.items()], "toolchain": {"gcc": "gcc"},
                "binary_sha256": sha256(b"dummy node").hexdigest(), "source": {"gpg_verified": True, "sha256": "a"*64},
                "configure": ["--fully-static"], "created": "2026-12-19T00:00:00Z"}
        self.docs = {"build-info.json": info, "platform.json": platform, "dependencies.json": deps,
                     "sbom.spdx.json": inventory.spdx(info, deps)}
        self.files = {"bin/node": b"dummy node", self.npm + "/lib/package.json": {"type": "module"}}
        for row in installed:
            self.files[row["path"] + "/package.json"] = {"name": row["name"], "version": row["version"]}

    def collect(self, tag=None, *, legacy=False, extra=None):
        tag = tag or self.tag
        root = tag + "-linux-x64"
        archive = self.directory / (root + ".tar.xz")
        release = {"tag_name": tag, "id": inventory.RELEASES.get(tag, {"id": 501})["id"]}
        entries = list(self.files.items()) + ([] if legacy else list(self.docs.items())) + (extra or [])
        with tarfile.open(archive, "w:xz", preset=0) as tar:
            for name, value in entries:
                member = tarfile.TarInfo(root + "/" + name)
                if value is None:
                    member.type, member.linkname = tarfile.SYMTYPE, "bin/node"
                    tar.addfile(member)
                else:
                    data = value if isinstance(value, bytes) else json.dumps(value).encode()
                    member.size = len(data)
                    tar.addfile(member, BytesIO(data))
        with patch("subprocess.check_output", side_effect=AssertionError("executed code")):
            return inventory.collect(inventory.REPOSITORY, release, "x64", archive,
                                     sha256(archive.read_bytes()).hexdigest())

    def test_modern_static_source_only_and_installed_evidence(self):
        row = self.collect()
        self.assertEqual((row["status"], row["source"], row["revision"]), ("active", "v26.15.1", 1))
        self.assertEqual([r["name"] for r in row["installed"]], ["@team/demo", "npm"])
        self.assertEqual(row["source_only"], ["nghttp3"])
        self.assertEqual(row["static"]["musl"], "1.2.6-r7")

    def test_legacy_and_retirement_use_only_known_facts(self):
        row = self.collect("node-v24.24.0", legacy=True)
        self.assertEqual(row["static"], {"musl": "1.2.5-r13"})
        self.assertEqual(row["evidence"], "legacy")
        self.assertIsNone(row["runtime"])
        self.assertIsNone(row["builder"])
        retired = self.collect("node-v26.15.0", legacy=True)
        self.assertEqual((retired["status"], retired["replacement"]), ("retired", "v26.15.1"))
        # Legacy compatibility never masks an incomplete set or a missing modern inventory.
        with self.assertRaisesRegex(ValueError, "incomplete component"):
            self.collect("node-v22.24.0", legacy=True, extra=[("dependencies.json", {})])
        with self.assertRaisesRegex(ValueError, "incomplete component"):
            self.collect(legacy=True)

    def test_verify_only_archives_preserve_evidence_and_exact_retirement_targets(self):
        with patch.dict(inventory.RELEASES, {"node-v26.15.1-r2": {"id": 501}}):
            replacements = retirement_targets({"v26.15.0": "v26.15.1"}, inventory.RELEASES)
            rules = Policy({"tracked_majors": [24], "verify_only_majors": [22, 26],
                            "regression_version": "v24.24.0", "rebuilds": {"v26.15.1": 2}},
                           retirements=replacements)
            with patch.object(inventory, "policy", return_value=rules):
                retired = self.collect("node-v26.15.0", legacy=True)
                self.assertEqual((retired["status"], retired["replacement"]), ("retired", "v26.15.1-r2"))
                old = self.collect("node-v22.24.0", legacy=True)
                self.assertEqual((old["status"], old["replacement"]), ("verify-only", None))
                self.assertEqual(old["static"], {"musl": "1.2.5-r13"})
                self.assertEqual(self.collect()["status"], "verify-only")
                self.assertEqual(self.collect("node-v24.24.0", legacy=True)["status"], "active")

    def test_pending_and_superseded_do_not_replace_the_current_revision(self):
        second = self.tag + "-r2"
        self.docs["build-info.json"]["package_version"] = "v26.15.1-r2"
        self.docs["sbom.spdx.json"] = inventory.spdx(self.docs["build-info.json"], self.docs["dependencies.json"])
        pending = self.collect(second)
        self.assertEqual((pending["revision"], pending["status"]), (2, "unregistered"))
        self.docs["build-info.json"]["package_version"] = "v26.15.1"
        self.docs["sbom.spdx.json"] = inventory.spdx(self.docs["build-info.json"], self.docs["dependencies.json"])
        with patch.dict(inventory.RELEASES, {second: {"id": 501}}):
            old = self.collect()
            self.assertEqual((old["status"], old["replacement"]), ("superseded", "v26.15.1-r2"))

    def test_no_ambiguous_paths_links_or_large_metadata(self):
        for path, value in [("bin/../other", b"data"), ("bin/node", b"another"),
                            ("lib/node_modules/fake/package.json", None),
                            ("lib/node_modules/p/package.json", b'{"name":"one","name":"two","version":"3"}'),
                            ("lib/node_modules/p/package.json", b"x" * (4 * 1024 ** 2 + 1))]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.collect(extra=[(path, value)])

    def test_binary_packages_platform_commit_and_sbom_are_cross_checked(self):
        for obj, key, replacement in [(self.files, "bin/node", b"changed"),
                                      (self.files, self.npm + "/package.json", {"name": "npm", "version": "1"}),
                                      (self.docs["platform.json"], "alpine", "3.25.2"),
                                      (self.docs["build-info.json"], "builder_revision", "1"*40),
                                      (self.docs["dependencies.json"], "source_only", []),
                                      (self.docs["sbom.spdx.json"], "name", "other")]:
            with self.subTest(key=key), patch.dict(obj, {key: replacement}), self.assertRaises(ValueError):
                self.collect()

    def test_write_requires_both_architectures_and_fresh_destination(self):
        path = self.directory / "components.json"
        row = self.collect()
        pair = [row, dict(row, arch="arm64")]
        for items in [[], [row], [row, row], pair + [row]]:
            with self.assertRaises(ValueError):
                inventory.write_inventory(path, inventory.REPOSITORY, items)
        inventory.write_inventory(path, inventory.REPOSITORY, pair)
        self.assertEqual(len(json.loads(path.read_bytes())["packages"]), 2)
        with self.assertRaises(FileExistsError):
            inventory.write_inventory(path, inventory.REPOSITORY, pair)


if __name__ == "__main__":
    unittest.main()
