"""Fetch exact dependencies from fixed upstream locations. Never run package install hooks."""
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from node_metadata import sha256


REGISTRY = {"acorn", "acorn-walk", "amaro", "cjs_module_lexer", "corepack", "npm", "postject"}
POSTJECT = Path("test/fixtures/postject-copy/node_modules/postject")

# A release asset has an API digest. A tag snapshot has no such property,
# so those downloads require an independent SHA-256 from the config.
ASSETS = {
    "ada": ("ada-url/ada", "singleheader.zip"),
    "ares": ("c-ares/c-ares", "c-ares-{}.tar.gz"),
    "icu": ("unicode-org/icu", "icu4c-{}-sources.tgz"),
    "libffi": ("libffi/libffi", "libffi-{}.tar.gz"),
    "merve": ("nodejs/merve", "singleheader.zip"),
    "nghttp2": ("nghttp2/nghttp2", "nghttp2-{}.tar.xz"),
    "nghttp3": ("ngtcp2/nghttp3", "nghttp3-{}.tar.xz"),
    "ngtcp2": ("ngtcp2/ngtcp2", "ngtcp2-{}.tar.xz"),
    "perfetto": ("google/perfetto", "perfetto-cpp-sdk-src.zip"),
    "simdjson": ("simdjson/simdjson", "singleheader.zip"),
    "simdutf": ("simdutf/simdutf", "singleheader.zip"),
    "zstd": ("meta/zstd", "zstd-{}.tar.gz"),
}
TAG_URLS = {
    "uv": "https://dist.libuv.org/dist/v{0}/libuv-v{0}.tar.gz",
    "brotli": "https://codeload.github.com/google/brotli/tar.gz/refs/tags/v{}",
    "histogram": "https://codeload.github.com/HdrHistogram/HdrHistogram_c/tar.gz/refs/tags/{}",
    "lief": "https://codeload.github.com/lief-project/LIEF/tar.gz/refs/tags/{}",
    "llhttp": "https://codeload.github.com/nodejs/llhttp/tar.gz/refs/tags/release/v{}",
    "nbytes": "https://codeload.github.com/nodejs/nbytes/tar.gz/refs/tags/v{}",
    "uvwasi": "https://codeload.github.com/nodejs/uvwasi/tar.gz/refs/tags/v{}",
}
# Keep Node's GYP/architecture files. Replace whole library subtrees,
# including deleted upstream files, rather than overlaying a stale version.
TREES = {
    "ares": ("include", "src"), "brotli": ("c",), "histogram": ("include", "src"),
    "icu": ("source",), "libffi": ("include", "src", "configure.ac"),
    "lief": ("src", "include", "third-party", "config", "CMakeLists.txt", "README.md"),
    "llhttp": ("include", "src"), "nbytes": ("include", "src"),
    "nghttp2": ("lib",), "nghttp3": ("lib",), "ngtcp2": ("lib", "crypto"),
    "uv": ("include", "src"), "uvwasi": ("include", "src"), "zstd": ("lib",),
}


def fetch(url, path):
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                    "--proto", "=https", "--proto-redir", "=https", "--retry", "2",
                    "--connect-timeout", "30", "--max-time", "600", "--output", path, url],
                   check=True)


def extract(archive, dest, selected=None):
    # Only regular files/directories. Do not materialize archive links or devices.
    def safe(member, directory):
        parts = Path(member.name).parts
        if selected and len(parts) > 1 and parts[1] not in selected and not parts[1].startswith(("LICENSE", "COPYING")):
            return None
        if not (member.isdir() or member.isfile()):
            raise ValueError(f"unsupported dependency archive member: {member.name}")
        return tarfile.data_filter(member, directory)
    try:
        with tarfile.open(archive) as package:
            package.extractall(dest, filter=safe)
    except (tarfile.TarError, EOFError) as exc:
        raise ValueError("invalid dependency archive") from exc
    children = list(dest.iterdir())
    if len(children) != 1 or not children[0].is_dir():
        raise ValueError("expected one top-level source directory")
    return children[0]


