"""Pass a bounded result from a verified main audit to the read-only health check."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import subprocess

import dependency_triage as triage

ROOT = Path(__file__).resolve().parents[2]
# These are fixed step names in build-node.yml. No logs or artifact bytes are
# parsed by workflow_run. Each pair must contain one success and one skip.
IMPACT = ("No confirmed dependency action", "Confirmed dependency action")
COVERAGE = ("Dependency checks completed", "Dependency checks incomplete")
AUDIT = "Verify releases and report failed targets"
REVIEW = "Review public dependency advisories"
VERIFY = "Verify signed downloads and build provenance"
UPLOAD = "Save dependency review"
MAX_AGE = timedelta(hours=36)


def still_installed(rule, sources):
    scope = rule["scope"]
    package, version = rule["package"], rule["version"]
    if scope == "npm":
        return any((p["name"], p["version"]) == (package, version) for p in sources["npm"]["packages"])
    if scope == "node":
        return any(p["source"] == version for p in sources["node"]["packages"])
    return any((p["scope"], p["package"], p["installed"]) == (scope, package, version)
               for p in sources["alpine"]["packages"])


def signal(report):
    """Range matches alone don't imply exposure. Missing evidence can't clear an incident."""
    result, sources = report["triage"], report["sources"]
    incomplete = ("error" in result or {b["arch"] for b in report["builders"]} != {"x64", "arm64"}
                  or set(sources) != {"alpine", "node", "npm"}
                  or any(s["errors"] for s in sources.values()))
    confirmed = False
    for finding in result["findings"]:
        if finding["decision"] == "confirmed":
            confirmed = True
        elif finding.get("review", {}).get("decision") == "confirmed":
            incomplete = True  # Expired or changed evidence requires reassessment.
    for rule in result["unmatched"]:
        if rule["decision"] == "confirmed" and still_installed(rule, sources):
            incomplete = True
    return {"impact": "confirmed" if confirmed else "none",
            "coverage": "incomplete" if incomplete else "complete"}


def current_policy(sha):
    """Do not let pre-change results prove recovery under a new policy."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, timeout=15, check=False).returncode == 0
    return (git("merge-base", "--is-ancestor", sha, "HEAD")
            and git("diff", "--no-ext-diff", "--no-textconv", "--quiet", sha, "HEAD", "--",
                    "Dockerfile", ".github/workflows/build-node.yml", ".github/scripts/advisory_*",
                    ".github/scripts/dependency*", ".github/scripts/component_inventory.py",
                    ".github/scripts/release-policy.json", ".github/scripts/release-retirements.json"))


def single(items, name):
    item, = (i for i in items if i["name"] == name)
    return item


def flag(steps, names):
    values = [single(steps, name)["conclusion"] for name in names]
    if sorted(values) != ["skipped", "success"]:
        raise ValueError("ambiguous dependency result")
    return values[1] == "success"


def time_utc(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def checks(repo, run, now, get):
    """Read only main's exact completed attempt. Never fall back to an older result."""
    run_id, attempt, sha = run["id"], run["run_attempt"], run["head_sha"]
    if (not all(type(v) is int and v > 0 for v in (run_id, attempt, run["head_repository"]["id"]))
            or run["head_repository"]["full_name"] != repo or run["head_branch"] != "main"
            or run["path"] != ".github/workflows/build-node.yml" or run["conclusion"] != "success"
            or run["event"] not in ("schedule", "workflow_dispatch", "push")
            or not re.fullmatch("[a-f0-9]{40}", sha)):
        raise ValueError("invalid dependency audit run")
    link = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    if not current_policy(sha):
        yield "reminder", f"Awaiting a dependency audit with the current main policy. Last run {link}"
        return

    base = f"actions/runs/{run_id}"
    pages = get(repo, f"{base}/attempts/{attempt}/jobs?per_page=100", pages=True)
    jobs = [j for page in pages for j in page["jobs"]]
    audit, review = single(jobs, AUDIT), single(jobs, REVIEW)
    for job in (audit, review):
        if (job["run_id"] != run_id or job["run_attempt"] != attempt or job["head_sha"] != sha
                or job["head_branch"] != "main" or job["conclusion"] != "success"):
            yield "unknown", f"Missing successful dependency checks for this attempt. Inspect {link}"
            return
    verify = single(audit["steps"], VERIFY)
    upload = single(review["steps"], UPLOAD)
    if verify["conclusion"] != "success" or upload["conclusion"] != "success":
        yield "unknown", f"Missing verified inputs or failed dependency report upload. Inspect {link}"
        return

    # The component inventory is created during this step. Start the 36-hour
    # clock conservatively, before the inventory can have been written.
    start = time_utc(verify["started_at"])
    if start > now or now - start >= MAX_AGE:
        yield "unknown", f"Dependency evidence is stale or future-dated. Check the daily audit at {link}"
        return
    pages = get(repo, f"{base}/artifacts?per_page=100", pages=True)
    reports = [a for page in pages for a in page["artifacts"] if a["name"] == f"dependency-review-{attempt}"]
    if len(reports) != 1 or reports[0]["expired"] is not False:
        yield "unknown", f"Missing, duplicated or expired dependency report. Inspect {link}"
        return
    artifact, origin = reports[0], reports[0]["workflow_run"]
    if (origin["id"] != run_id or origin["head_sha"] != sha or origin["head_branch"] != "main"
            or origin["repository_id"] != origin["head_repository_id"]
            or origin["repository_id"] != run["head_repository"]["id"] or artifact["size_in_bytes"] <= 0
            or not re.fullmatch("sha256:[0-9a-f]{64}", artifact["digest"])
            or not start <= time_utc(artifact["created_at"]) <= now):
        raise ValueError("mismatched dependency report")

    confirmed = flag(review["steps"], IMPACT)
    incomplete = flag(review["steps"], COVERAGE)
    first_day, today = start.date().isoformat(), now.date().isoformat()
    if confirmed and any(row["decision"] == "confirmed" and first_day < row["expires"] <= today
                         for row in triage.rules(triage.read_json(triage.REVIEWS)).values()):
        yield "unknown", f"A dependency decision expired since verification. Refresh the audit at {link}"
        return
    if confirmed:
        yield "dependency", f"Reviewed Linux dependency impact requires action. See the verified report at {link}"
    if incomplete:
        yield "unknown", f"Dependency sources, builder records or prior decisions need review. Inspect {link}"
    if not (confirmed or incomplete):
        yield "", f"Fresh dependency report has no confirmed action. Review remaining leads at {link}"
