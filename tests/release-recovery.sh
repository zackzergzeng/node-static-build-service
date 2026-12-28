#!/usr/bin/env bash
# Exercise the real release CLI against a stateful, offline GitHub fixture.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

export RELEASE_FIXTURE_DIR="$tmp/remote" GH_BIN="$tmp/gh" REPO_PRIVATE=false
unset GH_TOKEN GITHUB_TOKEN
mkdir -p "$RELEASE_FIXTURE_DIR/files" "$tmp/local"
version=v24.11.1
tag=node-$version
name="$tag-linux-x64"
archive="$name.tar.xz"
local_dir="$tmp/local"
files="$RELEASE_FIXTURE_DIR/files"

cat > "$GH_BIN" <<'MOCK'
#!/usr/bin/env bash
set -eu
[[ "$1" == release ]]
tag="$3"
if [[ "$2" == create && -n "${CONCURRENT_DIR:-}" ]]; then
  printf '200\n' > "$RELEASE_FIXTURE_DIR/$tag.http"
  for winning_file in "$CONCURRENT_DIR"/*; do "$0" release upload "$tag" "$winning_file"; done
  exit 1
fi
[[ "$2" == upload ]]
file="$4"
base="${file##*/}"
dir="$RELEASE_FIXTURE_DIR"
if [[ "$base" == "${FAIL_UPLOAD:-}" || -e "$dir/files/$base" ]]; then exit 1; fi
if [[ "$base" == "${RACE_FORMATTED_MANIFEST:-}" ]]; then
  jq -c . "$file" > "$dir/files/$base"
  file="$dir/files/$base"
else
  cp "$file" "$dir/files/$base"
fi
sha="$(sha256sum < "$file" | awk '{print $1}')"
jq --arg name "$base" --arg hash "sha256:$sha" \
  '.assets += [{name:$name,state:"uploaded",digest:$hash}]' "$dir/$tag.json" > "$dir/update"
mv "$dir/update" "$dir/$tag.json"
[[ "$base" != "${RACE_FORMATTED_MANIFEST:-}" ]]
MOCK
chmod +x "$GH_BIN"
printf '[{"version":"%s","files":["src"]}]\n' "$version" > "$tmp/index.json"

reset_remote() {
  rm -rf "$files"
  mkdir -p "$files"
  printf '200\n' > "$RELEASE_FIXTURE_DIR/$tag.http"
  printf '{"assets":[]}\n' > "$RELEASE_FIXTURE_DIR/$tag.json"
}

# shellcheck source=tests/package-fixture.sh
source "$root/tests/package-fixture.sh"
mkdir -p "$tmp/run/.github"
fixture_scripts "$root" "$tmp/run/.github/scripts"
script="$tmp/run/.github/scripts/node-release.sh"
bundle() { pack_asset "$local_dir" "$version" "$1"; }

publish() {
  bash "$script" publish --repo example/builds --version "$version" --assets-dir "$local_dir" "$@"
}

plan() {
  bash "$script" plan --repo example/builds --majors 24 --index "$tmp/index.json" "$@"
}

must_fail() {
  if "$@" > "$tmp/rejected.out" 2> "$tmp/rejected.err"; then
    echo "expected failure: $*" >&2
    exit 1
  fi
}

printf '[{"version":"v26.15.1","files":["src"]}]\n' > "$tmp/recorded.json"
printf '404\n' > "$RELEASE_FIXTURE_DIR/node-v26.15.1.http"
must_fail bash "$script" plan --repo zackzergzeng/node-static-build-service \
  --index "$tmp/recorded.json" --majors 26 --arch all
[[ ! -s "$tmp/rejected.out" ]]
grep -Fq 'node-v26.15.1 missing release' "$tmp/rejected.err"
printf '200\n' > "$RELEASE_FIXTURE_DIR/node-v26.15.1.http"
printf '%s\n' '{"id":487447907,"tag_name":"node-v26.15.1","draft":false,"prerelease":false,"assets":[]}' \
  > "$RELEASE_FIXTURE_DIR/node-v26.15.1.json"
must_fail bash "$script" plan --repo zackzergzeng/node-static-build-service \
  --index "$tmp/recorded.json" --majors 26 --arch all
[[ ! -s "$tmp/rejected.out" ]]
grep -Fq 'lost node-v26.15.1-linux-arm64.tar.xz' "$tmp/rejected.err"
echo "ok  a missing recorded release cannot trigger an automatic rebuild"

