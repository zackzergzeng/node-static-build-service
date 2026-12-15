"""Render the current Actions attempt. Do not copy arbitrary job text to Markdown."""
import json
import re
import sys
from datetime import datetime


def elapsed(start, end):
    try:
        seconds = int((datetime.fromisoformat(end.replace("Z", "+00:00")) -
                       datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds())
    except (AttributeError, ValueError, TypeError):
        return "—"
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 0 else "—"


def report(created, pages):
    rows = []
    for page in pages:
        for job in page["jobs"]:
            if job.get("conclusion") == "skipped":
                continue
            name = job["name"]
            if name == "Plan pinned versions":
                if created:  # The run's creation date is stale on retries.
                    print(f"Initial queue (run created → planning started) · {elapsed(created, job.get('started_at'))}\n")
                continue
            target = re.fullmatch(r"(Compile|Release) (v[0-9]+\.[0-9]+\.[0-9]+ \((?:x64|arm64)\))"
                                  r"(?: / publish)?", name)
            if not target:
                continue
            steps = {s["name"]: elapsed(s.get("started_at"), s.get("completed_at"))
                     for s in job["steps"] if s.get("conclusion") != "skipped"}
            if target[1] == "Release" and "Publish missing assets" not in steps:
                continue
            rows.append([target[2], elapsed(job.get("created_at"), job.get("started_at")),
                         steps.get("Compile the pinned source version", "—"),
                         steps.get("Smoke test the extracted release archive", "—"),
                         steps.get("Upload package artifact", "—"),
                         steps.get("Publish missing assets", "—")])
    if rows:
        print("| Target | Runner queue | Build step | Smoke test | Artifact upload | Publish / repair |")
        print("|---|---:|---:|---:|---:|---:|")
        for row in rows:
            print("|", " | ".join(row), "|")
        print("\nThe build step includes Docker setup. See each successful compile job for source, compiler and packaging times.")


if __name__ == "__main__":
    report(sys.argv[1], json.load(sys.stdin))
