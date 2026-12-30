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

REMINDER_DAYS = 7

ACTIONS = {
    "builder": "Check the builder and review platform updates with the next Node release.",
    "build-tool": "Review historical build use. A tool match alone does not imply exposure in Node.",
    "static": "Review the static package on both architectures before the next Node release.",
    "node": "Review upstream scope and deploy a fixed Node release on this major line.",
    "embedded": "Check the recorded runtime against Node notices. Updating host libraries cannot replace it.",
    "npm": "Check installed paths and follow the versions shipped with the official Node release.",
    "unknown": "Repeat the check or inspect the missing evidence manually. Keep open reviews pending.",
    "retired": "Verify and migrate to the recorded replacement.",
}

GUIDANCE = {
    "confirmed": "Act on the confirmed Linux impact. Check Release health.",
    "upstream": "Follow official Node releases. Keep npm and its bundled dependencies aligned.",
    "platform": "Review the builder and static libraries with the next Node release.",
    "historical": "Inspect the original build. Compare with fresh builders separately.",
    "not-applicable": "Recheck if evidence changes or the decision expires.",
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


def due_soon_or_expired(finding):
    return "review_days_left" in finding and finding["review_days_left"] <= REMINDER_DAYS


def due_reviews(result):
    return sorted(filter(due_soon_or_expired, result["findings"]), key=lambda f: f["review_days_left"])


def deadline_notice(due):
    expired = sum(f["review_days_left"] <= 0 for f in due)
    return (f"Dependency assessments due within {REMINDER_DAYS} UTC days ({len(due) - expired}) "
            f"or expired ({expired}). Recheck the evidence before renewing decisions.")


def days_left(days):
    if days == 0:
        return "expired today"
    unit = "day" if abs(days) == 1 else "days"
    return f"{abs(days)} {unit} " + ("left" if days > 0 else "overdue")


def expiry_label(item):
    left = f" ({days_left(item['review_days_left'])})" if "review_days_left" in item else ""
    return f"{item['review']['expires']} UTC{left}"


def decision_summary(result):
    if "error" in result:
        return ["### Linux assessment unavailable", result["error"] + ". Keep open reviews pending.", ""]
    counts = result["counts"]
    lines = ["### Linux assessment", "",
             " · ".join(f"{name} {counts.get(name, 0)}" for name in (*triage.DECISIONS, "review")), "",
             "Each finding appears once. Several installed versions or APKs can share an advisory ID.", "",
             "| Category | Findings | Distinct IDs | Next step |", "| --- | ---: | ---: | --- |"]
    for name in triage.CATEGORIES:
        group = result["categories"][name]
        detail = ", ".join(f"{v} {k}" for k, v in sorted(group["counts"].items()))
        label = group["total"]
        if detail and name not in triage.DECISIONS:
            label = f"{label} ({detail})" if len(group["counts"]) > 1 else detail
        action = GUIDANCE[name] if group["total"] else "—"
        lines.append(f"| {name} | {label} | {group['distinct_ids']} | {action} |")
    lines.append("")
    findings = result["findings"]
    if counts.get("confirmed"):
        lines.append("**Confirmed Linux impact requires attention now.**")
    tar = [f for f in findings if f["category"] == "upstream" and f["scope"] == "npm" and f["package"] == "tar"]
    if tar:
        versions = ", ".join(code(v) for v in sorted({f["version"] for f in tar}))
        lines.append(f"- **Prioritize npm tar** {versions} ({len(tar)} matches). "
                     "Check archive handling and verify the fix in the next bundled npm tree.")
    due = due_reviews(result)
    if due:
        lines += ["", "#### Review deadlines", "", deadline_notice(due), "",
                  "| Scope | Package | Advisory | Recorded decision | Expires (UTC) | Time remaining | Reason |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for item in due[:30]:
            rule = item["review"]
            lines.append(f"| {code(item['scope'])} | {code(item['package'] + '@' + item['version'])} | "
                         f"{code(item['advisory'])} | {rule['decision']} | {rule['expires']} | "
                         f"{days_left(item['review_days_left'])} | {code(rule['reason'])} |")
        if len(due) > 30:
            lines += ["", "See `triage.findings` in the report for the remaining deadlines."]
        lines += ["", "Expired decisions return to `review`.", ""]
    remaining = [f for f in findings if "review" in f and not due_soon_or_expired(f)]
    reviewed = [f for f in remaining if f["decision"] != "not-applicable"]
    reviewed.sort(key=lambda f: (f["decision"] != "confirmed", "invalidated" not in f, f["review"]["expires"]))
    for item in reviewed[:30]:
        rule = item["review"]
        state = "review again (" + item["invalidated"] + ")" if "invalidated" in item else item["decision"]
        lines.append(f"- **{state}** {code(item['scope'])} {code(item['package'] + '@' + item['version'])} "
                     f"{code(item['advisory'])} · expires {expiry_label(item)} · {code(rule['reason'])}")
    if len(reviewed) > 30:
        lines.append("See the report for the remaining assessments.")
    exclusions = [f for f in remaining if f["decision"] == "not-applicable"]
    if exclusions:
        first = min(exclusions, key=lambda f: f["review"]["expires"])
        lines.append(f"- Next remaining exclusion expires {expiry_label(first)}.")
    if result["unmatched"]:
        lines.append(f"- {len(result['unmatched'])} review records did not match this snapshot. "
                     "Check source coverage and remove obsolete decisions through review.")
    return lines + [""]


def alpine_summary(packages):
    """Combine identical rows across architectures without losing historical scope."""
    builders = {(p["package"], p["arch"]): p["installed"] for p in packages if p["scope"] == "builder"}
    matches = defaultdict(set)
    for p in packages:
        if p["status"] != "review":
            continue
        current = builders.get((p["package"], p["arch"]), "unknown") if p["scope"] == "build-tool" else ""
        fixes = tuple((f["fixed"], tuple(f.get("ids", ()))) for f in p["fixes"])
        key = (p["tag"], p["scope"], p["package"], p["installed"], p["origin"], p["mapping"], fixes, current)
        matches[key].add(p["arch"])
    lines = []
    for key, arches in sorted(matches.items())[:30]:
        tag, scope, name, version, origin, mapping, fixes, current = key
        labels = [fixed + (" " + " ".join(ids) if ids else "") for fixed, ids in fixes]
        row = (f"- {code(tag)} {code('/'.join(sorted(arches)))} {code(scope)} {code(name)} "
               f"{code(version)} → {code(', '.join(labels))} via {code(origin)} ({code(mapping)})")
        lines.append(row + (f" · fresh builder {code(current)}" if current else ""))
    return lines


def bundled_npm_summary(report):
    """Compare npm trees. Only combine targets when versions and installed paths agree."""
    names = ("npm", "tar", "pacote")
    root = "lib/node_modules/npm"
    installed = defaultdict(set)
    for package in report["sources"]["npm"]["packages"]:
        if package["name"] not in names:
            continue
        for loc in package["locations"]:
            path = loc["path"]
            if path == root or path.startswith(root + "/node_modules/"):
                installed[loc["tag"], loc["arch"]].add((package["name"], package["version"], path))
    groups = defaultdict(set)
    for p in maintained(report):
        tree = tuple(sorted(installed[p["tag"], p["arch"]]))
        groups[p["tag"], tree].add(p["arch"])
    lines = ["### Bundled npm tree", "",
             "Includes nested copies. A dash means no recorded version. Check paths in the report before closing a review.",
             "", "| Package | Arch | npm | tar | pacote |", "| --- | --- | --- | --- | --- |"]
    for (tag, tree), arches in sorted(groups.items()):
        row = [code(tag), code("/".join(sorted(arches)))]
        for name in names:
            versions = sorted({v for n, v, _ in tree if n == name})
            row.append(", ".join(map(code, versions)) or "—")
        lines.append("| " + " | ".join(row) + " |")
    return lines


def summary(report):
    sources = report["sources"]
    lines = ["## Dependency review", "",
             "Check the installed path and advisory conditions before confirming impact.",
             f"Verified {len(report['packages'])} packages, reviewed {report['maintained']}. "
             f"Refresh by {code(report['valid_until'])}.",
             "Use the dependency-review artifact for full ranges, fixes, paths and evidence.", "",
             *decision_summary(report["triage"]),
             "### Source coverage", "",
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

    unversioned = sum("unversioned" in p for p in sources["alpine"]["packages"])
    if unversioned:
        lines.append(f"- SecDB lists unversioned entries for {unversioned} records. Review them manually.")
    lines += ["", "<details><summary>Raw source matches and runtime versions, including reviewed exclusions</summary>",
              "", "### Node and embedded libraries", "",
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
    lines += alpine_summary(sources["alpine"]["packages"])

    lines += ["", *bundled_npm_summary(report), "", "### Installed npm packages", "",
              "Range matches can span several paths. A GHSA and its CVE are counted together."]
    for p in [p for p in sources["npm"]["packages"] if p["status"] == "review"][:30]:
        by_tag = defaultdict(set)
        for loc in p["locations"]:
            by_tag[loc["tag"]].add(loc["arch"])
        targets = ", ".join(code(tag + " " + "/".join(sorted(arches))) for tag, arches in sorted(by_tag.items()))
        lines.append(f"- {code(p['name'] + '@' + p['version'])} on {targets} "
                     f"(advisories {len(p['advisories'])}, unclear ranges {len(p['uncertain'])})")
    lines += ["", "</details>"]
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
        if due := due_reviews(report["triage"]):
            # Only generated counts enter the workflow command, never advisory text.
            print("::warning::" + deadline_notice(due))
    else:
        print(text)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
