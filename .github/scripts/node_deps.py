"""Read dependency versions from Node sources, apply a plan and check the installed runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

from node_metadata import sha256
from node_sources import POSTJECT, install


# Names follow process.versions where available. No path comes from the config.
PATHS = {
    "acorn": "acorn/acorn", "acorn-walk": "acorn/acorn-walk", "ares": "cares",
    "cjs_module_lexer": "cjs-module-lexer", "icu": "icu-small", "lief": "LIEF",
    "nghttp3": "ngtcp2/nghttp3", "ngtcp2": "ngtcp2/ngtcp2",
}
ALIASES = {
    "c-ares": "ares", "cares": "ares", "libuv": "uv", "sqlite3": "sqlite",
    "icu-small": "icu", "LIEF": "lief", "cjs-module-lexer": "cjs_module_lexer",
}
PACKAGES = {"acorn", "acorn-walk", "amaro", "corepack", "minimatch", "npm"}
GENERATED = {"acorn", "amaro", "cjs_module_lexer", "undici", "zlib"}
STRINGS = {
    "ada": ("ada.h", "ADA_VERSION"),
    "ares": ("include/ares_version.h", "ARES_VERSION_STR"),
    "histogram": ("include/hdr/hdr_histogram_version.h", "HDR_HISTOGRAM_VERSION"),
    "icu": ("source/common/unicode/uvernum.h", "U_ICU_VERSION"),
    "merve": ("merve.h", "MERVE_VERSION"),
    "nbytes": ("include/nbytes.h", "NBYTES_VERSION"),
    "ncrypto": ("ncrypto.h", "NCRYPTO_VERSION"),
    "nghttp2": ("lib/includes/nghttp2/nghttp2ver.h", "NGHTTP2_VERSION"),
    "nghttp3": ("lib/includes/nghttp3/version.h", "NGHTTP3_VERSION"),
    "ngtcp2": ("lib/includes/ngtcp2/version.h", "NGTCP2_VERSION"),
    "simdjson": ("simdjson.h", "SIMDJSON_VERSION"),
    "simdutf": ("simdutf.h", "SIMDUTF_VERSION"),
    "sqlite": ("sqlite3.h", "SQLITE_VERSION"),
}
NUMBERS = {
    "brotli": ("c/common/version.h", "BROTLI_VERSION"),
    "lief": ("include/LIEF/version.h", "LIEF_VERSION"),
    "llhttp": ("include/llhttp.h", "LLHTTP_VERSION"),
    "uv": ("include/uv/version.h", "UV_VERSION"),
    "uvwasi": ("include/uvwasi.h", "UVWASI_VERSION"),
    "zstd": ("lib/zstd.h", "ZSTD_VERSION"),
}
OTHER = {"openssl", "v8", "crates", "libffi", "inspector_protocol", "perfetto",
         "googletest", "postject"}
KNOWN = PACKAGES | GENERATED | STRINGS.keys() | NUMBERS.keys() | OTHER
# These inputs have no independent process.versions entry in the static build.
SOURCE_ONLY = {"acorn-walk", "crates", "googletest", "histogram", "inspector_protocol",
               "minimatch", "perfetto", "postject"}
V8_SUFFIX = r"""['"]v8_embedder_string['"]:\s*['"]([^'"]*)"""
VERSION = r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][0-9A-Za-z._+-]+)?"


def require(test, message):
    if not test:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate key: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def check_node(value):
    require(isinstance(value, str) and re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", value),
            "expected a stable Node version like v24.24.0")
    return "v" + value.removeprefix("v")


def normalize(data, without_npm=False, without_corepack=False):
    require(isinstance(data, dict) and data.keys() <= {"node", "dependencies"},
            "expected an object with dependencies and optional node")
    specs = data.get("dependencies")
    require(isinstance(specs, dict) and specs, "dependencies must be a nonempty object")
    deps = {}
    for key, value in specs.items():
        name = ALIASES.get(key, key)
        require(name in KNOWN, f"unknown dependency {key!r}; run --list-deps for this Node version")
        require(name not in deps, f"duplicate dependency: {name}")
        spec = value.copy() if isinstance(value, dict) else {"version": value}
        require(spec.keys() <= {"version", "from_node", "sha256"},
                f"{name}: expected version, optional from_node or sha256")
        version = spec.get("version")
        pattern = VERSION
        if name == "googletest":
            pattern = r"sha256:[a-f0-9]{64}"
        elif name == "inspector_protocol":
            pattern = r"[a-f0-9]{40}"
        require(isinstance(version, str) and len(version) <= 100 and re.fullmatch(pattern, version),
                f"{name}: expected an exact version string")
        if "from_node" in spec:
            require("sha256" not in spec, f"{name}: choose from_node or sha256")
            spec["from_node"] = check_node(spec["from_node"])
        if "sha256" in spec:
            checksum = spec["sha256"]
            require(isinstance(checksum, str) and re.fullmatch("[a-f0-9]{64}", checksum),
                    f"{name}: expected a lowercase SHA-256")
        if name == "openssl":
            require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:\+quic)?", version), "openssl: expected x.y.z or x.y.z+quic")
            require("sha256" not in spec or "+" not in version, "openssl: use from_node for a +quic source")
        require(not (name == "npm" and without_npm), "npm conflicts with WITHOUT_NPM")
        require(not (name == "corepack" and without_corepack), "corepack conflicts with WITHOUT_COREPACK")
        deps[name] = spec
    plan = {"dependencies": deps, "without_npm": without_npm, "without_corepack": without_corepack}
    if "node" in data:
        plan["node"] = check_node(data["node"])
    return plan