def install_registry(root, name, target, version, checksum, temp):
    package = name.replace("_", "-")
    url = f"https://registry.npmjs.org/{package}"
    tarball = f"{url}/-/{package}-{version}.tgz"
    archive = temp / "package.tgz"
    fetch(f"{url}/{version}", temp / "metadata")
    meta = json.loads((temp / "metadata").read_bytes())
    if meta["name"] != package or meta["version"] != version or meta["dist"]["tarball"] != tarball:
        raise ValueError(f"{package}: unexpected registry metadata")
    fetch(tarball, archive)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha512").digest()
    if "sha512-" + base64.b64encode(digest).decode() != meta["dist"]["integrity"]:
        raise ValueError(f"{package}: npm integrity check failed")
    actual = sha256(archive)
    if checksum and checksum != actual:
        raise ValueError(f"{package}: SHA-256 mismatch")
    folder = extract(archive, temp / "source")
    info = json.loads((folder / "package.json").read_bytes())
    if info["name"] != package or info["version"] != version:
        raise ValueError(f"unexpected package in {tarball}")
    required = {
        "npm": ["LICENSE", "bin/npm-cli.js", "bin/npx-cli.js", "node_modules"],
        "postject": ["LICENSE", "dist/postject-api.h"],
        "corepack": ["dist/corepack.js"], "acorn": ["dist/acorn.js"], "acorn-walk": ["dist/walk.js"],
        "amaro": ["dist/index.js"], "cjs_module_lexer": ["lexer.js", "dist/lexer.js"],
    }
    for path in required[name]:
        if not (folder / path).exists():
            raise ValueError(f"{package}: missing {path}")
    if name == "postject":
        shutil.copy2(folder / "dist/postject-api.h", target)
        shutil.copy2(folder / "LICENSE", target)
        target = root / POSTJECT
    shutil.rmtree(target)
    if name == "cjs_module_lexer":
        target.mkdir()
        folder.rename(target / "src")
        for file in ("lexer.js", "LICENSE"):
            shutil.copy2(target / "src" / file, target)
        shutil.copytree(target / "src/dist", target / "dist")
    else:
        folder.rename(target)
    if name in ("acorn", "amaro", "cjs_module_lexer"):
        header = root / f"src/{name}_version.h"
        text, count = re.subn(rf'(#define {name.upper()}_VERSION )"[^"]+"', rf'\1"{version}"', header.read_text())
        if count != 1:
            raise ValueError(f"cannot update {header}")
        header.write_text(text)
    return {"source": tarball, "sha256": actual, "integrity": meta["dist"]["integrity"]}


