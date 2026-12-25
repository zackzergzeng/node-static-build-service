"""Summarize public advisory data and emit a read-only status for release health."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sys

import advisory_alpine as alpine
import advisory_node as node
import advisory_npm as npm
import dependency_health
import dependency_triage as triage
from advisory_common import maintained, problem
from node_metadata import parse_json, read_json
from node_release_inventory import REPOSITORY
from platform_security import READ_ERRORS

ACTIONS = {
    "builder": "Refresh the builder image. Check whether the build process was affected.",
    "build-tool": "Review historical build use. A tool match alone does not imply exposure in Node.",
    "static": "Check the source package and both architectures. If affected, review a rebuild and redeploy.",
    "node": "Review upstream scope and deploy a fixed Node release on this major line.",
    "embedded": "Check the recorded runtime against Node notices. Updating host libraries cannot replace it.",
    "npm": "Check the installed path and advisory conditions. Prefer an upstream Node release with the fix.",
    "unknown": "Repeat the check or inspect the missing evidence manually. Keep open reviews pending.",
    "retired": "Verify and migrate to the recorded replacement.",
}


class Deadline(Exception):
    pass


def bounded(label, run):
    """A stalled source must leave time for the other checks and the report."""
    def stop(*_):
        raise Deadline

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(180)
    try:
        return run()
    except Deadline:
        reason = "timeout"
    except Exception as error:
        # Deliberately isolate each advisory reader, never the signature audit.
        reason = problem(error)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    return {"packages": [], "errors": [f"{label} check ({reason})"]}


def inventory(raw, now):
    data = parse_json(raw)
    if data["schema"] != 1 or data["repository"].casefold() != REPOSITORY or not data["packages"]:
        raise ValueError("unexpected component inventory")
    generated = datetime.fromisoformat(data["generated_at"])
    if not -timedelta(minutes=5) <= now - generated < dependency_health.MAX_AGE:
        raise ValueError("expired or future component inventory")
    found = {(p["tag"], p["arch"]) for p in data["packages"]}
    if len(found) != len(data["packages"]) or found != {(t, a) for t, _ in found for a in alpine.MACHINES}:
        raise ValueError("incomplete architecture pair")
    return data, generated + dependency_health.MAX_AGE


def current_builders(directory):
    snapshots, errors = [], []
    for arch in alpine.MACHINES:
        try:
            target = alpine.builder(arch, read_json(directory / f"{arch}.json"))
            alpine.packages(target)
            snapshots.append(target)
        except READ_ERRORS as error:
            errors.append(f"Current {arch} builder ({problem(error)})")
    return snapshots, errors


def review(raw, directory, now):
    data, expires = inventory(raw, now)
    snapshots, errors = current_builders(directory)
    sources = {
        "alpine": bounded("Alpine", lambda: alpine.review(data, snapshots)),
        "node": bounded("Node", lambda: node.review(data)),
        "npm": bounded("npm", lambda: npm.review(data)),
    }
    sources["alpine"]["errors"].extend(errors)
    for name, source in sources.items():
        source["counts"] = dict(Counter(p["status"] for p in source["packages"]))
        for row in source["packages"]:
            if row["status"] == "review":
                row["action"] = row.get("scope", name)
            elif row["status"] in ("unknown", "no-versioned-record") or "unversioned" in row:
                row["action"] = "unknown"
            else:
                row["action"] = None

    fields = ("tag", "arch", "source", "revision", "release_id", "status", "replacement",
              "archive_sha256", "binary_sha256", "evidence")
    report = {"schema": 1, "repository": data["repository"], "generated_at": now.isoformat(),
              "valid_until": expires.isoformat(), "components_sha256": hashlib.sha256(raw).hexdigest(),
              "packages": [{k: p[k] for k in fields} for p in data["packages"]],
              "maintained": len(maintained(data)), "builders": snapshots,
              "sources": sources, "actions": ACTIONS}
    report["triage"] = triage.classify(report, now.date())
    return report


def code(value):
    # Treat values from packages, advisories or upstream notices as data.
    return "`" + re.sub(r"[^a-zA-Z0-9./:_@ +~,()-]", "?", str(value))[:120] + "`"


def decision_summary(result):
    if "error" in result:
        return ["### Linux assessment unavailable", result["error"] + ". Keep open reviews pending.", ""]
    counts = result["counts"]
    lines = ["### Linux assessment", "",
             " · ".join(f"{name} {counts.get(name, 0)}" for name in (*triage.DECISIONS, "review")),
             "Counts group each advisory by scope, package and installed version. Raw matches remain below.", ""]
    for scope in triage.SCOPES:
        rows = [f for f in result["findings"] if f["scope"] == scope]
        if rows:
            lines.append(f"- **{scope}** {len(rows)} matches. {ACTIONS[scope]}")
    tar = [f for f in result["findings"] if f["scope"] == "npm" and f["package"] == "tar"]
    if tar:
        versions = ", ".join(code(v) for v in sorted({f["version"] for f in tar}))
        lines.append(f"- **Prioritize npm tar** {versions} ({len(tar)} matches). "
                     "Check archive handling and the dependency in each upstream Node distribution.")
    reviewed = [f for f in result["findings"] if "review" in f]
    reviewed.sort(key=lambda f: f["decision"] != "confirmed")
    for item in reviewed[:30]:
        rule = item["review"]
        state = "review again (" + item["invalidated"] + ")" if "invalidated" in item else item["decision"]
        lines.append(f"- **{state}** {code(item['scope'])} {code(item['package'] + '@' + item['version'])} "
                     f"{code(item['advisory'])} · expires {rule['expires']} UTC · {code(rule['reason'])}")
    if len(reviewed) > 30:
        lines.append("See the report for the remaining assessments.")
    if result["unmatched"]:
        lines.append(f"- {len(result['unmatched'])} review records did not match this snapshot. "
                     "Check source coverage and remove obsolete decisions through review.")
    return lines + [""]


def summary(report):
    sources = report["sources"]
    lines = ["## Dependency review", "",
             "Review leads only. Check the installed path, affected component and upstream conditions.",
             f"Verified {len(report['packages'])} packages, reviewed {report['maintained']}. "
             f"Refresh by {code(report['valid_until'])}.",
             "Use the dependency-review artifact for full ranges, fixes, paths and evidence.", "",
             *decision_summary(report["triage"]),
             "| Source | Review | Unknown | Other results |", "| --- | ---: | ---: | --- |"]
    for name, source in sources.items():
        counts = source["counts"]
        other = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()) if k not in ("review", "unknown"))
        lines.append(f"| {name} | {counts.get('review', 0)} | {counts.get('unknown', 0)} | {other or '—'} |")
    lines += ["", "Counts refer to Alpine package records, Node architecture packages and distinct npm versions.",
              "Missing records or ranges require manual review. A source failure can leave a row count at zero.", ""]
    for name, source in sources.items():
        for message in source["errors"][:12]:
            lines.append(f"- **Incomplete {name} data** {code(message)}")
    for post in sources["node"].get("unindexed_notices", []):
        url = post["url"]
        slug = url.removeprefix(node.BLOG)
        if url.startswith(node.BLOG) and re.fullmatch("[a-z0-9-]{1,128}", slug):
            lines.append(f"- **Missing structured ranges** [{slug}]({url})")
    for p in report["packages"]:
        if p["status"] not in ("active", "unregistered"):
            replacement = f" → {code(p['replacement'])}" if p["replacement"] else ""
            lines.append(f"- {code(p['tag'])} {code(p['arch'])} {code(p['status'])}{replacement}")

    lines += ["", "### Node and embedded libraries", "",
              "Check against [Node notices](https://nodejs.org/en/blog/vulnerability). "
              "A dash means missing runtime evidence. A newer same-major security release warrants review.",
              "", "| Package | Arch | Security release | OpenSSL | SQLite | libuv | V8 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for p in sources["node"]["packages"]:
        label = code(p["tag"]) + (" **review**" if p["status"] == "review" else "")
        values = [p["arch"], p["latest_security"], *(p["manual_review"][k] for k in node.EMBEDDED)]
        lines.append(f"| {label} | " + " | ".join(code(v) if v else "—" for v in values) + " |")
    lines += ["", "### Alpine", "",
              "Check the source package against the installed subpackage. Builder records describe today's image.",
              "The following lists show up to 30 matches per source."]
    unversioned = sum("unversioned" in p for p in sources["alpine"]["packages"])
    if unversioned:
        lines.append(f"SecDB also lists unversioned entries for {unversioned} records. Review them manually.")
    for p in [p for p in sources["alpine"]["packages"] if p["status"] == "review"][:30]:
        fixed = ", ".join(f["fixed"] for f in p["fixes"])
        lines.append(f"- {code(p['tag'])} {code(p['arch'])} {code(p['scope'])} {code(p['package'])} "
                     f"{code(p['installed'])} → {code(fixed)} via {code(p['origin'])} ({code(p['mapping'])})")

    lines += ["", "### Installed npm packages", "",
              "Range matches can span several paths. A GHSA and its CVE are counted together."]
    for p in [p for p in sources["npm"]["packages"] if p["status"] == "review"][:30]:
        by_tag = defaultdict(set)
        for loc in p["locations"]:
            by_tag[loc["tag"]].add(loc["arch"])
        targets = ", ".join(code(tag + " " + "/".join(sorted(arches))) for tag, arches in sorted(by_tag.items()))
        lines.append(f"- {code(p['name'] + '@' + p['version'])} on {targets} "
                     f"({len(p['advisories'])} advisories, {len(p['uncertain'])} unclear ranges)")
    lines += ["", "### Next steps", ""]
    lines.extend(f"- **{name}** {action}" for name, action in ACTIONS.items())
    return "\n".join(lines) + "\n"


def main(components, builders):
    now = datetime.now(timezone.utc)
    report = review(components.read_bytes(), builders, now)
    text = summary(report)
    with components.with_name("dependency-review.json").open("x", encoding="utf-8") as output:
        json.dump(report, output, sort_keys=True, indent=2, allow_nan=False)
        output.write("\n")
    if path := os.getenv("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as output:
            for key, value in dependency_health.signal(report).items():
                print(f"{key}={value}", file=output)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as output:
            output.write(text)
    else:
        print(text)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