def location(root, name):
    if name == "simdutf" and not (root / "deps/simdutf").is_dir():
        return root / "deps/v8/third_party/simdutf"
    return root / "deps" / PATHS.get(name, name)


def capture(path, pattern):
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.M)
    require(match, f"cannot determine version in {path}")
    return match[1]


def define(path, key):
    return capture(path, rf'^\s*#\s*define[ \t]+{key}[ \t]+"([^"]+)"')


def parts(path, names):
    return ".".join(capture(path, rf"^\s*#\s*define[ \t]+{key}[ \t]+([0-9]+)\b") for key in names)


def version_of(root, name):
    folder = location(root, name)
    require(folder.is_dir(), f"{name} is not bundled by this Node source")
    if name in STRINGS:
        file, key = STRINGS[name]
        return define(folder / file, key)
    if name in NUMBERS:
        file, prefix = NUMBERS[name]
        suffix = "RELEASE" if name == "zstd" else "PATCH"
        return parts(folder / file, [prefix + "_" + k for k in ("MAJOR", "MINOR", suffix)])
    if name in PACKAGES:
        return read_json(folder / "package.json")["version"]
    if name in {"undici", "cjs_module_lexer"}:
        manifest = folder / "src/package.json"
        return read_json(manifest if manifest.exists() else folder / "package.json")["version"]
    if name == "openssl":
        data = folder / "openssl/VERSION.dat"
        number = ".".join(capture(data, rf"^{key}=([0-9]+)$") for key in ("MAJOR", "MINOR", "PATCH"))
        suffix = re.search(r"^BUILD_METADATA=(.+)$", data.read_text(), re.M)
        return number + ("+" + suffix[1] if suffix else "")
    if name == "v8":
        number = parts(folder / "include/v8-version.h",
                       ["V8_MAJOR_VERSION", "V8_MINOR_VERSION", "V8_BUILD_NUMBER", "V8_PATCH_LEVEL"])
        suffix = capture(root / "common.gypi", V8_SUFFIX)
        return number.removesuffix(".0") + suffix
    if name == "zlib":
        version = define(root / "src/zlib_version.h", "ZLIB_VERSION")
        bundled = define(folder / "zlib.h", "ZLIB_VERSION")
        require(re.fullmatch(re.escape(bundled) + r"(?:-[0-9a-f]{7,40})?", version),
                "zlib.h and Node's generated zlib_version.h disagree")
        return version
    if name == "libffi":
        return capture(folder / "configure.ac", r"AC_INIT\(\[libffi\],\[(.*?)\]")
    if name == "inspector_protocol":
        return capture(folder / "README.node", r"^Revision:\s*([a-f0-9]+)")
    if name == "crates":
        return tomllib.loads((folder / "Cargo.toml").read_text())["package"]["version"]
    if name == "perfetto":
        return (folder / "VERSION").read_text().strip()
    if name == "postject":
        # Follow Node's update-postject.sh and check that its fixture matches the shipped header.
        require(sha256(folder / "postject-api.h") == sha256(root / POSTJECT / "dist/postject-api.h"),
                "postject: bundled header and version fixture disagree")
        return read_json(root / POSTJECT / "package.json")["version"]
    # This vendored snapshot does not expose a reliable upstream version.
    if name == "googletest":
        digest = hashlib.sha256()
        for file in sorted(p for p in folder.rglob("*") if p.is_file()):
            digest.update(str(file.relative_to(folder)).encode() + b"\0" + bytes.fromhex(sha256(file)))
        return "sha256:" + digest.hexdigest()
    raise ValueError(f"no version reader for {name}")