def github_source(name, version, checksum, temp):
    repo, pattern = ASSETS[name]
    tag = "v" + version
    filename = pattern.format(version)
    if name == "icu":
        tag = "release-" + version
        if int(version.split(".")[0]) < 78:
            tag = tag.replace(".", "-")
            filename = "icu4c-" + version.replace(".", "_") + "-src.tgz"
    url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
    if not checksum:
        fetch(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", temp / "release")
        release = json.loads((temp / "release").read_bytes())
        matches = [a.get("digest") or "" for a in release["assets"]
                   if a["name"] == filename and a["state"] == "uploaded"]
        if release["tag_name"] != tag or len(matches) != 1 or not re.fullmatch("sha256:[a-f0-9]{64}", matches[0]):
            raise ValueError(f"{name}: missing upstream digest; specify sha256 or from_node")
        checksum = matches[0][7:]
    return url, checksum


def sqlite_source(version, checksum, temp):
    # sqlite.org publishes the SHA3-256 of the current amalgamation.
    base = "https://www.sqlite.org"
    fetch(f"{base}/download.html", temp / "download")
    rows = (temp / "download").read_text().splitlines()
    for line in rows:
        match = re.fullmatch(r"PRODUCT,([^,]+),(\d{4}/sqlite-amalgamation-\d+\.zip),\d+,([0-9a-f]{64})", line)
        if match and match[1] == version:
            return f"{base}/{match[2]}", match[3]
    if not checksum:
        raise ValueError(f"sqlite {version}: historical versions require sha256 or from_node")
    fetch(f"{base}/chronology.html", temp / "history")
    for row in (temp / "history").read_text().split("</tr>"):
        year = re.search(r">(\d{4})-\d\d-\d\d</a>", row)
        code = re.search(r"data-sortkey='([0-9]{7})'", row)
        if year and code and f">{version}<" in row:
            return f"{base}/{year[1]}/sqlite-amalgamation-{code[1]}.zip", None
    raise ValueError(f"no SQLite release for {version}")


def install_zip(name, version, archive, target):
    # Extract only the exact source files consumed by the existing build.
    with zipfile.ZipFile(archive) as bundle:
        if name == "sqlite":
            files = ["sqlite3.c", "sqlite3.h", "sqlite3ext.h"]
        elif name == "perfetto":
            files = ["perfetto.cc", "perfetto.h", "LICENSE"]
        else:
            files = [name + ".cpp", name + ".h"]
            if name in ("ada", "merve"):
                files.append(name + "_c.h")
        for file in files:
            members = [p for p in bundle.namelist() if Path(p).name == file]
            if len(members) != 1:
                raise ValueError(f"{name}: expected a single {file}")
            dest = target / "sdk" if name == "perfetto" and file != "LICENSE" else target
            (dest / file).write_bytes(bundle.read(members[0]))
        if name == "perfetto":
            embedded = re.search(r'^#define PERFETTO_VERSION_STRING\(\) "v([0-9.]+)(?:-[^"]+)?"',
                                 (target / "sdk/perfetto.cc").read_text(), re.M)
            if not embedded or embedded[1] != version:
                raise ValueError(f"perfetto: SDK does not match version {version}")
            (target / "VERSION").write_text(version + "\n")


def install_tree(name, version, archive, target, temp):
    paths = TREES[name]
    source = extract(archive, temp / "source", paths)
    if name == "lief":
        # The helper in the verified Node tree derives version.h from CMakeLists.txt.
        prepared = temp / "LIEF"
        script = target.parents[1] / "tools/prepare_lief.py"
        subprocess.run([sys.executable, "-I", "-B", script, "--source-dir", source, "--lief-dir", prepared],
                       check=True, env={"TMPDIR": str(temp)}, stdout=subprocess.DEVNULL)
        # Node 24's older helper omits generated mbedTLS inputs needed by LIEF 1.
        if version.startswith("1.") and not (prepared / "third-party/mbedtls/tf-psa-crypto/core").is_dir():
            raise ValueError(f"lief {version}: incomplete mbedTLS sources. Use from_node for this Node release")
        for rule in target.glob("*.gyp"):
            shutil.copy2(rule, prepared)
        shutil.rmtree(target)
        prepared.rename(target)
        return
    if name == "nghttp2":
        shutil.copy2(target / "lib/includes/config.h", source / "lib/includes/config.h")
    for path in paths:
        if (target / path).is_dir():
            shutil.rmtree(target / path)
        (source / path).replace(target / path)
    for file in source.iterdir():
        if file.is_file() and file.name.startswith(("LICENSE", "COPYING")):
            dest = target.parent / f"LICENSE_{name}" if name in ("ngtcp2", "nghttp3") else target / file.name
            shutil.copy2(file, dest)
    if name == "libffi":
        major, minor, patch = map(int, version.split("."))
        script = target / "generate-headers.py"
        text = re.sub(r"^LIBFFI_VERSION = .*", f"LIBFFI_VERSION = '{version}'", script.read_text(), flags=re.M)
        text = re.sub(r"^LIBFFI_VERSION_NUMBER = .*", f"LIBFFI_VERSION_NUMBER = '{major}{minor:02}{patch:02}'",
                      text, flags=re.M)
        script.write_text(text)


def install_native(name, target, version, checksum, temp):
    sha3 = None
    if name in ASSETS:
        url, checksum = github_source(name, version, checksum, temp)
    elif name in TAG_URLS:
        url = TAG_URLS[name].format(version)
        if not checksum:
            raise ValueError(f"{name} {version}: provide from_node or the sha256 of {url}")
    elif name == "sqlite":
        url, sha3 = sqlite_source(version, checksum, temp)
    else:
        raise ValueError(f"{name} {version}: specify from_node with a Node release carrying this version")
    archive = temp / "archive"
    fetch(url, archive)
    actual = sha256(archive)
    if checksum and checksum != actual:
        raise ValueError(f"{name}: SHA-256 mismatch")
    if sha3:
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha3_256").hexdigest() != sha3:
                raise ValueError("sqlite: SHA3-256 mismatch")
    if url.endswith(".zip"):
        try:
            install_zip(name, version, archive, target)
        except zipfile.BadZipFile as exc:
            raise ValueError(f"{name}: invalid zip archive") from exc
    else:
        install_tree(name, version, archive, target, temp)
    return {"source": url, "sha256": actual}


def install(root, name, target, spec):
    version = spec["version"]
    print(f"Resolving {name} {version}", file=sys.stderr)
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        if name in REGISTRY:
            return install_registry(root, name, target, version, spec.get("sha256"), Path(tmp))
        return install_native(name, target, version, spec.get("sha256"), Path(tmp))
