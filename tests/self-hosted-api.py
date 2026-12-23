"""Stateful offline GitHub API double for the installed self-hosted publisher."""
import hashlib
import json
import os
from pathlib import Path
import sys

_, command, endpoint, *args = sys.argv
assert command == "api"
root = Path(os.environ["RELEASE_FIXTURE_DIR"])
base = "repos/example/node"
tag = "node-" + os.environ["NODE_VERSION"]
state = root / f"{tag}.json"
item = json.loads(state.read_text()) if state.exists() else None
release = f"{base}/releases/31"
upload = f"https://uploads.github.com/{release}/assets?name="
method = args[args.index("--method") + 1] if "--method" in args else "GET"
change = os.getenv("CHANGE")
if endpoint == f"{base}/git/matching-refs/tags/{tag}":
    result = [{"ref": f"refs/tags/{tag}"}] if change == "tag" else []
elif endpoint == f"{base}/commits/HEAD":
    result = {"sha": "a" * 40}
elif endpoint == f"{base}/releases" and method == "POST":
    assert not item and args[-2:] == ["--input", "-"]
    item = json.load(sys.stdin)
    assert item["draft"] and not item["prerelease"] and item["tag_name"] == tag
    assert item["target_commitish"] == "a" * 40 and "self-hosted-v1" in item["body"]
    result = dict(item, assets=[], immutable=False, id=31)
    state.write_text(json.dumps(result))
    if change == "lag":
        (root / "lag").touch()
elif endpoint == f"{base}/releases?per_page=100":
    assert method == "GET" and args == ["--paginate", "--slurp"]
    result = [[], [item] if item else []]
    if (root / "lag").exists():
        (root / "lag").unlink()
        result = [[]]
    elif change == "duplicate":
        result[0].append(item)
    elif change == "foreign":
        item["body"] = "unrelated"
    elif change == "target":
        item["target_commitish"] = "b" * 40
    elif change == "hash":
        item["assets"][0]["digest"] = "sha256:" + "0" * 64
    elif change == "replace" and len(item["assets"]) == 6:
        item["assets"][0]["id"] += 100
elif endpoint.startswith(upload) and method == "POST":
    path = Path(args[args.index("--input") + 1])
    assert item["draft"] and not item["immutable"] and endpoint == upload + path.name
    assert "Content-Type: application/octet-stream" in args
    assert f"Content-Length: {path.stat().st_size}" in args
    assert all(a["name"] != path.name for a in item["assets"])
    result = {"id": len(item["assets"]) + 1, "name": path.name, "state": "uploaded",
              "size": path.stat().st_size, "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()}
    item["assets"].append(result)
    state.write_text(json.dumps(item))
    if os.getenv("FAIL_UPLOAD") == "yes":
        sys.exit("response interrupted after upload")
elif endpoint == release and method == "GET":
    result = item
    if change == "missing":
        result["assets"].pop()
    elif change == "extra":
        result["assets"].append(dict(item["assets"][0], id=17, name="other"))
elif endpoint == release and method == "PATCH":
    assert item["draft"] and json.load(sys.stdin) == {"draft": False, "make_latest": "false"}
    assert len(item["assets"]) == int(os.environ["EXPECTED_FILES"])
    result = dict(item, draft=False, immutable=True)
    state.write_text(json.dumps(result))
    (root / f"{tag}.http").write_text("200\n")
else:
    sys.exit(f"unexpected API call: {method} {endpoint}")
print(json.dumps(result))
