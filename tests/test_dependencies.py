"""Exercise dependency selection, archive verification and offline custom builds."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
INSTALLED = not (ROOT / "check-and-build.sh").exists()
SCRIPTS = Path("/usr/local/bin") if INSTALLED else ROOT / ".github/scripts"
BUILD = (SCRIPTS if INSTALLED else ROOT) / "check-and-build.sh"
sys.path.insert(0, str(SCRIPTS))

import node_deps as deps
import node_sources as sources


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def uv(root, version):
    write(root / "deps/uv/include/uv/version.h", "".join(
        f"#define UV_VERSION_{key} {number}\n"
        for key, number in zip(("MAJOR", "MINOR", "PATCH"), version.split("."))))


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fetch = self.enterContext(patch.object(sources, "fetch", side_effect=AssertionError("network")))

    def test_aliases_exact_versions_and_normalization(self):
        data = {"libuv": "1.52.1", "c-ares": "1.34.9", "icu-small": "78.3"}
        canonical = {"uv": {"version": "1.52.1"}, "ares": "1.34.9", "icu": "78.3"}
        self.assertEqual(deps.normalize({"node": "22.1.2", "dependencies": data}),
                         deps.normalize({"node": "v22.1.2", "dependencies": canonical}))

    def test_example_and_supported_sources(self):
        example = deps.normalize(deps.read_json(ROOT / "dependencies.example.json"))
        self.assertIn("node", example)
        self.assertIn("dependencies", example)
        self.assertTrue(sources.REGISTRY | sources.ASSETS.keys() | sources.TAG_URLS.keys() <= deps.KNOWN)

    def test_bad_configs_fail_closed(self):
        invalid = [{}, [], None, {"no-such-library": "1.2.3"}, {"uv": "latest"}, {"uv": "^1.2.3"},
                   {"uv": 1}, {"uv": "1.2.3\nuname"}, {"uv": "../1.2.3"}, {"uv": {"version": "1.2.3", "run": "true"}},
                   {"uv": "1.2.3", "libuv": "1.2.3"}, {"npm": {"version": "10.1.1", "sha256": "bad"}},
                   {"uv": "sha256:" + "a" * 64}, {"googletest": "1.0.0"}, {"inspector_protocol": "1234abcd"},
                   {"uv": {"version": "1.2.3", "from_node": "nightly"}},
                   {"uv": {"version": "1.2.3", "sha256": "a" * 64, "from_node": "v22.1.2"}}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                deps.normalize({"dependencies": value})
        with self.assertRaises(ValueError):
            deps.normalize({"dependencies": {"uv": "1.2.3"}, "unknown": False})
        with self.assertRaises(ValueError):
            deps.normalize({"dependencies": {"npm": "10.0.1"}}, without_npm=True)
        with self.assertRaises(ValueError):
            deps.normalize({"dependencies": {"corepack": "0.37.0"}}, without_corepack=True)
        write(self.root / "bad.json", '{"dependencies":{"uv":"1.0.0","uv":"1.0.1"}}')
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            deps.read_json(self.root / "bad.json")

    def test_unavailable_dependency_fails_before_fetch(self):
        plan = deps.normalize({"dependencies": {"corepack": "0.37.0"}})
        with self.assertRaisesRegex(ValueError, "not bundled"):
            deps.prepare(self.root, plan, "v26.1.0")

    def test_postject_version_requires_matching_header(self):
        write(self.root / sources.POSTJECT / "package.json", '{"version":"1.0.0-alpha.6"}')
        write(self.root / sources.POSTJECT / "dist/postject-api.h", "fixture")
        header = self.root / "deps/postject/postject-api.h"
        write(header, "fixture")
        self.assertEqual(deps.version_of(self.root, "postject"), "1.0.0-alpha.6")
        write(header, "unrelated")
        with self.assertRaisesRegex(ValueError, "disagree"):
            deps.version_of(self.root, "postject")

    def test_older_node_versions_keep_their_suffixes(self):
        write(self.root / "deps/zlib/zlib.h", '#define ZLIB_VERSION "1.3.0.1-motley"')
        write(self.root / "src/zlib_version.h", '#define ZLIB_VERSION "1.3.0.1-motley-82a5fec"')
        write(self.root / "deps/openssl/openssl/VERSION.dat", "MAJOR=3\nMINOR=0\nPATCH=15\nBUILD_METADATA=quic\n")
        write(self.root / "deps/cjs-module-lexer/package.json", '{"version":"1.4.1"}')
        expected = {"zlib": "1.3.0.1-motley-82a5fec", "openssl": "3.0.15+quic", "cjs_module_lexer": "1.4.1"}
        self.assertEqual(deps.inventory(self.root), expected)
        deps.normalize({"dependencies": expected})
        write(self.root / "deps/zlib/zlib.h", '#define ZLIB_VERSION "1.3.0.1"')
        with self.assertRaisesRegex(ValueError, "disagree"):
            deps.version_of(self.root, "zlib")

    def test_lief_keeps_node_26_build_rules_when_donor_has_none(self):
        donor = self.root / "donor"
        write(self.root / "deps/LIEF/lief.gyp", "build rules")
        write(donor / "deps/LIEF/src/library.cpp", "new code")
        deps.transplant(self.root, donor, "lief")
        self.assertEqual((self.root / "deps/LIEF/lief.gyp").read_text(), "build rules")
        self.assertEqual((self.root / "deps/LIEF/src/library.cpp").read_text(), "new code")

    def test_simdutf_moves_without_overwriting_the_target_build_rules(self):
        donor = self.root / "donor"
        src = donor / "deps/v8/third_party/simdutf"
        dest = self.root / "deps/simdutf"
        for file in ("LICENSE", "simdutf.cpp", "simdutf.h"):
            write(src / file, '#define SIMDUTF_VERSION "7.7.0"\n')
        write(dest / "simdutf.gyp", "local")
        write(dest / "LICENSE-MIT", "old")
        deps.transplant(self.root, donor, "simdutf")
        self.assertEqual(deps.version_of(self.root, "simdutf"), "7.7.0")
        self.assertEqual((dest / "simdutf.gyp").read_text(), "local")
        self.assertEqual((dest / "LICENSE-MIT").read_bytes(), (src / "LICENSE").read_bytes())
        write(dest / "LICENSE-MIT", "other")
        deps.transplant(donor, self.root, "simdutf")
        self.assertEqual((src / "LICENSE").read_text(), "other")

    def test_v8_switch_preserves_the_node_suffix_and_build_rules(self):
        donor = self.root / "donor"
        for folder, rev in ((donor, "12"), (self.root, "11")):
            write(folder / "deps/v8/include/v8-version.h",
                  "#define V8_MAJOR_VERSION 13\n#define V8_MINOR_VERSION 6\n"
                  "#define V8_BUILD_NUMBER 233\n#define V8_PATCH_LEVEL 17\n")
            write(folder / "common.gypi", f"'v8_embedder_string': '-node.{rev}',")
            write(folder / "tools/v8_gypfiles/v8.gyp", rev)
            write(folder / "deps/v8/third_party/simdutf/simdutf.h", f'#define SIMDUTF_VERSION "7.0.{rev}"')
        deps.transplant(self.root, donor, "v8")
        self.assertEqual(deps.version_of(self.root, "v8"), "13.6.233.17-node.12")
        self.assertEqual(deps.version_of(self.root, "simdutf"), "7.0.11")
        self.assertEqual(deps.version_of(donor, "simdutf"), "7.0.12")
        self.assertEqual((self.root / "tools/v8_gypfiles/v8.gyp").read_text(), "12")

    def test_cached_record_has_to_match_the_pin_and_the_runtime(self):
        plan = deps.normalize({"dependencies": {"uv": "1.52.1"}})
        runtime = {"node": "22.1.2", "uv": "1.52.1"}
        record = dict(configuration=plan, node="v22.1.2", resolved={"uv": "1.52.1"}, overrides={})
        lock = deps.verify(record, plan, "v22.1.2", runtime)
        with self.assertRaisesRegex(ValueError, "runtime uv"):
            deps.verify(lock, plan, "v22.1.2", {**runtime, "uv": "1.51.0"})
        with self.assertRaisesRegex(ValueError, "configuration differs"):
            deps.verify(lock, deps.normalize({"dependencies": {"uv": "1.51.0"}}), "v22.1.2", runtime)
        with self.assertRaisesRegex(ValueError, "expected"):
            deps.verify({**lock, "resolved": {}}, plan, "v22.1.2", runtime)

    def test_record_checks_source_identity_and_distinguishes_source_only(self):
        spec = {"version": "1.19.0", "from_node": "v24.24.0"}
        plan = deps.normalize({"dependencies": {"nghttp3": spec}})
        source = {"from_node": "v24.24.0", "sha256": "a" * 64}
        record = dict(configuration=plan, node="v22.1.2", resolved={"nghttp3": "1.19.0"},
                      overrides={"nghttp3": source})
        runtime = {"node": "22.1.2", "nghttp3": ""}
        lock = deps.verify(record, plan, "v22.1.2", runtime)
        self.assertEqual(lock["source_only"], ["nghttp3"])
        with self.assertRaisesRegex(ValueError, "runtime differs"):
            deps.verify({**lock, "source_only": []}, plan, "v22.1.2", runtime)
        source["from_node"] = "v26.15.0"
        with self.assertRaisesRegex(ValueError, "source differs"):
            deps.verify(lock, plan, "v22.1.2", runtime)

    def test_versioned_source_snapshot_requires_sha256_and_keeps_gyp(self):
        src = self.root / "snapshot"
        uv(src, "1.52.1")
        write(src / "deps/uv/src/version.c", "replacement")
        target = self.root / "deps/uv"
        uv(self.root, "1.51.0")
        write(target / "uv.gyp", "target build rules")
        write(target / "src/removed.c", "stale")
        tar = self.root / "libuv.tar.gz"
        with tarfile.open(tar, "w:gz") as package:
            package.add(src / "deps/uv", arcname="libuv-1.52.1")
        with self.assertRaisesRegex(ValueError, "sha256"):
            sources.install(self.root, "uv", target, {"version": "1.52.1"})
        self.fetch.side_effect = lambda url, file: shutil.copyfile(tar, file)
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            sources.install(self.root, "uv", target, {"version": "1.52.1", "sha256": "a" * 64})
        self.assertEqual(deps.version_of(self.root, "uv"), "1.51.0")
        sources.install(self.root, "uv", target, {"version": "1.52.1", "sha256": deps.sha256(tar)})
        self.assertEqual(deps.version_of(self.root, "uv"), "1.52.1")
        self.assertEqual((target / "uv.gyp").read_text(), "target build rules")
        self.assertFalse((target / "src/removed.c").exists())

    def test_registry_integrity_and_generated_header(self):
        url = "https://registry.npmjs.org/acorn/-/acorn-8.19.0.tgz"
        target = self.root / "deps/acorn/acorn"
        write(target / "package.json", '{"version":"8.16.0"}')
        header = self.root / "src/acorn_version.h"
        write(header, '#define ACORN_VERSION "8.16.0"\n')
        archive = self.root / "package.tgz"
        bundle = self.root / "package"
        write(bundle / "package.json", '{"name":"acorn","version":"8.19.0"}')
        write(bundle / "dist/acorn.js", "module.exports = {};")
        with tarfile.open(archive, "w:gz") as data:
            data.add(bundle, arcname="package")
        digest = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
        metadata = dict(name="acorn", version="8.19.0", dist=dict(tarball=url, integrity="invalid"))
        def fetch(req, file):
            if req == url:
                shutil.copyfile(archive, file)
            else:
                self.assertEqual(req, "https://registry.npmjs.org/acorn/8.19.0")
                file.write_text(json.dumps(metadata))
        self.fetch.side_effect = fetch
        plan = deps.normalize({"dependencies": {"acorn": "8.19.0"}})
        with self.assertRaisesRegex(ValueError, "integrity"):
            deps.prepare(self.root, plan, "v22.1.2")
        self.assertEqual(deps.version_of(self.root, "acorn"), "8.16.0")
        metadata["dist"]["integrity"] = "sha512-" + digest
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            sources.install(self.root, "acorn", target, {"version": "8.19.0", "sha256": "a" * 64})
        record = deps.prepare(self.root, plan, "v22.1.2")
        self.assertEqual(record["overrides"]["acorn"]["sha256"], deps.sha256(archive))
        self.assertEqual(deps.define(header, "ACORN_VERSION"), "8.19.0")

    def test_github_release_digest_and_exact_zip_members(self):
        archive = self.root / "singleheader.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("simdjson.h", '#define SIMDJSON_VERSION "5.3.0"\n')
            bundle.writestr("simdjson.cpp", "source")
            bundle.writestr("../unused", "unused")
        target = self.root / "deps/simdjson"
        write(target / "simdjson.h", '#define SIMDJSON_VERSION "5.2.0"\n')
        asset = dict(name="singleheader.zip", state="uploaded", digest=None)
        def fetch(req, file):
            if req.endswith(".zip"):
                shutil.copyfile(archive, file)
            else:
                file.write_text(json.dumps(dict(tag_name="v5.3.0", assets=[asset])))
        self.fetch.side_effect = fetch
        plan = deps.normalize({"dependencies": {"simdjson": "5.3.0"}})
        with self.assertRaisesRegex(ValueError, "upstream digest"):
            deps.prepare(self.root, plan, "v26.1.0")
        asset["digest"] = "sha256:" + deps.sha256(archive)
        result = deps.prepare(self.root, plan, "v26.1.0")
        self.assertEqual(result["resolved"]["simdjson"], "5.3.0")
        self.assertFalse((target.parent / "unused").exists())

    def test_perfetto_checks_the_embedded_sdk_version(self):
        target = self.root / "deps/perfetto"
        write(target / "sdk/perfetto.cc", "old")
        archive = self.root / "perfetto.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("perfetto.h", "header")
            bundle.writestr("perfetto.cc", '#define PERFETTO_VERSION_STRING() "v59.1-1e9c61e98"')
            bundle.writestr("LICENSE", "license")
        with self.assertRaisesRegex(ValueError, "SDK"):
            sources.install_zip("perfetto", "58.0", archive, target)
        sources.install_zip("perfetto", "59.1", archive, target)
        self.assertEqual(deps.version_of(self.root, "perfetto"), "59.1")

    def test_sqlite_download_checks_current_sha3_or_pinned_historical_sha256(self):
        archive = self.root / "sqlite.zip"
        target = self.root / "deps/sqlite"
        write(target / "sqlite3.h", '#define SQLITE_VERSION "3.54.1"')
        with zipfile.ZipFile(archive, "w") as bundle:
            for file in ("sqlite3.h", "sqlite3ext.h", "sqlite3.c"):
                bundle.writestr("sqlite-amalgamation-3550000/" + file, '#define SQLITE_VERSION "3.55.0"')
        sha3 = "a" * 64
        def fetch(url, file):
            if url.endswith("download.html"):
                file.write_text(f"PRODUCT,3.55.0,2026/sqlite-amalgamation-3550000.zip,100,{sha3}\n")
            elif url.endswith("chronology.html"):
                file.write_text("<tr><td><a>2026-10-01</a></td><td data-sortkey='3540100'><a>3.54.1</a></td></tr>")
            else:
                self.assertEqual(url, "https://www.sqlite.org/2026/sqlite-amalgamation-3550000.zip")
                shutil.copyfile(archive, file)
        self.fetch.side_effect = fetch
        plan = deps.normalize({"dependencies": {"sqlite3": "3.55.0"}})
        with self.assertRaisesRegex(ValueError, "SHA3-256 mismatch"):
            deps.prepare(self.root, plan, "v26.15.0")
        sha3 = hashlib.sha3_256(archive.read_bytes()).hexdigest()
        record = deps.prepare(self.root, plan, "v26.15.0")
        self.assertEqual(record["resolved"]["sqlite"], "3.55.0")
        with self.assertRaisesRegex(ValueError, "historical"):
            sources.sqlite_source("3.54.1", None, self.root)
        self.assertEqual(sources.sqlite_source("3.54.1", "a" * 64, self.root),
                         ("https://www.sqlite.org/2026/sqlite-amalgamation-3540100.zip", None))

    def test_tar_cannot_write_outside_extraction_directory(self):
        archive = self.root / "bad.tgz"
        with tarfile.open(archive, "w:gz") as bundle:
            member = tarfile.TarInfo("../unexpected")
            member.size = 1
            bundle.addfile(member, io.BytesIO(b"x"))
        with self.assertRaises(ValueError):
            sources.extract(archive, self.root / "unpack")
        self.assertFalse((self.root / "unexpected").exists())


class BuilderTests(unittest.TestCase):
    """Use two tiny source releases and a static C test double in the offline image."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dist = self.root / "dist"
        self.config = self.root / "versions.json"
        self.data = self.root / "data"
        self.spec = {"version": "1.52.1", "from_node": "v24.1.0"}
        self.plan = {"node": "v22.1.2", "dependencies": {"uv": self.spec}}
        self.config.write_text(json.dumps(self.plan))
        self.gh_log = self.root / "called-gh"
        fake = self.root / "bin/gh"
        write(fake, '#!/bin/sh\ntouch "$GH_LOG"\nexit 1\n')
        fake.chmod(0o755)
        self.env = dict(PATH=f"{fake.parent}:{os.environ['PATH']}", HOME=str(self.root),
                        DATA_DIR=str(self.data), NODE_VERSION="v22.1.2", NODE_DIST_URL=self.dist.as_uri(),
                        MIN_WORK_MIB="1", MIN_OUTPUT_MIB="1",
                        WITHOUT_NPM="1", GH_LOG=str(self.gh_log),
                        SKIP_GPG_VERIFY="1")
        self.fixture("v22.1.2", "1.51.0")
        self.fixture("v24.1.0", "1.52.1")

    def fixture(self, version, libuv):
        src = self.root / ("node-" + version)
        uv(src, libuv)
        write(src / "deps/uv/LICENSE", "libuv license")
        for name in ("README.md", "LICENSE", "CHANGELOG.md"):
            write(src / name, name)
        write(src / "configure", """#!/bin/sh
set -eu
if [ "$1" = --help ]; then echo "--fully-static --without-npm"; exit 0; fi
for opt in "$@"; do
  case "$opt" in --prefix=*) echo "prefix=${opt#--prefix=}" > config.mk ;; esac
done
""")
        (src / "configure").chmod(0o755)
        write(src / "Makefile", """include config.mk
install:
\tmkdir -p $(prefix)/bin
\tcc -static main.c -o $(prefix)/bin/node
""")
        write(src / "main.c", r'''#include <stdio.h>
#include <string.h>
#include "deps/uv/include/uv/version.h"
int main(int argc, char **argv) {
  if (argc == 2 && !strcmp(argv[1], "--version")) puts("v22.1.2");
  else if (argc != 3) return 1;
  else if (!strcmp(argv[2], "process.versions.openssl")) puts("3.5.10");
  else if (!strcmp(argv[2], "process.config.variables.node_install_corepack")) puts("false");
  else if (!strcmp(argv[2], "JSON.stringify(process.versions)"))
    printf("{\"node\":\"22.1.2\",\"uv\":\"%d.%d.%d\"}\n",
           UV_VERSION_MAJOR, UV_VERSION_MINOR, UV_VERSION_PATCH);
  else return 1;
}
''')
        path = self.dist / version / f"node-{version}.tar.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(path, "w:gz") as package:
            package.add(src, arcname=src.name)
        write(path.parent / "SHASUMS256.txt", f"{deps.sha256(path)}  {path.name}\n")

    def run_builder(self, *args, fail=False, **env):
        result = subprocess.run(["bash", BUILD, *args], env={**self.env, **env}, cwd=self.root,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(result.returncode != 0, fail, result.stdout + result.stderr)
        self.assertFalse(self.gh_log.exists(), "custom build attempted GitHub publication")
        return result

    def test_export_is_reusable_json_and_preflight_does_not_build(self):
        data = json.loads(self.run_builder("--list-deps").stdout)
        self.assertEqual(data, {"node": "v22.1.2", "dependencies": {"uv": "1.51.0"}})
        self.run_builder("--check", "--config", self.config)
        self.config.write_text(json.dumps(data))
        result = self.run_builder("--check", NODE_DEPS_FILE=str(self.config))
        self.assertIn("uv=1.51.0", result.stdout)
        self.assertEqual(list((self.data / "output").iterdir()), [])

    def test_config_can_follow_major_and_cli_overrides_file_path(self):
        index = self.dist / "index.json"
        write(index, json.dumps([{"version": v, "files": ["src"]} for v in ("v24.1.0", "v22.1.2")]))
        write(self.config, json.dumps({"dependencies": self.plan["dependencies"]}))
        result = self.run_builder("--config", self.config, "--check", NODE_VERSION="", NODE_MAJOR="22",
                                  NODE_INDEX_URL=index.as_uri(), NODE_DEPS_FILE=str(self.root / "unused.json"))
        self.assertIn("latest Node.js v22 release: v22.1.2", result.stdout)
        self.assertIn("uv=1.52.1", result.stdout)

    def test_status_and_error_logs_are_complete_at_exit(self):
        # Simulate buffered output and use a regular file. PIPE would keep
        # subprocess.run waiting for an unfinished logger on its own.
        tee = self.root / "bin/tee"
        write(tee, '#!/bin/sh\ncat > "$HOME/buffer"\n'
                   f'exec "{shutil.which("tee")}" "$@" < "$HOME/buffer"\n')
        tee.chmod(0o755)
        log = self.root / "result.log"
        for version, status, message in (("v22.1.2", 0, "node-v22.1.2.tar.gz sha256"),
                                         ("v22.1.3", 1, "failed to download SHASUMS256.txt")):
            with log.open("w") as stream:
                cmd = subprocess.run(["bash", BUILD, "--check"], cwd=self.root, timeout=30,
                                     env={**self.env, "NODE_VERSION": version}, stdout=stream,
                                     stderr=subprocess.STDOUT)
            self.assertEqual(cmd.returncode, status)
            self.assertIn(message, log.read_text())

    def test_excluded_tools_do_not_appear_in_the_export(self):
        src = self.root / "node-v22.1.2"
        for tool in ("npm", "corepack"):
            write(src / "deps" / tool / "package.json", '{"version":"1.0.0"}')
        self.fixture("v22.1.2", "1.51.0")
        data = json.loads(self.run_builder("--list-deps", WITHOUT_COREPACK="1").stdout)
        self.assertEqual(data["dependencies"], {"uv": "1.51.0"})
        self.config.write_text(json.dumps(data))
        self.run_builder("--config", self.config, "--check", WITHOUT_COREPACK="1")

    def test_openssl_preflight_does_not_download_the_bundled_quic_fork(self):
        source = self.root / "node-v22.1.2/deps/openssl/openssl/VERSION.dat"
        write(source, "MAJOR=3\nMINOR=0\nPATCH=15\nBUILD_METADATA=quic\n")
        self.fixture("v22.1.2", "1.51.0")
        self.config.write_text(json.dumps({"dependencies": {"openssl": "3.0.15+quic"}}))
        result = self.run_builder("--config", self.config, "--check")
        self.assertIn("OpenSSL 3.0.15+quic is already bundled", result.stdout)
        self.config.write_text(json.dumps({"dependencies": {"openssl": "3.0.14+quic"}}))
        failure = self.run_builder("--config", self.config, "--check", fail=True)
        self.assertIn("requires from_node", failure.stdout)

    def test_conflicts_stop_before_source_download(self):
        for env in ({"NODE_VERSION": "22.2.3"}, {"OPENSSL_VERSION": "3.5.10"}):
            self.run_builder("--config", self.config, "--check", fail=True, **env)
        for args in [("--list-deps", "--check"), ("--list-deps", "--config", self.config),
                     ("--config", "--check"), ("--config",), ("--config", self.config, "--config", self.config)]:
            self.run_builder(*args, fail=True)
        self.assertFalse(self.data.exists())

    def test_wrong_donor_version_or_broken_checksum_is_not_accepted(self):
        self.spec["version"] = "1.52.9"
        self.config.write_text(json.dumps(self.plan))
        failure = self.run_builder("--config", self.config, "--check", fail=True)
        self.assertIn("bundles uv 1.52.1, expected 1.52.9", failure.stdout)
        write(self.dist / "v24.1.0/node-v24.1.0.tar.gz", "unexpected bytes")
        failure = self.run_builder("--check", "--config", self.config, fail=True)
        self.assertIn("checksum mismatch", failure.stdout)

    @unittest.skipUnless(Path("/etc/alpine-release").exists(), "requires the Alpine build image")
    def test_static_custom_build_is_local_and_cache_is_keyed_by_plan(self):
        self.run_builder("--config", self.config, NODE_VERSION="")
        output = self.data / "output"
        first, = output.glob("node-v22.1.2-linux-*-custom-*.tar.xz")
        self.assertTrue(Path(f"{first}.sha256").is_file())
        self.assertFalse(Path(f"{first}.manifest.json").exists())
        package = output / first.name.removesuffix(".tar.xz")
        record = deps.read_json(package / "DEPENDENCIES.json")
        self.assertEqual(record["runtime"]["uv"], "1.52.1")
        self.assertEqual(record["overrides"]["uv"]["from_node"], "v24.1.0")
        with tarfile.open(first) as tar:
            self.assertEqual(json.load(tar.extractfile(f"{package.name}/DEPENDENCIES.json")), record)
            self.assertIn(f"{package.name}/LICENSE.dependencies", tar.getnames())
        self.run_builder("--check-package-layout", package, "--config", self.config)
        first_bytes = deps.sha256(first)
        self.config.write_text(json.dumps({"dependencies": {"libuv": self.spec}, "node": "22.1.2"}, indent=4))
        cached = self.run_builder(NODE_DEPS_FILE=str(self.config), MIN_WORK_MIB="999999999",
                                  MIN_OUTPUT_MIB="999999999")
        self.assertIn("already built:", cached.stdout)
        self.assertEqual(len(list(output.glob("*.tar.xz"))), 1)
        self.config.write_text(json.dumps({"dependencies": {"uv": "1.51.0"}, "node": "v22.1.2"}))
        self.run_builder("--config", self.config)
        self.assertEqual(len(list(output.glob("*.tar.xz"))), 2)
        self.assertEqual(deps.sha256(first), first_bytes)
        record["runtime"]["uv"] = "1.51.0"
        write(package / "DEPENDENCIES.json", json.dumps(record))
        self.config.write_text(json.dumps(self.plan))
        failure = self.run_builder("--config", self.config, fail=True)
        self.assertIn("custom cache verification failed", failure.stdout)
        self.assertEqual(deps.sha256(first), first_bytes)
        record["runtime"]["uv"] = "1.52.1"
        write(package / "DEPENDENCIES.json", json.dumps(record))
        failure = self.run_builder("--config", self.config, fail=True)
        self.assertIn("does not match the installed custom build", failure.stdout)
        self.assertEqual(deps.sha256(first), first_bytes)


if __name__ == "__main__":
    unittest.main()
