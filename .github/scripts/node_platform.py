"""Validate the builder inputs and preserve the actual static runtime package versions."""
import json
from pathlib import Path
import re
import subprocess
import sys

from node_metadata import read_json

IMAGE_RECORD = Path("/etc/node-static-platform.json")
LICENSES = Path(__file__).resolve().with_name("licenses")
ALPINE = re.compile(r"(3\.[0-9]+(?:\.[0-9]+)?)(?:@sha256:[0-9a-f]{64})?")
MUSL = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)-r[0-9]+")
# Only exact upstream releases inherit these license and attribution records.
NPM_NOTICES = {
    ("eastasianwidth", "0.2.0"): "MIT",
    ("err-code", "2.0.3"): "MIT",
    ("imurmurhash", "0.1.4"): "MIT",
    ("spdx-exceptions", "2.5.0"): "CC-BY-3.0",
    ("spdx-license-ids", "3.0.23"): "CC0-1.0",
}
PACKAGES = ("musl", "musl-dev", "libgcc", "libstdc++", "libstdc++-dev", "gcc")
# Reviewed on both architectures. Never apply a different branch's revision
# to historical archives or to an alternate self-hosted Alpine series.
BUSYBOX_FLOORS = {"3.25": "1.38.0-r13"}
BUSYBOX_PACKAGES = ("busybox", "busybox-binsh", "ssl_client")


def validate_pins(alpine, musl, *, hosted=True):
    match = ALPINE.fullmatch(alpine)
    if not match or (hosted and "@sha256:" not in alpine):
        raise ValueError("expected an Alpine version with a multi-architecture sha256 digest for hosted builds")
    version = MUSL.fullmatch(musl)
    if not version:
        raise ValueError("MUSL_VERSION must be an exact Alpine package version including -rN")
    if not all((LICENSES / f"musl-{version[1]}-{kind}.txt").is_file() for kind in ("COPYRIGHT", "NOTICES")):
        raise ValueError(f"review and add the musl {version[1]} copyright notice before building")
    return match[1]


def dockerfile_pins(path):
    return pins_from_text(path.read_text(), path)


def pins_from_text(text, path="Dockerfile"):
    versions = []
    for name in ("ALPINE_VERSION", "MUSL_VERSION"):
        values = re.findall(rf"^ARG {name}=([^\s]+)$", text, re.M)
        if len(values) != 1:
            raise ValueError(f"expected one {name} default in {path}")
        versions.append(values[0])
    validate_pins(*versions)
    return tuple(versions)


def installed_version(packages, name, *, optional=False):
    versions = [p.removeprefix(name + "-") for p in packages if re.fullmatch(
        re.escape(name) + r"-[0-9][a-zA-Z0-9._+~-]*-r[0-9]+", p)]
    if optional and not versions:
        return None
    if len(versions) != 1:
        raise ValueError(f"expected one installed version of {name}")
    return versions[0]


def platform_record(alpine, musl, release, packages):
    tag = validate_pins(alpine, musl, hosted=False)
    if not re.fullmatch(r"3\.[0-9]+\.[0-9]+", release) or release.split(".")[:len(tag.split("."))] != tag.split("."):
        raise ValueError(f"image tag {tag} does not match Alpine {release}")
    selected = {}
    # Newer Alpine branches split out the static archives.
    optional = ("libgcc-static", "libstdc++-static")
    for name in PACKAGES + optional:
        version = installed_version(packages, name, optional=name in optional)
        if version is not None:
            selected[name] = version
    if selected["musl"] != musl or selected["musl-dev"] != musl:
        raise ValueError("installed musl and musl-dev must match the exact requested revision")
    for name in optional:
        if name in selected and selected[name] != selected[name.removesuffix("-static")]:
            raise ValueError(f"mixed static and runtime revisions for {name}")
    return {"base_image": f"alpine:{alpine}", "alpine": release, "packages": selected}


