"""The checksum and full-distribution manifest shared by builders and verifiers."""
import hashlib
import json
import lzma
from pathlib import Path
import re
import sys
import tarfile


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def parse_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key: {key}")
            result[key] = value
        return result

    return json.loads(data, object_pairs_hook=unique)


def read_json(path):
    return parse_json(path.read_bytes())


def manifest(name, digest):
    return {
        "distribution": "full", "archive": name, "sha256": digest,
        "npm": True, "npx": True, "licenses": ["LICENSE", "LICENSE.npm", "NOTICE"],
    }


def check_layout(name, archive):
    """Check a current or historical full package without extracting or executing it."""
    prefix = name.removesuffix(".tar.xz") + "/"
    required = {
        "bin/node", "bin/npm", "bin/npx", "LICENSE", "LICENSE.npm", "NOTICE",
        "lib/node_modules/npm/package.json", "lib/node_modules/npm/LICENSE",
        "lib/node_modules/npm/bin/npm-cli.js", "lib/node_modules/npm/bin/npx-cli.js",
    }
    seen = set()
    with tarfile.open(archive, "r|xz") as package:
        for entry in package:
            path = entry.name.removeprefix("./")
            if not path.startswith(prefix):
                continue
            member = path.removeprefix(prefix)
            if member not in required:
                continue
            if member in ("bin/npm", "bin/npx"):
                target = f"../lib/node_modules/npm/bin/{member[4:]}-cli.js"
                valid = entry.issym() and entry.linkname == target
            else:
                valid = entry.isfile() and entry.size > 0
                if member == "bin/node" or member.endswith("-cli.js"):
                    valid = valid and entry.mode & 0o111
            if not valid or member in seen:
                raise ValueError(f"invalid archive member: {path}")
            seen.add(member)
    if required - seen:
        raise ValueError("missing archive members: " + ", ".join(sorted(required - seen)))


def check_sidecar(name, digest, sidecar, path):
    if sidecar == name + ".sha256":
        if path.read_bytes().splitlines() != [f"{digest}  {name}".encode("ascii")]:
            raise ValueError("checksum mismatch")
    elif sidecar == name + ".manifest.json":
        data = read_json(path)
        # A numeric 1 compares equal to True in Python. Require JSON booleans.
        if (not isinstance(data, dict) or data.get("npm") is not True or data.get("npx") is not True
                or any(data.get(k) != v for k, v in manifest(name, digest).items())):
            raise ValueError("invalid distribution manifest")
    else:
        raise ValueError("unexpected sidecar name")


def check_metadata(archive, digest):
    for suffix in (".sha256", ".manifest.json"):
        path = Path(f"{archive}{suffix}")
        check_sidecar(archive.name, digest, path.name, path)


def main(action, name, value, *args):
    if action == "layout" and not args:
        return check_layout(name, Path(value))
    digest = value
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid archive digest")
    if action == "manifest" and not args:
        print(json.dumps(manifest(name, digest), indent=2))
    elif action == "check" and len(args) == 2:
        check_sidecar(name, digest, args[0], Path(args[1]))
    else:
        raise ValueError("expected layout NAME FILE, manifest NAME SHA256 or check NAME SHA256 SIDECAR FILE")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, TypeError, tarfile.TarError, EOFError, lzma.LZMAError) as error:
        sys.exit(f"Metadata check failed: {error}")
