"""Read-only release monitoring. The daily audit still verifies the actual bytes."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

import dependency_health
from node_metadata import parse_json
from node_policy import policy
from node_release_inventory import (HISTORY, NODE_TAG, REPOSITORY, SERVICE_TAG,
                                    check_history, listed_releases, release_tags)
from platform_security import READ_ERRORS as FEED_ERRORS, fetch, platform_checks

BUILD = "build-node.yml"
INDEX = "https://nodejs.org/dist/index.json"
SCHEDULE = "https://raw.githubusercontent.com/nodejs/Release/main/schedule.json"
SUPPORT_NOTICE_DAYS = 30
MAX_INTERVAL = timedelta(hours=36)
REGISTRATION_REMINDER = timedelta(hours=24)
REGISTRATION_DEADLINE = timedelta(hours=48)
SUFFIXES = ("", ".sha256", ".manifest.json", ".asc", ".pub.asc", ".asc.sigstore.json")
ALERTS = {
    "build": "A release build did not succeed",
    "schedule": "The daily release check is disabled or overdue",
    "lag": "A tracked Node.js release is overdue",
    "assets": "A public package is incomplete",
    "history": "A recorded release or tag is missing or has changed",
    "lock": "A new public release is still mutable",
    "registration": "A locked release has been missing from the inventory for at least 48 hours",
    "alpine": "An Alpine repository used by the builder or a shipped runtime is out of support",
    "musl": "A build or published runtime predates an Alpine musl security fix",
    "dependency": "A reviewed Linux dependency impact requires action",
}
READ_ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError)


def repository():
    repo = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII):
        raise ValueError("invalid repository")
    return repo


def get(repo, path, *, pages=False):
    options = ["--paginate", "--slurp"] if pages else []
    data = json.loads(subprocess.check_output(
        ["gh", "api", *options, f"repos/{repo}/{path}"], timeout=60))
    if pages and (not isinstance(data, list) or not data):
        raise ValueError("invalid GitHub response")
    return data


def index():
    with urllib.request.urlopen(INDEX, timeout=30) as response:
        data = json.load(response)
    if not isinstance(data, list):
        raise ValueError("expected the Node.js distribution index")
    return data


def support_checks(majors, today):
    """Dates inform maintainers. Only reviewed policy changes can retire a major."""
    try:
        schedule = parse_json(fetch(SCHEDULE))
    except FEED_ERRORS:
        yield "unknown", "Could not read the Node.js support schedule. Check tracked lines manually."
        return
    for major in majors:
        try:
            value = schedule[f"v{major}"]["end"]
            end = date.fromisoformat(value)
            if value != end.isoformat():
                raise ValueError("unexpected end date")
        except FEED_ERRORS:
            yield "unknown", f"Could not verify the Node.js {major} support end date."
            continue
        days = (end - today).days
        if days > SUPPORT_NOTICE_DAYS:
            yield "", f"Node.js {major} upstream support ends {end}."
            continue
        unit = "day" if days == 1 else "days"
        when = f"ends {end} ({days} {unit} left)" if days > 0 else f"reached its end date on {end}"
        yield "notice", (f"Node.js {major} upstream support {when}. This line is still tracked. "
                         "Review the move to verify_only_majors and update the workflow menu in the same PR.")


def timestamp(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def release_run(run):
    # An exact version dispatch produces test artifacts only.
    return run["head_branch"] == "main" and (
        run["event"] in ("schedule", "push") or
        (run["event"] == "workflow_dispatch" and
         re.fullmatch(r"Build static Node\.js \((all|[0-9]+)\)", run["display_title"]) is not None))


def build_checks(repo, now):
    endpoint = f"actions/workflows/{BUILD}"
    if get(repo, endpoint)["state"] != "active":
        yield "schedule", "Build static Node.js is disabled. Check its Actions settings."

    # Include the last two full UTC days. A rerun keeps its original creation
    # date and must not make an abandoned schedule look current.
    since = now.date() - timedelta(days=2)
    pages = get(repo, f"{endpoint}/runs?branch=main&created=%3E%3D{since}&per_page=100", pages=True)
    runs = {run["id"]: run for page in pages for run in page["workflow_runs"]}
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_run":
        # The completion event can arrive before the runs endpoint updates.
        # Never replace a newer rerun with an earlier attempt's event.
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())["workflow_run"]
        current = runs.get(event["id"])
        if not current or current["run_attempt"] <= event["run_attempt"]:
            runs[event["id"]] = event

    completed = []
    for run in runs.values():
        if release_run(run):
            if run["status"] == "completed":
                completed.append(run)
            else:
                yield "pending", f"Release build {int(run['id'])} is still running."

    completed.sort(key=lambda run: (run["created_at"], run["id"]), reverse=True)
    daily = next((run for run in completed if run["event"] == "schedule"), None)
    if not daily or now - timestamp(daily["created_at"]) >= MAX_INTERVAL:
        yield "schedule", "No completed daily run was created in the last 36 hours. Check scheduling and queued jobs."
    else:
        yield "", f"Last completed daily run started at {timestamp(daily['created_at']):%Y-%m-%d %H:%M} UTC."

    # A failed daily build proves the scheduler ran. Report its failure
    # separately, even if a later one-major manual build succeeded.
    latest = completed[0] if completed else None
    for run in (latest, daily if daily != latest else None):
        if run and run["conclusion"] != "success":
            link = f"https://github.com/{repo}/actions/runs/{int(run['id'])}"
            kind = "daily" if run["event"] == "schedule" else "release"
            yield "build", f"The latest {kind} build did not succeed. Inspect the original run at {link}"

    # Forks and exact-version tests do not produce official dependency reports.
    if repo == REPOSITORY and latest and latest["conclusion"] == "success":
        try:
            yield from dependency_health.checks(repo, latest, now, get)
        except READ_ERRORS as error:
            yield "unknown", (f"Dependency report metadata could not be verified ({type(error).__name__}). "
                              "Check the latest main audit before assuming recovery.")


def asset_error(release, tag):
    expected = {f"{tag}-linux-{arch}.tar.xz{suffix}"
                for arch in ("x64", "arm64") for suffix in SUFFIXES}
    assets = release["assets"]
    valid = {a["name"] for a in assets
             if a["state"] == "uploaded" and a["size"] > 0
             and re.fullmatch(r"sha256:[0-9a-f]{64}", a.get("digest") or "")}
    # Only include expected names in workflow commands and Markdown.
    if missing := expected - valid:
        return "Missing or invalid files include " + ", ".join(sorted(missing))
    if len(assets) != len(expected):
        return "Unexpected extra or duplicate attachments"
    return ""


def asset_status(release, tag):
    if error := asset_error(release, tag):
        return "assets", f"{tag} failed the asset check. {error}."
    return "", f"{tag} has all 12 x64 and ARM64 assets."


def policy_changed(directory=Path(__file__).resolve().parent):
    # A PR may wait days before merging. Date the policy by its arrival on
    # main, using the same checkout as the policy we actually evaluated.
    stamp = subprocess.check_output(
        ["git", "log", "-1", "--first-parent", "--format=%ct", "--", "release-policy.json"],
        cwd=directory, timeout=15)
    return datetime.fromtimestamp(int(stamp), timezone.utc).date()


def registration_checks(tag, release, now):
    """Keep preparing the patch even after a registration becomes overdue."""
    try:
        age = now - timestamp(release["published_at"])
        if age < timedelta(0):
            raise ValueError("future publication time")
    except (KeyError, TypeError, ValueError):
        yield "unknown", f"Cannot confirm the publication time for {tag} before registration."
        return
    yield "inventory", f"{tag} is locked and awaiting registration. See the inventory job."
    if age >= REGISTRATION_REMINDER:
        overdue = age >= REGISTRATION_DEADLINE
        action = "Review and merge the verified inventory PR or apply the release-inventory patch through a PR."
        yield ("registration" if overdue else "reminder",
               f"{tag} has been unregistered for {age // timedelta(hours=1)} hours (alert at 48 hours). {action}")


def package_checks(repo, now):
    rules = policy()
    items = listed_releases(get(repo, "releases?per_page=100", pages=True))
    releases = {}
    for item in items:
        if item["draft"] or item["prerelease"]:
            continue
        if not item.get("published_at"):
            yield "unknown", "GitHub did not report a publication time for a stable release."
            continue
        releases[item["tag_name"]] = item
    checked = set()
    if repo.casefold() == REPOSITORY:
        try:
            tags = release_tags(get(repo, "tags?per_page=100", pages=True))
        except READ_ERRORS:
            tags = None
        findings = list(check_history(repo, items, tags, now))
        yield from findings
        if not findings:
            yield "", f"Verified {len(HISTORY)} recorded release IDs and tag commits. No outstanding lock checks."
        # Check every stable Node release, including the gap before its inventory PR merges.
        checked = {tag for tag in releases if NODE_TAG.fullmatch(tag)}
        for tag in sorted(checked):
            yield asset_status(releases[tag], tag)
        for source, target in sorted(rules.retirements.items()):
            if rules.allows(target.partition("-r")[0]):
                yield "historical", f"node-{source} is retired. Migration target: node-{target}."
            else:
                yield "historical", (f"node-{source} was replaced by node-{target}. "
                                     "The entire line is now verify-only. Choose a maintained major.")
        for tag in sorted(releases.keys() - HISTORY.keys()):
            if (tag in checked or SERVICE_TAG.fullmatch(tag)) and releases[tag].get("immutable") is True:
                if tags is not None and tag not in tags:
                    yield "unknown", f"Cannot confirm the tag for {tag} before registration."
                elif tags is not None:
                    yield from registration_checks(tag, releases[tag], now)

    if rules.tracked:
        yield from support_checks(rules.tracked, now.date())
    sources = index()
    policy_date = None
    for major in rules.tracked:
        # Match select_version in node-common.sh, including its source requirement.
        source = next((s for s in sources if rules.allows(s["version"], verify=True) and
                       s["version"].startswith(f"v{major}.") and "src" in s.get("files", [])), None)
        if not source:
            yield "unknown", f"No stable Node.js {major} source found in the upstream index."
            continue
        if source["version"] in rules.retirements:
            yield "unknown", f"The upstream index lists a retired source first for Node.js {major}."
            continue
        tag = "node-" + rules.target(source["version"])
        if tag in releases:
            if tag not in checked:
                yield asset_status(releases[tag], tag)
            continue

        # Upstream supplies a calendar date, not an exact time. Allow the
        # following full UTC day for the daily job, also for a new -rN policy.
        if policy_date is None:
            policy_date = policy_changed()
        start = max(date.fromisoformat(source["date"]), policy_date)
        deadline = start + timedelta(days=2)
        if now.date() >= deadline:
            yield "lag", f"{tag} is overdue. Check the build plan and any unpublished draft."
        else:
            yield "pending", f"{tag} is pending until {deadline} 00:00 UTC."


def report(repo, now):
    lines = ["## Release health", "",
             f"[Build runs](https://github.com/{repo}/actions/workflows/{BUILD}) · "
             f"[Releases](https://github.com/{repo}/releases) · [Node.js index]({INDEX}) · "
             f"[Support schedule]({SCHEDULE})", ""]
    statuses = set()
    historical = []
    for label, checks in (("Build history", build_checks), ("Package inventory", package_checks),
                          ("Platform security", platform_checks)):
        try:
            for code, message in checks(repo, now):
                if code == "historical":
                    historical.append("- " + message)
                    continue
                statuses.add(code)
                if code in ALERTS or code == "unknown":
                    print("::error::" + message)
                elif code in ("reminder", "notice"):
                    print("::warning::" + message)
                title = "Alert" if code in ALERTS else (code.capitalize() or "Info")
                lines.append(f"- **{title}** {message}")
        except READ_ERRORS as error:
            # An unavailable API proves neither a missing release nor recovery.
            statuses.add("unknown")
            message = f"{label} could not be checked ({type(error).__name__}). Retry before assuming recovery."
            print("::error::" + message)
            lines.append("- **Unknown** " + message)
    if historical:
        lines += ["", "### Historical platforms", "",
                  "Integrity checks continue. Use a maintained release for security updates.", "", *historical]
    summary = "\n".join(lines) + "\n"
    print(summary)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a") as output:
            output.write(summary)
    alerts = statuses & ALERTS.keys()
    if alerts:
        result = "alert-" + "-".join(sorted(alerts))
    elif "unknown" in statuses:
        result = "unknown"
    else:
        result = "pending" if statuses & {"pending", "reminder"} else "healthy"
    if path := os.getenv("GITHUB_OUTPUT"):
        with Path(path).open("a") as output:
            print(f"health={result}", file=output)
            if "inventory" in statuses:
                print("inventory=true", file=output)
    return 0 if result in ("healthy", "pending") else 1


if __name__ == "__main__":
    sys.exit(report(repository(), datetime.now(timezone.utc)))