reset_remote
bundle first
printf '{"assets":[],"immutable":true}\n' > "$RELEASE_FIXTURE_DIR/$tag.json"
must_fail plan
grep -Fq "$tag is immutable" "$tmp/rejected.err"
must_fail publish
grep -Fq "$tag is immutable" "$tmp/rejected.err"
[[ ! -e "$files/$archive" ]]
echo "ok  locked releases cannot schedule replacements or accept uploads"

reset_remote
first_hash="$(awk '{print $1}' "$local_dir/$archive.sha256")"
export FAIL_UPLOAD="$archive.sha256"
must_fail publish
unset FAIL_UPLOAD
[[ -f "$files/$archive" && ! -e "$files/$archive.sha256" && ! -e "$files/$archive.manifest.json" ]]
[[ "$(plan)" == "$version" ]]

bundle second
[[ "$(awk '{print $1}' "$local_dir/$archive.sha256")" != "$first_hash" ]]
must_fail bash "$script" publish --self-hosted --repo example/builds --version "$version" --assets-dir "$local_dir"
grep -Fq "existing archive has different bytes" "$tmp/rejected.err"
[[ ! -e "$files/$archive.sha256" && ! -e "$files/$archive.manifest.json" ]]
[[ "$(publish)" == uploaded ]]
[[ "$(jq -r .sha256 "$files/$archive.manifest.json")" == "$first_hash" ]]
[[ "$(awk '{print $1}' "$files/$archive.sha256")" == "$first_hash" ]]
[[ "$(sha256sum < "$files/$archive" | awk '{print $1}')" == "$first_hash" ]]
# Capture this fixture's annotation so it cannot appear as a live CI warning.
if plan > "$tmp/selected" 2> "$tmp/unsigned.log"; then exit 1; fi
[[ ! -s "$tmp/selected" && "$(publish)" == present ]]
grep -Fq "$tag x64 has missing signing assets." "$tmp/unsigned.log"
echo "ok  interrupted upload resumes against the original archive after a different rebuild"

must_fail bash "$script" publish --self-hosted --repo example/builds --version "$version" --assets-dir "$local_dir"
grep -Fq "existing archive has different bytes" "$tmp/rejected.err"
echo "ok  self-hosted output with different bytes cannot report a successful upload"

printf 'signature for second build\n' > "$local_dir/$archive.asc"
must_fail publish
[[ ! -e "$files/$archive.asc" ]]
rm "$local_dir/$archive.asc"
echo "ok  signature for another archive is refused"

cp "$local_dir/$archive.sha256" "$files/$archive.sha256"
cp "$local_dir/$archive.manifest.json" "$files/$archive.manifest.json"
must_fail plan
must_fail publish
[[ "$(plan --build-only)" == "$version" ]]
echo "ok  a pair of matching sidecars for different bytes fails both release commands"

reset_remote
mkdir -p "$tmp/old/$name/bin"
printf 'legacy node\n' > "$tmp/old/$name/bin/node"
chmod +x "$tmp/old/$name/bin/node"
tar -C "$tmp/old" -cJf "$tmp/$archive" "$name"
"$GH_BIN" release upload "$tag" "$tmp/$archive"
must_fail plan
must_fail publish
[[ ! -e "$files/$archive.sha256" && ! -e "$files/$archive.manifest.json" ]]
echo "ok  a legacy node-only archive never acquires full-distribution metadata"

reset_remote
export FAIL_UPLOAD="$archive.manifest.json"
must_fail publish
unset FAIL_UPLOAD
[[ -s "$files/$archive.sha256" && ! -e "$files/$archive.manifest.json" ]]
[[ "$(publish)" == uploaded ]]
[[ "$(publish)" == present ]]
echo "ok  retry after checksum upload is idempotent"