def inventory(root):
    return {name: version_of(root, name) for name in sorted(KNOWN) if location(root, name).is_dir()}


def check_pins(plan, versions):
    for name, spec in plan["dependencies"].items():
        actual = versions.get(name)
        require(actual == spec["version"], f"{name}: expected {spec['version']}, found {actual or 'unavailable'}")


def swap(src, dest):
    require(src.is_dir(), f"missing dependency directory: {src}")
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, symlinks=True)


def simdutf_license(path):
    return path / ("LICENSE-MIT" if (path / "LICENSE-MIT").is_file() else "LICENSE")


def transplant(root, donor, name):
    """Use Node's vendored copy, including generated sources and build definitions."""
    source, target = location(donor, name), location(root, name)
    if name == "simdutf":
        # Since Node 24 the files live under V8. Keep the target's build rules.
        for file in ("simdutf.cpp", "simdutf.h"):
            shutil.copy2(source / file, target / file)
        shutil.copy2(simdutf_license(source), simdutf_license(target))
        return
    # simdutf has its own pin. Do not silently change it along with V8.
    nested = target / "third_party/simdutf"
    if name == "v8" and nested.is_dir():
        original = donor / ".base-simdutf"
        nested.rename(original)
        swap(source, target)
        swap(original, nested)
    elif name == "lief" and (target / "lief.gyp").is_file() and not (source / "lief.gyp").exists():
        # Node 24 vendors LIEF without Node 26's build rule.
        rule = (target / "lief.gyp").read_bytes()
        swap(source, target)
        (target / "lief.gyp").write_bytes(rule)
    else:
        swap(source, target)
    if name in GENERATED:
        header = f"src/{name}_version.h"
        shutil.copy2(donor / header, root / header)
    if name == "postject":
        swap(donor / POSTJECT, root / POSTJECT)
    if name in ("ngtcp2", "nghttp3"):
        license_file = "LICENSE_" + name
        shutil.copy2(source.parent / license_file, target.parent / license_file)
    if name == "v8":
        swap(donor / "tools/v8_gypfiles", root / "tools/v8_gypfiles")
        common = root / "common.gypi"
        pattern = r"""(['"]v8_embedder_string['"]:\s*['"])([^'"]*)"""
        suffix = capture(donor / "common.gypi", V8_SUFFIX)
        text, count = re.subn(pattern, lambda m: m[1] + suffix, common.read_text())
        require(count == 1, "could not set V8 embedder version")
        common.write_text(text)


def prepare(root, plan, node, ssl_digest=None):
    versions = inventory(root)
    specs = plan["dependencies"]
    missing = set(specs) - versions.keys()
    require(not missing, f"not bundled by {node}: {', '.join(sorted(missing))}")
    records = {}
    grouped = {}
    for name, spec in specs.items():
        if "from_node" in spec:
            grouped.setdefault(spec["from_node"], []).append(name)
    # V8 includes simdutf on newer lines. Always apply an explicit simdutf pin last.
    for version in sorted(grouped, key=lambda v: "v8" not in grouped[v]):
        archive = root.parent / f"node-{version}.tar.gz"
        digest = sha256(archive)
        with tempfile.TemporaryDirectory(dir=root.parent) as temp:
            donor = Path(temp)
            subprocess.run(["tar", "--no-same-owner", "-xzf", archive, "-C", donor,
                            "--strip-components=1"], check=True)
            for name in sorted(grouped[version], key=lambda k: k != "v8"):
                expected = specs[name]["version"]
                actual = version_of(donor, name)
                require(actual == expected, f"{version} bundles {name} {actual}, expected {expected}")
                transplant(root, donor, name)
                records[name] = {"from_node": version, "sha256": digest}
                print(f"{name} {expected} from Node {version}", file=sys.stderr)
    for name, spec in specs.items():
        if "from_node" in spec:
            continue
        if name == "openssl" and ssl_digest:
            records[name] = {"source": "openssl", "sha256": ssl_digest}
        elif "sha256" in spec or version_of(root, name) != spec["version"]:
            records[name] = install(root, name, location(root, name), spec)
    resolved = inventory(root)
    check_pins(plan, resolved)
    for name in sorted(GENERATED & resolved.keys()):
        require(define(root / f"src/{name}_version.h", name.upper() + "_VERSION") == resolved[name],
                f"{name}: generated version header does not match sources")
    return {"node": node, "configuration": plan, "resolved": resolved, "overrides": records}


