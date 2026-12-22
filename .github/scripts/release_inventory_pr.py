"""Opt-in proposal writer. Never push to main, edit a branch or approve a PR."""
import json
import os
import subprocess

from node_release_inventory import REPOSITORY
from release_health import get, repository
from release_inventory_update import PATH, candidates, git, render, summary

PREFIX = "automation/release-inventory-"


def create(repo, path, payload):
    result = subprocess.check_output(["gh", "api", "--method", "POST", f"repos/{repo}/{path}", "--input", "-"],
                                     input=json.dumps(payload), text=True, timeout=60)
    return json.loads(result)


def propose(repo, expected, base, run_id):
    if repo != REPOSITORY or git("rev-parse", "HEAD") != base:
        raise ValueError("unexpected repository or checkout")
    if get(repo, "git/ref/heads/main")["object"]["sha"] != base:
        summary("Main advanced. The next health check will refresh the proposal.")
        return
    # Reconstruct everything from the trusted checkout and GitHub metadata.
    # Only a digest crosses the read-only verification job boundary.
    additions, _, digest = candidates(repo)
    if not additions or digest != expected:
        raise ValueError("release metadata changed since verification")
    branch = PREFIX + digest[:20]
    for page in get(repo, "pulls?state=open&base=main&per_page=100", pages=True):
        for pr in page:
            if ((pr["head"]["repo"] or {}).get("full_name") == repo and
                    pr["head"]["ref"].startswith(PREFIX) and pr["user"]["login"] == "github-actions[bot]"):
                summary(f"Inventory PR #{int(pr['number'])} awaits review. Remaining releases will follow.")
                return
    owner = repo.split("/")[0]
    if get(repo, f"pulls?state=all&base=main&head={owner}:{branch}"):
        summary("This inventory change already has a review. Check the existing PR before retrying.")
        return

    title = "Record verified releases in the inventory"
    ref = f"refs/heads/{branch}"
    matches = get(repo, f"git/matching-refs/heads/{branch}")
    existing = next((r["object"]["sha"] for r in matches if r["ref"] == ref), None)
    tree = create(repo, "git/trees", {
        "base_tree": git("rev-parse", "HEAD^{tree}"),
        "tree": [{"path": PATH, "mode": "100644", "type": "blob", "content": render(additions)}],
    })["sha"]
    if existing:
        # A previous attempt may have created the branch before PR creation failed.
        prior = get(repo, f"git/commits/{existing}")
        if [p["sha"] for p in prior["parents"]] != [base] or prior["tree"]["sha"] != tree:
            raise ValueError("inventory branch differs from the verified change. Review it manually.")
    else:
        commit = create(repo, "git/commits", {"message": title, "tree": tree, "parents": [base]})
        create(repo, "git/refs", {"ref": ref, "sha": commit["sha"]})

    summary(f"[Review the inventory change](https://github.com/{repo}/compare/main...{branch}?expand=1)")
    body = (f"[Verification run](https://github.com/{repo}/actions/runs/{int(run_id)})\n\n" +
            "\n".join(f"- `{tag}` · ID {item['id']} · `{item['commit']}`" for tag, item in sorted(additions.items())) +
            "\n\nCompare with the original publication records and review required checks before merging.")
    try:
        pr = create(repo, "pulls", {"base": "main", "head": branch, "title": title, "body": body})
    except subprocess.CalledProcessError:
        summary("PR creation failed. Check Actions workflow permissions or use the compare link above.")
        raise
    summary(f"[Review PR #{int(pr['number'])}](https://github.com/{repo}/pull/{int(pr['number'])})")


if __name__ == "__main__":
    if os.environ["GITHUB_REF"] != "refs/heads/main":
        raise SystemExit("expected main")
    propose(repository(), os.environ["INVENTORY_PROPOSAL"], os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"])
