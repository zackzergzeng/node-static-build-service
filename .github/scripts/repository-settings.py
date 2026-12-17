"""Read-only by default. Run from an administrator's trusted local checkout."""
import argparse
import json
import subprocess
import sys

REPO = "zackzergzeng/node-static-build-service"
REPORTING = "/private-vulnerability-reporting"
TOPICS = "nodejs static-linking musl linux arm64 x86-64 alpine-linux docker github-actions supply-chain-security".split()
OLD_DESCRIPTION = "Build fully static Node.js binaries with Alpine Linux and Docker."
DESCRIPTION = ("Unofficial, fully static builds of the Node.js® runtime for Linux x64 and ARM64. "
               "Verify downloads or build with Docker. For pure JavaScript workloads. No native addons.")


def api(path, method="GET", payload=None):
    cmd = ["gh", "api", "--hostname", "github.com", "--method", method, f"repos/{REPO}{path}"]
    if payload is not None:
        cmd.extend(["--input", "-"])
    data = subprocess.check_output(cmd, input=json.dumps(payload).encode() if payload is not None else None)
    return json.loads(data) if data.strip() else {}


def configure(apply):
    if api(REPORTING)["enabled"] is not True:
        if not apply:
            print("Would enable private vulnerability reporting")
        else:
            api(REPORTING, "PUT")
            if api(REPORTING)["enabled"] is not True:
                raise ValueError("private reporting was not enabled")
    else:
        print("Private vulnerability reporting is enabled")

    existing = api("/topics")["names"]
    topics = list(dict.fromkeys(existing + TOPICS))
    if len(topics) > 20:
        raise ValueError("adding these topics would exceed GitHub's limit. Review topics manually")
    if existing != topics:
        print("Topics to add:", ", ".join(t for t in topics if t not in existing))
        if apply:
            api("/topics", "PUT", {"names": topics})
            if not set(topics).issubset(api("/topics")["names"]):
                raise ValueError("topics could not be verified")

    description = api("")["description"]
    if description in (None, "", OLD_DESCRIPTION):
        print("Proposed description:", DESCRIPTION)
        if apply:
            api("", "PATCH", {"description": DESCRIPTION})
            if api("")["description"] != DESCRIPTION:
                raise ValueError("description could not be verified")
    elif description != DESCRIPTION:
        print("Preserving the customized description")
    if apply:
        print("Verified repository settings for", REPO)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help=f"update settings for {REPO}")
    try:
        configure(parser.parse_args().apply)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Repository settings failed. Check GitHub admin permissions and retry. {exc}")