def check_busybox(release, packages):
    """Check fresh builders only. apk owns the revision ordering."""
    floor = BUSYBOX_FLOORS.get(release.rsplit(".", 1)[0])
    if not floor:
        return
    versions = [installed_version(packages, name) for name in BUSYBOX_PACKAGES]
    if len(set(versions)) != 1:
        raise ValueError("mixed BusyBox subpackage revisions")
    order = subprocess.check_output(["apk", "--no-network", "version", "-t", versions[0], floor], text=True)
    if order.strip() not in ("=", ">"):
        raise ValueError(f"BusyBox {versions[0]} must meet the reviewed minimum {floor}")
    print(f"BusyBox, busybox-binsh and ssl_client: {versions[0]} (minimum {floor})")


def record_image(alpine, musl):
    packages = subprocess.check_output(["apk", "--no-network", "info", "-v"], text=True).splitlines()
    record = platform_record(alpine, musl, Path("/etc/alpine-release").read_text().strip(), packages)
    check_busybox(record["alpine"], packages)
    IMAGE_RECORD.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n")
    IMAGE_RECORD.chmod(0o644)
    print(IMAGE_RECORD.read_text().strip())


def npm_notices(root):
    found = set()
    names = {name for name, _ in NPM_NOTICES}
    for path in (root / "lib/node_modules/npm").rglob("package.json"):
        folder = path.parent
        if folder.parent.name != "node_modules" or folder.name not in names:
            continue
        data = read_json(path)
        name, version = data["name"], data["version"]
        if name != folder.name:
            raise ValueError(f"unexpected package in {folder.name}")
        license_id = NPM_NOTICES.get((name, version))
        if license_id is None:
            print(f"::warning::Review the license of the new {name} version before distribution.", file=sys.stderr)
            continue
        if data.get("license") != license_id:
            raise ValueError(f"license changed for {name} {version}")
        found.add(f"npm-{name}-{version}.txt")
    return found


def notices(record, root):
    musl = record["packages"]["musl"]
    upstream = MUSL.fullmatch(musl)
    if not upstream:
        raise ValueError("invalid recorded musl package")
    files = ["GCC-COPYING.RUNTIME.txt", "GCC-COPYING3.txt",
             f"musl-{upstream[1]}-COPYRIGHT.txt", f"musl-{upstream[1]}-NOTICES.txt"]
    files.extend(sorted(npm_notices(root)))
    return {name: (LICENSES / name).read_bytes() for name in files}


def write_runtime(root):
    record = read_json(IMAGE_RECORD)
    (root / "platform.json").write_bytes(IMAGE_RECORD.read_bytes())
    directory = root / "licenses"
    directory.mkdir()
    for name, data in notices(record, root).items():
        (directory / name).write_bytes(data)


def check_runtime(root, expected):
    path = root / "platform.json"
    if not path.is_file() or path.is_symlink() or read_json(path) != expected:
        raise ValueError("missing or inconsistent build platform")
    reviewed = notices(expected, root)
    if any(path.name not in reviewed for path in (root / "licenses").glob("npm-*.txt")):
        raise ValueError("unexpected npm notice for the installed versions")
    for name, data in reviewed.items():
        path = root / "licenses" / name
        if path.parent.is_symlink() or path.is_symlink() or not data or path.read_bytes() != data:
            raise ValueError(f"incorrect runtime notice: {name}")


def main(args):
    match args:
        case ["image", alpine, musl]:
            record_image(alpine, musl)
        case ["package", root]:
            write_runtime(Path(root))
        case ["check", root]:
            check_runtime(Path(root), read_json(IMAGE_RECORD))
        case ["pins", path, alpine, musl]:
            default, revision = dockerfile_pins(Path(path))
            validate_pins(alpine or default, musl or revision)
            print(alpine or default, musl or revision)
        case ["verify", root, alpine, musl]:
            validate_pins(alpine, musl)
            record = read_json(Path(root) / "platform.json")
            if record["base_image"] != f"alpine:{alpine}" or record["packages"]["musl"] != musl:
                raise ValueError("packaged platform differs from the requested pins")
        case _:
            raise ValueError("expected pins, image, package or verify")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Build platform error: {exc}")
