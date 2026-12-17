"""Record and verify the contents of a standard Node distribution."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

from node_deps import inventory, read_json, require, runtime_versions, verify
from node_metadata import sha256
import node_platform


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def build_info(node, arch, source_hash, binary_hash, skip_gpg, flags):
    revision = os.getenv("BUILDER_REVISION")
    if revision:
        require(re.fullmatch("[0-9a-f]{40}", revision), "invalid builder revision")
    platform = read_json(node_platform.IMAGE_RECORD)
    return {
        "node": node, "platform": "linux", "arch": arch,
        "package_version": os.getenv("NODE_PACKAGE_VERSION") or node,
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "builder_revision": revision,
        "source": {"name": f"node-{node}.tar.gz", "sha256": source_hash,
                   "gpg_verified": skip_gpg == "0"},
        "binary_sha256": binary_hash,
        "base_image": platform["base_image"], "alpine": platform["alpine"],
        "static_packages": platform["packages"],
        "packages": sorted(output("apk", "--no-network", "info", "-v").splitlines()),
        "toolchain": {cmd: output(cmd, "--version").splitlines()[0]
                      for cmd in ("gcc", "g++", "ld", "make", "python3")},
        # The staging path can contain local directory or account names.
        "configure": ["--prefix=<staging>" if arg.startswith("--prefix=") else arg for arg in flags],
    }


def installed_packages(root):
    """Walk installed packages, excluding package.json files used as module markers."""
    modules = root / "lib/node_modules"
    for path in sorted(modules.rglob("package.json")):
        folder = path.parent
        if folder.parent.name != "node_modules" and not (
            folder.parent.name.startswith("@") and folder.parent.parent.name == "node_modules"
        ):
            continue
        pkg = read_json(path)
        require(pkg.get("name") and pkg.get("version"), f"incomplete package metadata in {path}")
        yield {"name": pkg["name"], "version": pkg["version"],
               "path": folder.relative_to(root).as_posix()}


def spdx(info, deps):
    """SPDX 2.3 package-level inventory. Source-only inputs are labeled separately."""
    packages, links = [], []
    node = info["node"]
    version = info.get("package_version", node)
    name = f"node-{version}-linux-{info['arch']}"
    identity = hashlib.sha256(json.dumps([info, deps], sort_keys=True).encode()).hexdigest()

    def package(key, title, version, *, location="NOASSERTION", comment=None, npm=False):
        identifier = "SPDXRef-" + key
        entry = {
            "SPDXID": identifier, "name": title, "versionInfo": version,
            "downloadLocation": location, "filesAnalyzed": False,
            "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION",
            "copyrightText": "NOASSERTION",
        }
        if comment:
            entry["comment"] = comment
        if npm:
            purl = f"pkg:npm/{quote(title)}@{quote(version, safe='')}"
            entry["externalRefs"] = [{"referenceCategory": "PACKAGE-MANAGER",
                                      "referenceType": "purl", "referenceLocator": purl}]
        packages.append(entry)
        return identifier

    def link(a, relation, b):
        links.append({"spdxElementId": a, "relationshipType": relation, "relatedSpdxElement": b})

    product = package("distribution", name, version[1:])
    link("SPDXRef-DOCUMENT", "DESCRIBES", product)
    source = package("source", "node", node[1:],
                     location=f"https://nodejs.org/dist/{node}/node-{node}.tar.gz")
    packages[-1]["checksums"] = [{"algorithm": "SHA256", "checksumValue": info["source"]["sha256"]}]
    link(product, "GENERATED_FROM", source)
    for key, library in (("musl", "musl"), ("libgcc", "libgcc"), ("libstdcxx", "libstdc++")):
        ref = package("apk-" + key, library, info["static_packages"][library],
                      comment=f"Static runtime from Alpine {info['alpine']}. See platform.json and licenses/.")
        packages[-1]["licenseDeclared"] = "MIT" if key == "musl" else "GPL-3.0-or-later WITH GCC-exception-3.1"
        link(product, "STATIC_LINK", ref)
    for dep, version in sorted(deps["resolved"].items()):
        if dep in ("npm", "corepack"):
            continue  # Count these once, from the installed tree below.
        key = "dep-" + dep.replace("_", "-")
        if dep in deps["source_only"]:
            ref = package(key, dep, version, comment="Present in Node sources. Runtime inclusion unconfirmed.")
            link(source, "CONTAINS", ref)
        else:
            ref = package(key, dep, version, comment="Checked against process.versions.")
            link(product, "DEPENDS_ON", ref)
    for i, pkg in enumerate(deps["installed"]):
        ref = package(f"npm-{i}", pkg["name"], pkg["version"], comment=pkg["path"], npm=True)
        reviewed = node_platform.NPM_NOTICES.get((pkg["name"], pkg["version"]))
        if reviewed and pkg["path"].startswith("lib/node_modules/npm/node_modules/"):
            packages[-1]["licenseDeclared"] = reviewed
        link(product, "CONTAINS", ref)
    return {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT",
        "name": name, "documentNamespace": f"https://spdx.org/spdxdocs/{name}-{identity}",
        "creationInfo": {"created": info["created"], "creators": ["Tool: node-static-build-service"]},
        "packages": packages, "relationships": links,
    }


def records(root, node, resolved):
    plan = {"dependencies": {}, "without_npm": False, "without_corepack": False}
    record = {"node": node, "configuration": plan, "overrides": {}, "resolved": resolved}
    result = verify(record, plan, node, runtime_versions(root))
    return {key: result[key] for key in ("node", "resolved", "runtime", "source_only")} | {
        "installed": list(installed_packages(root)),
    }


def create(root, node, arch, source, archive, skip_gpg, *flags):
    deps = records(root, node, inventory(Path(source)))
    info = build_info(node, arch, sha256(Path(archive)), sha256(root / "bin/node"), skip_gpg, flags)
    for name, data in (("dependencies", deps), ("build-info", info), ("sbom.spdx", spdx(info, deps))):
        (root / f"{name}.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def check(root, node, arch):
    for name in ("dependencies.json", "build-info.json", "sbom.spdx.json"):
        path = root / name
        require(path.is_file() and not path.is_symlink(), f"missing or invalid {name}")
    info = read_json(root / "build-info.json")
    require(info["node"] == node and info["arch"] == arch and info["platform"] == "linux",
            "incorrect build target")
    require(info.get("package_version", node) == (os.getenv("NODE_PACKAGE_VERSION") or node),
            "incorrect package revision")
    require(info["source"]["name"] == f"node-{node}.tar.gz" and info["source"]["gpg_verified"] is True
            and re.fullmatch("[a-f0-9]{64}", info["source"]["sha256"]), "unverified source archive")
    require(info["binary_sha256"] == sha256(root / "bin/node"), "incorrect node binary digest")
    require("--fully-static" in info["configure"] and info["base_image"] and info["alpine"]
            and info["toolchain"] and info["packages"], "incomplete build environment")
    platform = node_platform.platform_record(info["base_image"].removeprefix("alpine:"),
                                             info["static_packages"]["musl"], info["alpine"], info["packages"])
    require(platform["base_image"] == info["base_image"] and platform["packages"] == info["static_packages"],
            "inconsistent static runtime revisions")
    node_platform.check_runtime(root, platform)
    require(not (root / "DEPENDENCIES.json").exists() and not (root / ".build-options").exists(),
            "custom builds are local only")
    deps = read_json(root / "dependencies.json")
    require({"openssl", "uv", "v8", "npm"} <= deps["resolved"].keys(), "incomplete dependency list")
    require(records(root, node, deps["resolved"]) == deps, "runtime or installed dependencies changed")
    require(read_json(root / "sbom.spdx.json") == spdx(info, deps), "inconsistent SPDX inventory")
    print(f"Verified {node} linux-{arch} inventory and SPDX 2.3 SBOM")


if __name__ == "__main__":
    try:
        action, dest, *arguments = sys.argv[1:]
        {"create": create, "check": check}[action](Path(dest), *arguments)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Inventory error: {error}")