must_fail plan --arch armv7
must_fail publish --arch all
[[ "$(plan --arch all --build-only)" == "$version x64"$'\n'"$version arm64" ]]
[[ "$(plan --arch all --error-list "$tmp/unsigned" 2> "$tmp/unsigned.log")" == "$version arm64" ]]
[[ "$(< "$tmp/unsigned")" == "$version x64" ]]
pack_asset "$local_dir" "$version" arm64-build arm64
arm="$tag-linux-arm64.tar.xz"
x64_hash="$(sha256sum "$files/$archive")"
[[ "$(publish --arch arm64 --signing-output "$tmp/arm.digest")" == uploaded ]]
[[ "$(< "$tmp/arm.digest")" == "sha256=$(awk '{print $1}' "$files/$arm.sha256")" ]]
[[ "$(publish --arch arm64)" == present ]]
[[ -z "$(plan --arch all --error-list "$tmp/unsigned" 2> "$tmp/unsigned.log")" ]]
[[ "$(sha256sum "$files/$archive")" == "$x64_hash" ]]
[[ "$(< "$tmp/unsigned")" == "$version x64"$'\n'"$version arm64" ]]
reset_remote
"$GH_BIN" release upload "$tag" "$local_dir/$arm"
[[ "$(plan --arch all --repair-list "$tmp/repair")" == "$version x64" ]]
[[ "$(< "$tmp/repair")" == "$version arm64" ]]
echo "ok  same-tag ARM64 backfill, signing digest and repairs are independent of x64"

reset_remote
rm -f "$local_dir/$archive.asc"
bundle concurrent
mkdir "$tmp/winner"
cp "$local_dir/$archive" "$tmp/winner/"
bundle requested
printf '404\n' > "$RELEASE_FIXTURE_DIR/$tag.http"
export CONCURRENT_DIR="$tmp/winner"
must_fail publish
unset CONCURRENT_DIR
cmp "$tmp/winner/$archive" "$files/$archive"
[[ ! -e "$files/$archive.sha256" && ! -e "$files/$archive.manifest.json" ]]
echo "ok  a concurrent release creator with different archive bytes cannot acquire our sidecars"

reset_remote
export RACE_FORMATTED_MANIFEST="$archive.manifest.json"
[[ "$(publish)" == uploaded ]]
unset RACE_FORMATTED_MANIFEST
if cmp -s "$files/$archive.manifest.json" "$local_dir/$archive.manifest.json"; then exit 1; fi
[[ "$(publish)" == present ]]
echo "ok  a simultaneous manifest upload with equivalent JSON is idempotent"

# A manifest that the signer cannot accept must never be published.
reset_remote
cp "$local_dir/$archive.manifest.json" "$tmp/valid-manifest"
for changes in 'del(.licenses)' '.npm = 1' '.licenses = ["LICENSE"]' '.sha256 |= ascii_upcase'; do
  jq "$changes" "$tmp/valid-manifest" > "$local_dir/$archive.manifest.json"
  must_fail publish
  [[ -z "$(ls -A "$files")" ]]
done
cp "$tmp/valid-manifest" "$local_dir/$archive.manifest.json"
echo "ok  the publisher and signer require the same manifest fields and types"

# Run the actual Actions shell steps. GitHub starts each publisher in a
# separate workspace and only supplies its own named artifact.
mkdir -p "$tmp/run/dist"
ln -s "$root/.github/workflows" "$tmp/run/.github/workflows"
cd "$tmp/run"
python3 - <<'PY'
from pathlib import Path
import yaml

for workflow, job, step in (("build-node", "plan", "decide"), ("publish-node", "publish", "publish")):
    doc = yaml.safe_load(Path(f".github/workflows/{workflow}.yml").read_text())
    steps = doc["jobs"][job]["steps"]
    Path(f"{step}.sh").write_text(next(s["run"] for s in steps if s.get("id") == step))
PY
export GITHUB_OUTPUT="$tmp/outputs" GITHUB_REPOSITORY=example/builds
export NODE_VERSION="$version" REPAIR=false TARGET_ARCH=x64
cp "$local_dir/$archive"{,.sha256,.manifest.json} dist/
NODE_VERSION=v26.13.1 must_fail bash publish.sh
printf 'untrusted signature\n' > "dist/$archive.asc"
must_fail bash publish.sh
rm "dist/$archive.asc"
[[ ! -s "$GITHUB_OUTPUT" && ! -s "$files/$archive" ]]
bash publish.sh
expected="$(sha256sum < "$local_dir/$archive" | cut -d' ' -f1)"
[[ "$(cat "$GITHUB_OUTPUT")" == "sha256=$expected" ]]
echo "ok  only this version's tested digest reaches its signing job"

