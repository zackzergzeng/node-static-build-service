"""Review Alpine source-package fixes. A source match needs subpackage review."""
from collections import defaultdict
import re
import subprocess
import tarfile
import zlib

from advisory_common import maintained, problem
from node_metadata import parse_json
from node_platform import dockerfile_pins, platform_record
from platform_security import DOCKERFILE, READ_ERRORS, apk_records, fetch

MACHINES = {"arm64": "aarch64", "x64": "x86_64"}
NAME = r"[a-zA-Z0-9][a-zA-Z0-9+._-]*"
UPSTREAM = r"[0-9][a-zA-Z0-9._+~]*"
VERSION = UPSTREAM + r"(?:-r[0-9]+)?"
STATIC = {"musl", "musl-dev", "libgcc", "libgcc-static", "libstdc++", "libstdc++-static"}


def compare_versions(pairs):
    """Let the pinned apk-tools order revisions, prereleases and vendor suffixes."""
    ordered = sorted(pairs)
    if not ordered:
        return {}
    if len(ordered) > 10000 or any(not re.fullmatch(VERSION, v) or len(v) > 100
                                   for pair in ordered for v in pair):
        raise ValueError("invalid APK comparisons")
    image, _ = dockerfile_pins(DOCKERFILE)
    # Only data on stdin, no host mounts, credentials or network in the container.
    cmd = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
           "--entrypoint", "/bin/sh", "alpine:" + image, "-ec",
           'while read -r a b; do apk version -t "$a" "$b" || echo "?"; done']
    output = subprocess.check_output(cmd, text=True, timeout=120,
                                     input="".join(f"{a} {b}\n" for a, b in ordered))
    return dict(zip(ordered, output.splitlines(), strict=True))


def series(image):
    return ".".join(image.partition("@")[0].split(".")[:2])


def builder(arch, installed):
    """Validate an optional fresh image snapshot separately from historical data."""
    image, musl = dockerfile_pins(DOCKERFILE)
    record = platform_record(image, musl, installed["alpine"], installed["apks"])
    if installed["arch"] != MACHINES[arch] or installed["image"] != record["base_image"]:
        raise ValueError("unexpected builder snapshot")
    return {"tag": "builder", "arch": arch, "alpine": series(image), "builder": installed}


def packages(target):
    if target["builder"] is None:
        # Early releases have only a registered musl revision.
        return {"musl": target["static"]["musl"]}
    result = {}
    for apk in target["builder"]["apks"]:
        match = re.fullmatch(f"({NAME})-({UPSTREAM}-r[0-9]+)", apk)
        if not match or match[1] in result:
            raise ValueError("invalid installed APK record")
        result[match[1]] = match[2]
    if not result:
        raise ValueError("empty APK list")
    return result


def origins(raw, arch, wanted):
    rows = defaultdict(set)
    for record in apk_records(raw):
        if not record.strip():
            continue
        fields = {}
        for line in record.splitlines():
            key, _, value = line.partition(":")
            if key in ("P", "V", "A", "o"):
                if key in fields:
                    raise ValueError("ambiguous index fields")
                fields[key] = value
        if fields["P"] not in wanted:
            continue
        if (fields["A"] != MACHINES[arch] or not re.fullmatch(NAME, fields["o"]) or
                not re.fullmatch(VERSION, fields["V"])):
            raise ValueError("invalid APK index target")
        rows[fields["P"]].add((fields["o"], fields["V"]))
    return rows


def security_db(raw, branch, repo, arch):
    data = parse_json(raw)
    if (data["distroversion"] != f"v{branch}" or data["reponame"] != repo or
            MACHINES[arch] not in data["archs"] or not data["packages"]):
        raise ValueError("wrong security database")
    result = {}
    for entry in data["packages"]:
        pkg = entry["pkg"]
        if pkg["name"] in result or not isinstance(pkg["secfixes"], dict):
            raise ValueError("ambiguous security data")
        result[pkg["name"]] = pkg["secfixes"]
    if repo == "main" and not result.get("musl"):
        raise ValueError("missing musl security data")
    return result


def fix_ids(notes):
    if not isinstance(notes, list) or not notes or not all(isinstance(n, str) and n.strip() for n in notes):
        raise ValueError("invalid security record")
    return sorted({identifier for note in notes for identifier in
                   re.findall(r"\b(?:CVE-[0-9]{4}-[0-9]+|GHSA-[a-z0-9-]+|ALPINE-[0-9]+)\b", note)})