def runtime_versions(dest):
    env = dict(os.environ, PATH=f"{dest}/bin:/usr/bin:/bin", COREPACK_ENABLE_NETWORK="0")
    def output(program, *args):
        return subprocess.check_output([dest / "bin" / program, *args], text=True, env=env).strip()
    runtime = json.loads(output("node", "-p", "JSON.stringify(process.versions)"))
    for cli in ("npm", "npx", "corepack"):
        if (dest / "bin" / cli).exists():
            runtime[cli] = output(cli, "--version")
    return runtime


def verify(record, plan, node, runtime):
    require(record["node"] == node == "v" + runtime["node"], "unexpected Node version")
    require(record["configuration"] == plan, "dependency configuration differs from cached package")
    resolved = record["resolved"]
    require(isinstance(resolved, dict) and resolved.keys() <= KNOWN, "invalid resolved versions")
    check_pins(plan, resolved)
    overrides = record["overrides"]
    require(isinstance(overrides, dict) and overrides.keys() <= plan["dependencies"].keys(),
            "unexpected dependency overrides")
    for name, spec in plan["dependencies"].items():
        if name in overrides or "from_node" in spec or "sha256" in spec:
            source = overrides.get(name)
            require(isinstance(source, dict) and re.fullmatch("[a-f0-9]{64}", source.get("sha256", ""))
                    and source.get("from_node") == spec.get("from_node")
                    and ("sha256" not in spec or spec["sha256"] == source["sha256"]),
                    f"{name}: dependency source differs from configuration")
    source_only = []
    for name, expected in resolved.items():
        if (name == "npm" and plan["without_npm"]) or (name == "corepack" and plan["without_corepack"]):
            require(name not in runtime, f"unexpected {name} in package")
            continue
        actual = runtime.get(name)
        if not actual and (name in SOURCE_ONLY or name in {"nghttp3", "ngtcp2", "lief"}):
            source_only.append(name)
            continue
        require(actual == expected, f"runtime {name}: expected {expected}, found {actual or 'unavailable'}")
    require(runtime.get("npm") == runtime.get("npx"), "npm and npx versions differ")
    checked = {**record, "runtime": runtime, "source_only": sorted(source_only)}
    if "runtime" in record:
        require(record == checked, "runtime differs from DEPENDENCIES.json")
    return checked


def save_licenses(root, dest, names):
    entries = []
    for name in sorted(names):
        folder = location(root, name)
        if name == "openssl":
            folder /= "openssl"
        paths = [folder.parent / f"LICENSE_{name}"] if name in ("ngtcp2", "nghttp3") else [
            p for p in sorted(folder.glob("*")) if p.is_file() and p.name.upper().startswith(("LICENSE", "COPYING"))
        ]
        for path in paths:
            entries.append(f"--- {path.relative_to(root)} ---\n{path.read_text(errors='replace')}\n")
    if entries:
        (dest / "LICENSE.dependencies").write_text("\n".join(entries))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("normalize", "list", "prepare", "record", "verify"))
    parser.add_argument("path", type=Path)
    parser.add_argument("--node")
    parser.add_argument("--dest", type=Path)
    parser.add_argument("--openssl-sha256")
    args = parser.parse_args()
    root = args.path
    if args.action == "normalize":
        data = normalize(read_json(root), os.getenv("WITHOUT_NPM") == "1",
                         os.getenv("WITHOUT_COREPACK") == "1")
        print(json.dumps(data, sort_keys=True, separators=(",", ":")))
        return
    node = check_node(args.node)
    if args.action == "list":
        data = {"node": node, "dependencies": inventory(root)}
        for name in ("npm", "corepack"):
            if os.getenv("WITHOUT_" + name.upper()) == "1":
                data["dependencies"].pop(name, None)
        normalize(data)
        print(json.dumps(data, indent=2))
        return
    plan = json.load(sys.stdin)
    if args.action == "prepare":
        record = prepare(root, plan, node, args.openssl_sha256)
        record["node_sha256"] = sha256(root.parent / f"node-{node}.tar.gz")
        (root / ".node-dependencies.json").write_text(json.dumps(record, sort_keys=True))
        print("Verified source pins: " + ", ".join(f"{k}={s['version']}" for k, s in plan["dependencies"].items()))
    elif args.action == "record":
        record = read_json(root / ".node-dependencies.json")
        record = verify(record, plan, node, runtime_versions(args.dest))
        save_licenses(root, args.dest, record["overrides"])
        (args.dest / "DEPENDENCIES.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    else:
        require(not (root / "DEPENDENCIES.json").is_symlink(), "unexpected dependency record symlink")
        record = read_json(root / "DEPENDENCIES.json")
        require("runtime" in record, "incomplete dependency record")
        verify(record, plan, node, runtime_versions(root))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"ERROR: dependency configuration: {exc}")