# A second version stops after the tar upload. Its empty signing output must
# have no bearing on the approval already emitted for the first version.
other=v22.21.1
other_archive="node-$other-linux-x64.tar.xz"
printf '200\n' > "$RELEASE_FIXTURE_DIR/node-$other.http"
printf '{"assets":[]}\n' > "$RELEASE_FIXTURE_DIR/node-$other.json"
pack_asset dist "$other" 'previously tested'
other_hash="$(sha256sum < "dist/$other_archive" | cut -d' ' -f1)"
NODE_VERSION="$other" GITHUB_OUTPUT="$tmp/other" FAIL_UPLOAD="$other_archive.sha256" must_fail bash publish.sh
[[ ! -s "$tmp/other" && -s "$files/$other_archive" && "$(cat "$GITHUB_OUTPUT")" == "sha256=$expected" ]]
echo "ok  a failed second publisher cannot suppress another version's signing input"

# The real plan step must keep a repair out of the compile matrix.
# Stub only the external platform lookup in the copied fixture.
mv .github/scripts/check-platform-updates.py .github/scripts/fixture_platform.py
cat > .github/scripts/check-platform-updates.py <<'PY'
import os
import fixture_platform as review

assert "GITHUB_TOKEN" not in os.environ and "GH_TOKEN" not in os.environ
review.check = lambda: int(os.environ.get("PLATFORM_STATUS", "0"))
review.main()
PY
printf '[{"version":"%s","files":["src"]},{"version":"%s","files":["src"]}]\n' \
  "$version" "$other" > "$tmp/index.json"
run_decide() (
  export REPO_PRIVATE=false NODE_VERSION='' MAJOR_INPUT=all DEFAULT_BRANCH=main GITHUB_EVENT_NAME=schedule
  export GITHUB_REF=refs/heads/main GITHUB_OUTPUT="$tmp/plan" RUNNER_TEMP="$tmp"
  export GITHUB_STEP_SUMMARY="${GITHUB_STEP_SUMMARY:-$tmp/summary}"
  : > "$GITHUB_OUTPUT"
  # Inject just the fixture index into the regular release CLI.
  # shellcheck disable=SC2329  # Invoked by the sourced workflow step.
  bash() { command bash "$@" --index "$tmp/index.json"; }
  # shellcheck disable=SC1091
  source ./decide.sh
)
run_decide > "$tmp/plan.log" 2>&1
grep -Fxq "versions=[{\"version\":\"$other\",\"arch\":\"arm64\"},{\"version\":\"$version\",\"arch\":\"arm64\"}]" "$tmp/plan"
for v in "$version" "$other"; do
  pack_asset dist "$v" 'arm64 release' arm64
  TARGET_ARCH=arm64 NODE_VERSION="$v" GITHUB_OUTPUT="$tmp/$v.arm" bash publish.sh
  [[ "$(< "$tmp/$v.arm")" == "sha256=$(awk '{print $1}' "dist/node-$v-linux-arm64.tar.xz.sha256")" ]]
done
run_decide > "$tmp/plan.log" 2>&1
grep -Fxq 'has_work=false' "$tmp/plan"
grep -Fxq 'versions=[]' "$tmp/plan"
grep -Fxq "releases=[{\"version\":\"$other\",\"arch\":\"x64\",\"repair\":true}]" "$tmp/plan"
grep -Fq 'missing signing assets' "$tmp/plan.log"
echo "ok  a metadata-only repair skips compilation and missing signatures stay visible"

printf '404\n' > "$RELEASE_FIXTURE_DIR/node-v26.0.0.http"
jq '. + [{"version":"v26.0.0","files":["src"]}]' "$tmp/index.json" > "$tmp/mixed"
mv "$tmp/mixed" "$tmp/index.json"
run_decide > "$tmp/plan.log" 2>&1
grep -Fxq 'has_work=true' "$tmp/plan"
grep -Fxq 'versions=[{"version":"v26.0.0","arch":"x64"},{"version":"v26.0.0","arch":"arm64"}]' "$tmp/plan"
sed -n 's/^releases=//p' "$tmp/plan" | jq -e --arg v "$other" '
  length == 3 and
  ([.[] | select(.repair)] == [{version:$v,arch:"x64",repair:true}]) and
  ([.[] | select(.version=="v26.0.0") | .arch] == ["x64","arm64"])
' >/dev/null
echo "ok  a mixed plan builds only the new version and repairs the partial release independently"

