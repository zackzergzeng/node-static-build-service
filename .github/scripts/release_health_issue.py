"""Optional, serialized GitHub issue updates for a single release incident."""
import json
import os
import subprocess

from release_health import ALERTS, get, repository

MARKER = "<!-- node-static-build-service:release-health:v1 -->"


def write(repo, method, path, payload):
    subprocess.run(["gh", "api", "--method", method, f"repos/{repo}/{path}", "--input", "-", "--silent"],
                   input=json.dumps(payload), text=True, check=True, timeout=60)


def sync(repo, health, run_id):
    codes = health.removeprefix("alert-").split("-")
    if health != "healthy" and not (health.startswith("alert-") and set(codes) <= ALERTS.keys()):
        raise ValueError("refusing issue changes without a confirmed health result")
    pages = get(repo, "issues?state=open&per_page=100", pages=True)
    matches = [int(item["number"]) for page in pages for item in page
               if "pull_request" not in item and item["state"] == "open"
               and (item["user"] or {}).get("login") == "github-actions[bot]"
               and (item["body"] or "").splitlines()[:1] == [MARKER]]
    if len(matches) > 1:
        raise ValueError("multiple release health issues need manual review")
    if health == "healthy":
        if matches:
            write(repo, "PATCH", f"issues/{matches[0]}", {"state": "closed", "state_reason": "completed"})
            print(f"Closed release health issue #{matches[0]} after recovery.")
    elif matches:
        print(f"Release health issue #{matches[0]} is still open.")
    else:
        actions = f"https://github.com/{repo}/actions"
        reasons = "\n".join(f"- {ALERTS[code]}" for code in codes)
        body = (f"{MARKER}\n[Initial report]({actions}/runs/{int(run_id)})\n\n{reasons}\n\n"
                f"See [Release health]({actions}/workflows/release-health.yml) for the latest results. "
                "This issue closes automatically after all checks pass.")
        write(repo, "POST", "issues", {"title": "Release health needs attention", "body": body})
        print("Opened one release health issue.")


if __name__ == "__main__":
    if os.getenv("RELEASE_HEALTH_ISSUES", "").lower() == "true":
        sync(repository(), os.environ["RELEASE_HEALTH"], os.environ["GITHUB_RUN_ID"])