def lookup(indexes, name, version):
    found = {(repo, origin, available) for repo, index in indexes.items()
             for origin, available in index.get(name, ())}
    exact = [row for row in found if row[2] == version]
    if len(exact) == 1:
        return (*exact[0], "exact")
    if len(found) == 1:
        # Only a hint when a historical APK revision has left the index.
        return (*next(iter(found)), "current-index")
    raise ValueError("missing or ambiguous source package")


def check(row, fixes, results):
    row["fixes"] = []
    # SecDB's special key '0' is not a version with an available fix.
    if "0" in fixes:
        row["unversioned"] = fix_ids(fixes["0"])
    for fixed, notes in fixes.items():
        if fixed == "0":
            continue
        ids = fix_ids(notes)
        installed = results.get((row["installed"], fixed))
        candidate = results.get((row["available"], fixed))
        if installed not in ("<", "=", ">") or candidate not in ("<", "=", ">"):
            raise ValueError("unknown APK ordering")
        if installed == "<":
            row["fixes"].append({"fixed": fixed, "ids": ids, "in_index": candidate != "<"})
    if row["fixes"]:
        return "review"
    if row["mapping"] != "exact":
        return "unknown"
    if not fixes or set(fixes) == {"0"}:
        return "no-versioned-record"
    return "no-newer-fix"


def review(inventory, builders=()):
    """Keep each architecture independent. Unavailable feeds never imply safety."""
    targets = maintained(inventory) + list(builders)
    groups = defaultdict(list)
    rows, pending, pairs = [], [], set()
    errors, cache = set(), {}

    def read(url):
        if url not in cache:
            try:
                cache[url] = fetch(url)
            except READ_ERRORS as error:
                cache[url] = error
        if isinstance(cache[url], Exception):
            raise cache[url]
        return cache[url]

    for target in targets:
        branch, arch = target["alpine"], target["arch"]
        if not re.fullmatch(r"3\.[0-9]+", branch) or arch not in MACHINES:
            raise ValueError("invalid Alpine target")
        try:
            groups[branch, arch].append((target, packages(target)))
        except READ_ERRORS:
            errors.add(f"{target['tag']} {arch} has invalid APK metadata")

    for (branch, arch), items in sorted(groups.items()):
        wanted = {name for _, named in items for name in named}
        repos = ("main", "community") if any(t["builder"] for t, _ in items) else ("main",)
        indexes, databases = {}, {}
        for repo in repos:
            base = f"https://dl-cdn.alpinelinux.org/alpine/v{branch}/{repo}/{MACHINES[arch]}"
            url = f"https://secdb.alpinelinux.org/v{branch}/{repo}.json"
            try:
                indexes[repo] = origins(read(base + "/APKINDEX.tar.gz"), arch, wanted)
            except (*READ_ERRORS, tarfile.TarError, EOFError, zlib.error) as error:
                errors.add(f"APK index for {branch} {repo} {arch} ({problem(error)})")
            try:
                databases[repo] = security_db(read(url), branch, repo, arch)
            except READ_ERRORS as error:
                errors.add(f"SecDB for {branch} {repo} {arch} ({problem(error)})")

        for target, named in items:
            for name, version in sorted(named.items()):
                scope = "static" if name in STATIC else "build-tool"
                row = {"tag": target["tag"], "arch": arch, "alpine": branch, "package": name,
                       "scope": "builder" if target["tag"] == "builder" else scope,
                       "installed": version, "status": "unknown"}
                rows.append(row)
                try:
                    repo, origin, available, basis = lookup(indexes, name, version)
                    row.update(repository=repo, origin=origin, available=available, mapping=basis,
                               url=f"https://secdb.alpinelinux.org/v{branch}/{repo}.json")
                    fixes = databases[repo].get(origin, {})
                    for fixed in fixes:
                        if fixed != "0" and re.fullmatch(VERSION, fixed):
                            pairs.update(((version, fixed), (available, fixed)))
                    pending.append((row, fixes))
                except READ_ERRORS:
                    continue
    try:
        results = compare_versions(pairs)
    except (*READ_ERRORS, subprocess.SubprocessError) as error:
        results = {}
        errors.add(f"APK version comparison ({problem(error)})")
    for row, fixes in pending:
        try:
            row["status"] = check(row, fixes, results)
        except READ_ERRORS:
            row["status"] = "unknown"
    return {"packages": rows, "errors": sorted(errors)}
