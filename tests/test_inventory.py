"""Check the records inside a standard package independently of the compiler."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
import node_inventory as package
import node_platform


class InventoryTests(unittest.TestCase):
    def setUp(self):
        root = self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "bin").mkdir()
        (root / "bin/node").write_bytes(b"binary")
        self.npm = root / "lib/node_modules/npm"
        self.module = self.npm / "node_modules/@team/tool"
        for folder, name in ((self.npm, "npm"), (self.module, "@team/tool")):
            folder.mkdir(parents=True)
            (folder / "package.json").write_text(json.dumps({"name": name, "version": "1.0.0"}))
        (self.module / "lib").mkdir()
        (self.module / "lib/package.json").write_text('{"type":"module"}')
        self.resolved = {"openssl": "3.5.0", "v8": "13.0.0", "uv": "1.50.0", "npm": "1.0.0",
                         "acorn-walk": "8.3.4"}
        self.runtime = {**self.resolved, "npx": "1.0.0", "node": "24.0.0"}
        del self.runtime["acorn-walk"]
        self.enterContext(patch.object(package, "inventory", return_value=self.resolved))
        self.enterContext(patch.object(package, "runtime_versions", return_value=self.runtime))
        packages = [f"{name}-1.2.5-r13" for name in node_platform.PACKAGES]
        platform = node_platform.platform_record("3.22", "1.2.5-r13", "3.22.8", packages)
        image = root / "image.json"
        image.write_text(json.dumps(platform))
        self.enterContext(patch.object(node_platform, "IMAGE_RECORD", image))
        node_platform.write_runtime(root)
        self.enterContext(patch.object(package, "output", return_value="\n".join(packages)))
        self.args = root, "v24.0.0", "x64"
        source = root / "source.tar.gz"
        source.write_bytes(b"source")
        package.create(*self.args, root, source, "0", "--fully-static", "--prefix=/private/path")

    def test_package_revision_preserves_upstream_and_distinguishes_spdx(self):
        info = package.read_json(self.root / "build-info.json")
        info["package_version"] = "v24.0.0-r2"
        deps = package.read_json(self.root / "dependencies.json")
        sbom = package.spdx(info, deps)
        product, source = sbom["packages"][:2]
        self.assertEqual(product["name"], "node-v24.0.0-r2-linux-x64")
        self.assertEqual(product["versionInfo"], "24.0.0-r2")
        self.assertEqual(source["versionInfo"], "24.0.0")
        self.assertTrue(source["downloadLocation"].endswith("/v24.0.0/node-v24.0.0.tar.gz"))
        (self.root / "build-info.json").write_text(json.dumps(info))
        (self.root / "sbom.spdx.json").write_text(json.dumps(sbom))
        with self.assertRaisesRegex(ValueError, "incorrect package revision"):
            package.check(*self.args)
        with patch.dict(package.os.environ, NODE_PACKAGE_VERSION="v24.0.0-r2"):
            package.check(*self.args)

    def test_records_include_only_installed_packages_and_separate_source_inputs(self):
        package.check(*self.args)
        info = package.read_json(self.root / "build-info.json")
        self.assertEqual(info["configure"], ["--fully-static", "--prefix=<staging>"])
        deps = package.read_json(self.root / "dependencies.json")
        self.assertEqual(deps["source_only"], ["acorn-walk"])
        self.assertEqual([p["name"] for p in deps["installed"]], ["@team/tool", "npm"])
        sbom = package.read_json(self.root / "sbom.spdx.json")
        self.assertEqual(info["static_packages"]["musl"], "1.2.5-r13")
        self.assertEqual(sum(r["relationshipType"] == "STATIC_LINK" for r in sbom["relationships"]), 3)
        self.assertTrue(any(p["name"] == "musl" and p["licenseDeclared"] == "MIT" for p in sbom["packages"]))
        ids = {p["SPDXID"] for p in sbom["packages"]}
        self.assertEqual(len(ids), len(sbom["packages"]))
        self.assertIn({"spdxElementId": "SPDXRef-source", "relationshipType": "CONTAINS",
                       "relatedSpdxElement": "SPDXRef-dep-acorn-walk"}, sbom["relationships"])
        scoped = next(p for p in sbom["packages"] if p["name"] == "@team/tool")
        self.assertEqual(scoped["externalRefs"][0]["referenceLocator"], "pkg:npm/%40team/tool@1.0.0")

    def test_reject_changed_environment_inputs_binary_and_installed_tree(self):
        with self.assertRaisesRegex(ValueError, "incorrect build target"):
            package.check(self.root, "v24.0.0", "arm64")
        for name, change, error in [
            ("build-info.json", lambda doc: doc["source"].update(gpg_verified=False), "unverified"),
            ("platform.json", lambda doc: doc["packages"].update(musl="1.2.5-r12"), "platform"),
            ("build-info.json", lambda doc: doc["static_packages"].update(musl="1.2.5-r12"), "installed musl"),
            ("dependencies.json", lambda doc: doc["resolved"].update(uv="1.51.0"), "runtime uv"),
            ("sbom.spdx.json", lambda doc: doc["packages"].pop(), "inconsistent SPDX"),
            ("lib/node_modules/npm/package.json", lambda doc: doc.update(version="2.0.0"), "installed"),
        ]:
            path = self.root / name
            original = path.read_text()
            doc = json.loads(original)
            change(doc)
            path.write_text(json.dumps(doc))
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, error):
                package.check(*self.args)
            path.write_text(original)
        (self.root / "bin/node").write_bytes(b"swapped")
        with self.assertRaisesRegex(ValueError, "binary digest"):
            package.check(*self.args)

    def test_supplemental_licenses_in_spdx_match_exact_versions(self):
        info = package.read_json(self.root / "build-info.json")
        deps = package.read_json(self.root / "dependencies.json")
        deps["installed"] = [
            {"name": "spdx-exceptions", "version": version,
             "path": "lib/node_modules/npm/node_modules/spdx-exceptions"}
            for version in ("2.5.0", "2.6.0")]
        declared = [p["licenseDeclared"] for p in package.spdx(info, deps)["packages"]
                    if p["name"] == "spdx-exceptions"]
        self.assertEqual(declared, ["CC-BY-3.0", "NOASSERTION"])

    def test_reject_custom_or_missing_records(self):
        marker = self.root / "DEPENDENCIES.json"
        marker.touch()
        with self.assertRaisesRegex(ValueError, "custom builds"):
            package.check(*self.args)
        marker.unlink()
        for name in ("dependencies.json", "build-info.json", "sbom.spdx.json"):
            path = self.root / name
            saved = path.rename(self.root / "elsewhere")
            path.symlink_to(saved)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "missing or invalid"):
                package.check(*self.args)
            saved.replace(path)


if __name__ == "__main__":
    unittest.main()
