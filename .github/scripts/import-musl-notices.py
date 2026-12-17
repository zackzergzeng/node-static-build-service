"""Import the notice for a reviewed musl release from an Alpine-verified source tarball."""
import argparse
import hashlib
from pathlib import Path
import re
import tarfile

from node_platform import LICENSES


def collect(source, version, sha512):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("expected a musl upstream version")
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha512").hexdigest() != sha512:
            raise ValueError("source differs from the reviewed Alpine APKBUILD SHA-512")
        stream.seek(0)
        prefix = f"musl-{version}/"
        notices = {}
        with tarfile.open(fileobj=stream, mode="r:gz") as archive:
            copyright_text = archive.extractfile(prefix + "COPYRIGHT").read()
            for member in archive:
                if not member.isfile() or not member.name.startswith(prefix + "src/"):
                    continue
                data = archive.extractfile(member).read()
                for block in re.findall(rb"/\*.*?\*/", data, re.S):
                    if re.search(rb"copyright|SPDX-License-Identifier|permission to use|redistribution and use",
                                 block, re.I):
                        notices.setdefault(block, member.name.removeprefix(prefix))
    if not notices or b"Permission is hereby granted" not in copyright_text:
        raise ValueError("review the new source layout and licensing")
    parts = [f"musl {version} source notices (including files that may be unused)",
             f"Source https://musl.libc.org/releases/musl-{version}.tar.gz", f"SHA-512 {sha512}"]
    for block, name in notices.items():
        parts.extend(["", name, "\n".join(line.rstrip() for line in block.decode().splitlines())])
    return copyright_text, "\n".join(parts) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("version")
    parser.add_argument("sha512")
    args = parser.parse_args()
    copyright_file, headers = collect(args.source, args.version, args.sha512)
    (LICENSES / f"musl-{args.version}-COPYRIGHT.txt").write_bytes(copyright_file)
    (LICENSES / f"musl-{args.version}-NOTICES.txt").write_text(headers)
    print("Review the generated notices and new upstream license terms before committing.")
