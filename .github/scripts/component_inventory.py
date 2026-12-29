"""Read component evidence from an already authenticated archive, without executing it."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import PurePosixPath
import re
import tarfile

from node_deps import require, verify
from node_inventory import spdx
from node_metadata import parse_json
from node_platform import platform_record
from node_policy import policy, revision
from node_release_inventory import RELEASES, REPOSITORY, latest_packages

# These original releases predate build-info, platform, dependencies and SPDX.
# The signature and provenance requirements live in sign-node.py and still apply.
BEFORE_COMPONENTS = {479234546, 479234628, 479234676}
RECORDS = {"build-info.json", "platform.json", "dependencies.json", "sbom.spdx.json"}


def is_package(path):
    parent = path.parent
    return (path.parts[:2] == ("lib", "node_modules") and path.name == "package.json" and
            (parent.parent.name == "node_modules" or
             (parent.parent.name.startswith("@") and parent.parent.parent.name == "node_modules")))


def read_archive(archive):
    """Only read bounded JSON documents and hash bin/node. Never follow a link."""
    root = archive.name.removesuffix(".tar.xz")
    docs, installed, seen = {}, [], set()
    binary = None
    total = expanded = 0
    with tarfile.open(archive, "r|xz") as tar:
        for entry in tar:
            expanded += entry.size
            require(0 <= entry.size and expanded <= 1024 ** 3, "oversized package")
            path = PurePosixPath(entry.name)
            require(path.parts and path.parts[0] == root and ".." not in path.parts and
                    path not in seen and len(seen) < 50000, "unexpected or duplicate archive path")
            seen.add(path)
            relative = path.relative_to(root)
            name = relative.as_posix()
            if name == "bin/node":
                require(entry.isfile() and 0 < entry.size <= 512 * 1024 * 1024, "invalid node binary")
                binary = hashlib.file_digest(tar.extractfile(entry), "sha256").hexdigest()
                continue
            if name not in RECORDS and not is_package(relative):
                continue
            total += entry.size
            require(entry.isfile() and 0 < entry.size <= 4 * 1024 * 1024 and total <= 16 * 1024 * 1024,
                    "invalid component record")
            data = parse_json(tar.extractfile(entry).read())
            require(isinstance(data, dict), "invalid component JSON")
            if name in RECORDS:
                docs[name] = data
            else:
                require(all(isinstance(data[k], str) and 0 < len(data[k]) <= 256 for k in ("name", "version")),
                        "invalid installed package")
                installed.append({"name": data["name"], "version": data["version"], "path": str(relative.parent)})
    require(binary and any(p["path"] == "lib/node_modules/npm" and p["name"] == "npm" for p in installed),
            "missing Node or npm")
    # Match the builder's ordering of package.json paths, including nested packages.
    installed.sort(key=lambda p: PurePosixPath(p["path"]) / "package.json")
    return docs, installed, binary


def check_records(docs, installed, binary, package, arch, record):
    node = package.partition("-r")[0]
    require(docs.keys() == RECORDS, "incomplete component records")
    info, deps = docs["build-info.json"], docs["dependencies.json"]
    require(info["node"] == deps["node"] == node and info["arch"] == arch and info["platform"] == "linux"
            and info["package_version"] == package and info["binary_sha256"] == binary
            and info["source"]["gpg_verified"] is True and "--fully-static" in info["configure"],
            "inconsistent build identity")
    require(re.fullmatch("[0-9a-f]{40}", info["builder_revision"]) and
            re.fullmatch("[0-9a-f]{64}", info["source"]["sha256"]), "invalid build inputs")
    require(info["base_image"].startswith("alpine:") and info["packages"], "invalid build platform")
    platform = platform_record(info["base_image"].removeprefix("alpine:"), info["static_packages"]["musl"],
                               info["alpine"], info["packages"])
    require(platform == docs["platform.json"] and platform["packages"] == info["static_packages"],
            "inconsistent static packages")
    series = ".".join(info["alpine"].split(".")[:2])
    if record:
        require(record["commit"] == info["builder_revision"], "unexpected builder revision")
        require((record["alpine"], record["musl"]) == (series, platform["packages"]["musl"]),
                "build differs from the registered platform")
    require(installed == deps["installed"] and {"openssl", "v8", "uv", "npm"} <= deps["resolved"].keys(),
            "inconsistent dependency inventory")
    # Compare signed observations only. runtime_versions() would execute a downloaded binary.
    plan = {"dependencies": {}, "without_npm": False, "without_corepack": False}
    checked = verify({"node": node, "configuration": plan, "overrides": {}, "resolved": deps["resolved"]},
                     plan, node, deps["runtime"])
    require(checked["source_only"] == deps["source_only"], "inconsistent source-only classification")
    for item in installed:
        if item["path"] in ("lib/node_modules/npm", "lib/node_modules/corepack"):
            require(deps["runtime"][item["name"]] == item["version"], "inconsistent tool version")
    require(spdx(info, deps) == docs["sbom.spdx.json"], "inconsistent SPDX inventory")
    return {"evidence": "archive", "alpine": series, "static": platform["packages"],
            "builder": {"base_image": info["base_image"], "commit": info["builder_revision"],
                        "apks": info["packages"], "toolchain": info["toolchain"]},
            "runtime": deps["runtime"], "resolved": deps["resolved"], "source_only": deps["source_only"]}


def collect(repo, release, arch, archive, digest):
    tag = release["tag_name"]
    package = tag.removeprefix("node-")
    source = package.partition("-r")[0]
    record = RELEASES.get(tag) if repo.casefold() == REPOSITORY else None
    if record:
        require(record["id"] == release["id"], "release identity changed")
    require(archive.name == f"{tag}-linux-{arch}.tar.xz", "unexpected component archive")
    try:
        docs, installed, binary = read_archive(archive)
    except (tarfile.TarError, EOFError, RecursionError) as error:
        raise ValueError("unreadable component records") from error
    if not docs and record and record["id"] in BEFORE_COMPONENTS:
        evidence = {"evidence": "legacy", "alpine": record["alpine"], "static": {"musl": record["musl"]},
                    "builder": None, "runtime": None, "resolved": None, "source_only": None}
    else:
        evidence = check_records(docs, installed, binary, package, arch, record)

    rules = policy()
    replacement = rules.retirements.get(source)
    latest = latest_packages(RELEASES)
    if replacement:
        # The policy already resolved the final package, including any -rN suffix.
        state, target = "retired", replacement
    elif not rules.allows(source):
        state, target = "verify-only", None
    elif not record:
        state, target = "unregistered", None
    elif latest[source] != package:
        state, target = "superseded", latest[source]
    else:
        state, target = "active", None
    return {"tag": tag, "release_id": release["id"], "arch": arch, "source": source,
            "revision": revision(package), "archive_sha256": digest, "binary_sha256": binary,
            "status": state, "replacement": target, "installed": installed, **evidence}


def write_inventory(path, repo, packages):
    packages.sort(key=lambda p: (p["tag"], p["arch"]))
    targets = {(p["tag"], p["arch"]) for p in packages}
    require(packages and len(targets) == len(packages) and
            all((tag, arch) in targets for tag, _ in targets for arch in ("x64", "arm64")),
            "expected one verified package per architecture")
    inventory = {"schema": 1, "repository": repo, "generated_at": datetime.now(timezone.utc).isoformat(),
                 "packages": packages}
    # Refuse to overwrite a previous audit, including a symlink to another file.
    with path.open("x", encoding="utf-8") as output:
        json.dump(inventory, output, sort_keys=True, indent=2, allow_nan=False)
        output.write("\n")
