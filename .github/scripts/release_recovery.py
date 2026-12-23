"""Read-only preflight for failed main releases. Never import another run's bytes."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys

from node_release_inventory import NODE_TAG
from release_health import BUILD, READ_ERRORS, get, release_run, repository, timestamp

FAILED = {"failure", "cancelled", "timed_out"}
ARCHES = ("x64", "arm64")


def failed_runs(repo, current_id, now):
    # Artifacts live seven days after upload. Include the preceding build day.
    since = now.date() - timedelta(days=8)
    path = f"actions/workflows/{BUILD}/runs?branch=main&created=%3E%3D{since}&per_page=100"
    runs = [run for page in get(repo, path, pages=True) for run in page["workflow_runs"]]
    for run in sorted(runs, key=lambda r: r["id"], reverse=True):
        if (run["id"] != current_id and run["status"] == "completed" and run["conclusion"] in FAILED
                and release_run(run) and run["path"] == f".github/workflows/{BUILD}"
                and run["repository"]["full_name"] == repo
                and (run.get("head_repository") or {}).get("full_name") == repo
                and re.fullmatch("[0-9a-f]{40}", run["head_sha"])):
            yield run


def relevant_jobs(repo, run, versions):
    # A rerun of failed jobs can reuse successful compiles from an earlier attempt.
    path = f"actions/runs/{int(run['id'])}/jobs?filter=all&per_page=100"
    latest = {}
    for page in get(repo, path, pages=True):
        for job in page["jobs"]:
            if job["run_id"] != run["id"] or job["head_sha"] != run["head_sha"]:
                raise ValueError("inconsistent job metadata")
            previous = latest.get(job["name"])
            if not previous or job["run_attempt"] > previous["run_attempt"]:
                latest[job["name"]] = job
    result = {name: job["conclusion"] for name, job in latest.items()}
    for version in sorted(versions):
        stages = [f"Verify both architectures before publishing {version}"]
        stages += [f"Release {version} ({arch}) / {stage}" for arch in ARCHES
                   for stage in ("publish", "provenance", "sign / sign")]
        compiled = [arch for arch in ARCHES if result.get(f"Compile {version} ({arch})") == "success"]
        if compiled and any(result.get(name) in FAILED for name in stages):
            yield version, compiled


def available(repo, run, now):
    path = f"actions/runs/{int(run['id'])}/artifacts?per_page=100"
    for page in get(repo, path, pages=True):
        for artifact in page["artifacts"]:
            source = artifact["workflow_run"]
            if (source["id"] != run["id"] or source["head_sha"] != run["head_sha"] or
                    source["head_branch"] != "main" or source["repository_id"] != source["head_repository_id"]):
                raise ValueError("inconsistent artifact metadata")
            expiry = timestamp(artifact["expires_at"])
            if artifact["expired"] is False and expiry > now and artifact["size_in_bytes"] > 0:
                yield artifact["name"], expiry


def recoveries(repo, current_id, versions, now):
    """Only defer work. Metadata can never add a release or authorize a signature."""
    remaining = set(versions)
    for run in failed_runs(repo, current_id, now):
        jobs = dict(relevant_jobs(repo, run, remaining))
        if not jobs:
            continue
        try:
            files = dict(available(repo, run, now))
        except READ_ERRORS:
            # Artifact failures for this run cannot block unrelated versions.
            files = None
        for version, arches in jobs.items():
            expires = [(files or {}).get(f"node-{version}-linux-{arch}") for arch in arches]
            if files is not None and not any(expires):
                print(f"::warning::{version} has no retained builds from run {int(run['id'])}. Check for a stale draft.")
                continue
            remaining.remove(version)
            yield version, int(run["id"]), run["head_sha"], min(expires) if all(expires) else None
        if not remaining:
            break


def filter_plan(plan, errors, now):
    lines = plan.read_text().splitlines()
    if not lines:
        return
    versions = set()
    for line in lines:
        version, arch = line.split()
        if arch not in ARCHES or not NODE_TAG.fullmatch("node-" + version):
            raise ValueError("unexpected recovery target")
        versions.add(version)
    repo = repository()
    deferred = set()
    try:
        for version, run_id, sha, expiry in recoveries(repo, int(os.environ["GITHUB_RUN_ID"]), versions, now):
            deferred.add(version)
            link = f"https://github.com/{repo}/actions/runs/{run_id}"
            print(f"::error::{version} has a failed release. Inspect {link} before recompiling.")
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
                print(f"### Resume {version}\n\n[Original run {run_id}]({link}) at `{sha}`.", file=summary)
                if not expiry:
                    print("Could not confirm all artifacts. Inspect the draft and original records before retrying. "
                          "Use rebuild_after_review only if a fresh build is needed.\n", file=summary)
                    continue
                print(f"First artifact expiry {expiry:%Y-%m-%d %H:%M} UTC.\n\n"
                      "Check the original commit and draft. Use **Re-run failed jobs** in that run while the "
                      "verified artifacts are available. If already public, check the lock and audit first.\n\n"
                      f"`gh run rerun {run_id} --failed --repo {repo}`\n", file=summary)
    except READ_ERRORS as exc:
        print(f"::error::Could not check prior release jobs ({type(exc).__name__}). Retry planning before rebuilding.")
        deferred = versions
    if deferred:
        with plan.open("w") as keep, errors.open("a") as excluded:
            for line in lines:
                print(line, file=excluded if line.split()[0] in deferred else keep)


if __name__ == "__main__":
    filter_plan(Path(sys.argv[1]), Path(sys.argv[2]), datetime.now(timezone.utc))