PLATFORM_STATUS=2 GITHUB_STEP_SUMMARY="$tmp/held" run_decide > "$tmp/plan.log" 2>&1
grep -Fxq 'has_work=false' "$tmp/plan"
grep -Fxq 'versions=[]' "$tmp/plan"
grep -Fxq "finalize=[\"$other\"]" "$tmp/plan"
grep -Fxq "releases=[{\"version\":\"$other\",\"arch\":\"x64\",\"repair\":true}]" "$tmp/plan"
grep -Fq 'v26.0.0 x64","v26.0.0 arm64"]' "$tmp/plan"
grep -Fq 'Builds on hold' "$tmp/held"
echo "ok  platform changes defer both new builds without losing unrelated repairs"

# Recovery metadata never flows into the publish/sign matrix. A failed
# release is deferred while unrelated repairs and existing errors survive.
mkdir "$tmp/prior"
cat > "$tmp/prior/gh" <<'MOCK'
#!/usr/bin/env bash
set -eu
[[ "$1 $2 $3" == 'api --paginate --slurp' ]]
sha=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
case "$4" in
  repos/example/builds/actions/workflows/build-node.yml/runs\?*)
    jq -cn --arg sha "$sha" '[{workflow_runs:[{id:12,head_sha:$sha,head_branch:"main",
      status:"completed",conclusion:"failure",event:"schedule",path:".github/workflows/build-node.yml",
      head_repository:{full_name:"example/builds"},repository:{full_name:"example/builds"}}]}]' ;;
  repos/example/builds/actions/runs/12/jobs\?*)
    jq -cn --arg sha "$sha" '[{jobs:[{name:"Compile v26.0.0 (x64)",conclusion:"success"},
      {name:"Release v26.0.0 (x64) / publish",conclusion:"failure"}]
      | map(. + {run_id:12,head_sha:$sha,run_attempt:1})}]' ;;
  repos/example/builds/actions/runs/12/artifacts\?*)
    jq -cn --arg sha "$sha" '[{artifacts:[{name:"node-v26.0.0-linux-x64",expired:false,size_in_bytes:3,
      expires_at:"2099-01-01T00:00:00Z",workflow_run:{id:12,head_sha:$sha,head_branch:"main",
      repository_id:1,head_repository_id:1}}]}]' ;;
  *) exit 1 ;;
esac
MOCK
chmod +x "$tmp/prior/gh"
PATH="$tmp/prior:$PATH" CHECK_RECOVERY=true GITHUB_RUN_ID=13 GITHUB_STEP_SUMMARY="$tmp/summary" \
  run_decide > "$tmp/plan.log" 2>&1
grep -Fxq 'versions=[]' "$tmp/plan"
grep -Fxq "finalize=[\"$other\"]" "$tmp/plan"
grep -Fxq "releases=[{\"version\":\"$other\",\"arch\":\"x64\",\"repair\":true}]" "$tmp/plan"
grep -Fq 'v26.0.0 x64","v26.0.0 arm64"]' "$tmp/plan"
grep -Fq 'gh run rerun 12 --failed --repo example/builds' "$tmp/summary"
echo "ok  failed releases with retained builds leave the matrix and preserve unrelated repairs"

# A bad x64 checksum or a failed release lookup must leave the other
# architecture and the completely unrelated major in the matrix.
cp "$files/$archive.sha256" "$tmp/valid-sha"
printf 'conflict\n' > "$files/$archive.sha256"
printf '503\n' > "$RELEASE_FIXTURE_DIR/node-$other.http"
run_decide > "$tmp/plan.log" 2>&1
grep -Fxq 'versions=[{"version":"v26.0.0","arch":"x64"},{"version":"v26.0.0","arch":"arm64"}]' "$tmp/plan"
grep -Fxq "failures=[\"$other x64\",\"$other arm64\",\"$version x64\",\"$version arm64\"]" "$tmp/plan"
grep -Fq 'checksum mismatch' "$tmp/plan.log"
grep -Fq 'HTTP 503' "$tmp/plan.log"
printf '200\n' > "$RELEASE_FIXTURE_DIR/node-$other.http"
for suffix in asc pub.asc asc.sigstore.json; do
  printf 'present for planning\n' > "dist/$arm.$suffix"
  "$GH_BIN" release upload "$tag" "dist/$arm.$suffix"
done
run_decide > "$tmp/plan.log" 2>&1
grep -Fxq "failures=[\"$other arm64\",\"$version x64\"]" "$tmp/plan"
grep -Fq "present: $version already has verified full $arm" "$tmp/plan.log"
grep -Fq '"arch":"x64","repair":true' "$tmp/plan"
cp "$tmp/valid-sha" "$files/$archive.sha256"
echo "ok  plan isolates a checksum conflict and 503 without losing healthy work"

# Repair is against the remote archive even when another build exists.
pack_asset dist "$other" 'different rebuild'
NODE_VERSION="$other" REPAIR=true GITHUB_OUTPUT="$tmp/other" must_fail bash publish.sh
grep -Fq 'original smoke-tested SHA-256' "$tmp/rejected.err"
[[ ! -s "$tmp/other" && "$(jq -r .sha256 "$files/$other_archive.manifest.json")" == "$other_hash" ]]
[[ "$(awk '{print $1}' "$files/$other_archive.sha256")" == "$other_hash" ]]
NODE_VERSION="$other" GITHUB_OUTPUT="$tmp/other" must_fail bash publish.sh
[[ ! -s "$tmp/other" ]]
echo "ok  neither metadata repair nor a different rebuild can authorize the old archive"

# An exact retry of the original tested artifact is still eligible.
cp "$files/$other_archive"{,.sha256,.manifest.json} dist/
NODE_VERSION="$other" GITHUB_OUTPUT="$tmp/other" bash publish.sh
[[ "$(cat "$tmp/other")" == "sha256=$other_hash" ]]
for suffix in asc pub.asc asc.sigstore.json; do
  printf 'existing signing asset\n' > "dist/$other_archive.$suffix"
  "$GH_BIN" release upload "node-$other" "dist/$other_archive.$suffix"
done
: > "$tmp/other"
NODE_VERSION="$other" REPAIR=true GITHUB_OUTPUT="$tmp/other" bash publish.sh
[[ ! -s "$tmp/other" ]]
echo "ok  identical tested bytes can resume signing while completed repairs never request a signature"

# Replay both native targets of one approved rebuild through the real Actions
# shell steps. The original package and its sidecars are separate assets.
revision="$version-r2"
policy=.github/scripts/release-policy.json
jq --arg node "$version" '.rebuilds = {($node): 2}' "$policy" > "$tmp/policy"
mv "$tmp/policy" "$policy"
printf '200\n' > "$RELEASE_FIXTURE_DIR/node-$revision.http"
printf '{"assets":[]}\n' > "$RELEASE_FIXTURE_DIR/node-$revision.json"
old="$(sha256sum < "$files/$archive")"
run_decide > "$tmp/plan.log" 2>&1
for platform in x64 arm64; do
  grep -Fq "{\"version\":\"$revision\",\"arch\":\"$platform\"}" "$tmp/plan"
  pack_asset dist "$revision" 'revised platform' "$platform"
  file="node-$revision-linux-$platform.tar.xz"
  NODE_VERSION="$revision" TARGET_ARCH="$platform" GITHUB_OUTPUT="$tmp/$platform" bash publish.sh
  [[ "$(cat "$tmp/$platform")" == "sha256=$(sha256sum < "dist/$file" | cut -d' ' -f1)" ]]
  cmp "dist/$file" "$files/$file"
done
NODE_VERSION="$version" GITHUB_OUTPUT="$tmp/blocked" must_fail bash publish.sh
[[ "$(sha256sum < "$files/$archive")" == "$old" && ! -s "$tmp/blocked" ]]
echo "ok  approved rebuilds authorize two new archives while protecting the previous release"


# Exercise draft creation and discovery with the same gh front end that the
# hosted shell and Python steps share. Reject any attempt to use a live API.
mkdir -p "$tmp/bin"
printf '#!/bin/sh\nexit 86\n' > "$tmp/bin/curl"
cat > "$tmp/bin/sleep" <<'MOCK'
#!/bin/sh
echo "$1" >> delays
MOCK
cat > "$tmp/bin/gh" <<'MOCK'
#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
state = Path("fake-drafts.json")
release = json.loads(state.read_text()) if state.exists() else None
if args[:3] == ["api", "--paginate", "--slurp"]:
    page = [release] if release else []
    if release:
        with Path("reads").open("a") as log:
            print(release["id"], file=log)
        if len(Path("reads").read_text().splitlines()) <= int(os.getenv("HIDE_READS", "0")):
            page = []
        elif os.getenv("READ_ERROR") == "api":
            sys.exit("release list denied")
        elif os.getenv("READ_ERROR") == "duplicate":
            page *= 2
        elif os.getenv("READ_ERROR") == "foreign":
            release["target_commitish"] = "b" * 40
        elif os.getenv("READ_ERROR") == "public":
            release["draft"] = False
    print(json.dumps([page]))
    sys.exit(0)
if args[:2] == ["release", "create"]:
    with Path("creates").open("a") as log:
        print(args[2], file=log)
    assert release is None and "--draft" in args and "--latest=false" in args
    sha = args[args.index("--target") + 1]
    assert sha == os.environ["NODE_STAGE_COMMIT"]
    body = Path(args[args.index("--notes-file") + 1]).read_text()
    assert "node-v24.11.1-r2" in body and "supersedes [node-v24.11.1]" in body
    assert "github.com/nodejs/node/releases/tag/v24.11.1\n" in body
    release = {"id": 12, "tag_name": args[2], "draft": True, "prerelease": False,
               "target_commitish": sha, "body": body, "assets": []}
else:
    assert args[:2] == ["release", "upload"] and args[2] == release["tag_name"]
    assert "--clobber" not in args
    file = Path(args[3])
    assert file.name not in {a["name"] for a in release["assets"]}
    release["assets"].append({"name": file.name, "state": "uploaded",
                              "digest": "sha256:" + hashlib.sha256(file.read_bytes()).hexdigest()})
state.write_text(json.dumps(release))
MOCK
chmod +x "$tmp/bin/curl" "$tmp/bin/gh" "$tmp/bin/sleep"
(
  unset RELEASE_FIXTURE_DIR GH_BIN
  export GITHUB_TOKEN=offline-test-only PATH="$tmp/bin:$PATH"
  export NODE_STAGE_COMMIT=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  for platform in x64 arm64; do
    NODE_VERSION="$revision" TARGET_ARCH="$platform" GITHUB_OUTPUT="$tmp/staged-$platform" bash publish.sh
    cmp "$tmp/$platform" "$tmp/staged-$platform"
  done
  [[ ! -e delays && "$(< creates)" == "node-$revision" ]]
  jq -e '.draft and (.assets | length == 6)' fake-drafts.json >/dev/null
  NODE_VERSION="$revision" NODE_STAGE_COMMIT=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb must_fail bash publish.sh
  grep -q 'different build commit' "$tmp/rejected.err"
  echo "ok  both architectures use the same private draft, pinned to the tested workflow commit"

  export NODE_VERSION="$revision" GITHUB_OUTPUT="$tmp/retry-output"
  expected_delays=$'1\n2\n4\n8\n15\n30'
  reset_draft() {
    rm -f fake-drafts.json reads creates delays "$GITHUB_OUTPUT"
  }

  # The first six successful list calls after creation omit the new draft.
  reset_draft
  HIDE_READS=6 bash publish.sh
  [[ "$(< delays)" == "$expected_delays" && "$(< creates)" == "node-$revision" ]]
  cmp "$tmp/x64" "$GITHUB_OUTPUT"
  jq -e '.draft and (.assets | length == 3)' fake-drafts.json >/dev/null

  reset_draft
  HIDE_READS=7 must_fail bash publish.sh
  grep -Fq 'failed to confirm the workflow draft' "$tmp/rejected.err"
  [[ "$(< delays)" == "$expected_delays" && "$(wc -l < reads)" == 7 ]]
  [[ "$(< creates)" == "node-$revision" && ! -s "$GITHUB_OUTPUT" ]]
  jq -e '.assets == []' fake-drafts.json >/dev/null

  # Once a delayed read returns a conflict or an API error, stop immediately.
  for error in api duplicate foreign public; do
    reset_draft
    HIDE_READS=1 READ_ERROR="$error" must_fail bash publish.sh
    [[ "$(< delays)" == 1 && "$(wc -l < reads)" == 2 ]]
    [[ "$(< creates)" == "node-$revision" && ! -s "$GITHUB_OUTPUT" ]]
    jq -e '.assets == []' fake-drafts.json >/dev/null
  done
)
echo "ok  draft visibility retries are bounded and never repeat creation or bypass checks"
