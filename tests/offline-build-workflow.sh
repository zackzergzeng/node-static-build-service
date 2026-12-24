#!/usr/bin/env bash
# Offline checks for the public Node build workflow.
# Does not compile Node.js, start GitHub Actions, or publish a release.
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN GNUPGHOME

root="$(cd "$(dirname "$0")/.." && pwd)"
workflow="${root}/.github/workflows/build-node.yml"
index="${root}/tests/fixtures/node-workflow/index.json"
fail=0
stub=""
orig_path="$PATH"

cleanup() {
  [[ -n "$stub" ]] && rm -rf "$stub"
}
trap cleanup EXIT

say() { printf '%s\n' "$*"; }

ok() {
  local name="$1"
  local status=0
  shift
  # The subshell enables errexit itself. A failed assertion stops that check.
  set +e
  (set -euo pipefail; "$@")
  status=$?
  set -e
  if [[ "$status" -eq 0 ]]; then
    say "ok  ${name}"
  else
    say "FAIL ${name}" >&2
    fail=$((fail + 1))
  fi
}

stub="$(mktemp -d)"
cat > "${stub}/curl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "${CURL_LOG:?}"
exit 28
EOF
cat > "${stub}/gh" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "${GH_LOG:?}"
prev=""
for arg in "$@"; do
  if [ "$arg" = "--clobber" ]; then
    echo "refusing --clobber" >&2
    exit 97
  fi
  if [ "$prev" = "--notes-file" ]; then
    cp "$arg" "${GH_LOG}.notes"
  fi
  prev=$arg
done
exit 0
EOF
chmod 755 "${stub}/curl" "${stub}/gh"

begin_case() {
  case_dir="$(mktemp -d)"
  export CURL_LOG="${case_dir}/curl.log"
  export GH_LOG="${case_dir}/gh.log"
  : > "$CURL_LOG"
  : > "$GH_LOG"
  export PATH="${stub}:${orig_path}"
  export GH_BIN="${stub}/gh"
  export REPO_PRIVATE=false
  unset GITHUB_TOKEN GH_TOKEN RELEASE_FIXTURE_DIR WITH_NPM
}

finish_case() {
  rm -rf "$case_dir"
}

no_network() {
  [[ ! -s "$CURL_LOG" ]]
}

write_release() {
  local dir="$1" version="$2" code="$3" body="$4"
  printf '%s\n' "$code" > "${dir}/node-${version}.http"
  printf '%s\n' "$body" > "${dir}/node-${version}.json"
}

# shellcheck source=tests/package-fixture.sh
source "$root/tests/package-fixture.sh"
fixture_scripts "$root" "$stub/scripts"
script="$stub/scripts/node-release.sh"

attest_full() {
  local rel="$1" version="$2" sum="$3"
  local tar="node-${version}-linux-x64.tar.xz"
  local sha="${tar}.sha256"
  local man="node-${version}-linux-x64.tar.xz.manifest.json"
  write_release "$rel" "$version" 200 "$(jq -n --arg tar "$tar" --arg sum "sha256:$sum" \
    '{assets:[{name:$tar,state:"uploaded",digest:$sum},{name:($tar+".sha256"),state:"uploaded"},
              {name:($tar+".manifest.json"),state:"uploaded"},
              (["asc","pub.asc","asc.sigstore.json"][] as $suffix |
               {name:($tar+"."+$suffix),state:"uploaded",digest:$sum})]}')"
  mkdir -p "${rel}/files"
  printf '%s  %s\n' "${sum}" "${tar}" > "${rel}/files/${sha}"
  jq -n --arg archive "${tar}" --arg sha256 "${sum}" \
    '{distribution:"full", archive:$archive, sha256:$sha256, npm:true, npx:true,
      licenses:["LICENSE","LICENSE.npm","NOTICE"]}' \
    > "${rel}/files/${man}"
}

run_plan() {
  bash "$script" plan --repo example/node-static-build-service "$@"
}

# --- plan -----------------------------------------------------------------

test_pins_stable_versions() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err"
  mkdir -p "$rel"
  write_release "$rel" v22.21.1 404 '{"message":"Not Found"}'
  write_release "$rel" v24.11.1 200 '{"assets":[{"name":"node-v24.11.1-linux-arm64.tar.xz"}]}'
  write_release "$rel" v26.0.0 200 '{"assets":[{"name":"node-v26.0.0-linux-x64.tar.xz.sha256"}]}'
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 22,24,26 --index "$index" >"$out" 2>"$err"
  [[ "$(cat "$out")" == $'v22.21.1\nv24.11.1\nv26.0.0' ]]
  grep -qF "skip: major" "$err" && return 1
  grep -qF "build: v22.21.1 missing node-v22.21.1-linux-x64.tar.xz (release not found)" "$err"
  grep -qF "build: v24.11.1 missing node-v24.11.1-linux-x64.tar.xz" "$err"
  grep -qF "build: v26.0.0 missing node-v26.0.0-linux-x64.tar.xz" "$err"
  no_network
  finish_case
}

test_verified_full_release_skips() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err"
  local sum="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  mkdir -p "$rel"
  attest_full "$rel" v24.11.1 "$sum"
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 24 --index "$index" >"$out" 2>"$err"
  [[ ! -s "$out" ]]
  grep -qF "present: v24.11.1 already has verified full node-v24.11.1-linux-x64.tar.xz" "$err"
  no_network
  finish_case
}

test_missing_major_skips() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err"
  local only24="${case_dir}/only24.json"
  mkdir -p "$rel"
  jq '[.[] | select(.version | startswith("v26") | not)]' "$index" > "$only24"
  write_release "$rel" v22.21.1 404 '{}'
  write_release "$rel" v24.11.1 404 '{}'
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 22,24,26 --index "$only24" >"$out" 2>"$err"
  [[ "$(cat "$out")" == $'v22.21.1\nv24.11.1' ]]
  grep -qF "skip: major 26 has no stable source release" "$err"
  no_network
  finish_case
}

test_rc_only_major_skips() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err" idx="${case_dir}/rc.json"
  printf '%s\n' '[{"version":"v26.0.0-rc.1","files":["src"]}]' > "$idx"
  run_plan --majors 26 --index "$idx" >"$out" 2>"$err"
  [[ ! -s "$out" ]]
  grep -qF "skip: major 26 has no stable source release" "$err"
  no_network
  finish_case
}

test_private_skips_without_network() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err"
  export REPO_PRIVATE=true
  run_plan --majors 22,24,26 >"$out" 2>"$err"
  [[ ! -s "$out" ]]
  grep -qF "repository.private is true" "$err"
  no_network
  finish_case
}

test_private_unset_refuses() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err" status=0
  unset REPO_PRIVATE
  run_plan --majors 24 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "REPO_PRIVATE must be false" "$err"
  no_network
  finish_case
}

test_unsupported_major() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err" status=0
  run_plan --majors 25 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "unsupported major: 25" "$err"
  no_network
  finish_case
}

test_bad_index_is_not_a_skip() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err" status=0 idx="${case_dir}/bad.json"
  printf '%s\n' '{' > "$idx"
  run_plan --majors 24 --index "$idx" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "ERROR:" "$err"
  if grep -qF "skip: major" "$err"; then
    finish_case
    return 1
  fi
  no_network
  finish_case
}

test_auth_failure_is_not_missing() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err" status=0
  mkdir -p "$rel"
  write_release "$rel" v24.11.1 401 '{"message":"Bad credentials"}'
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 24 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  [[ ! -s "$out" ]]
  grep -qF "authentication or permission failure, not a missing release" "$err"
  no_network
  finish_case
}

test_server_error_is_not_missing() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err" status=0
  mkdir -p "$rel"
  write_release "$rel" v24.11.1 500 '{"message":"boom"}'
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 24 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "API failure, not a missing release" "$err"
  no_network
  finish_case
}

test_network_status_is_not_missing() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err" status=0
  mkdir -p "$rel"
  write_release "$rel" v24.11.1 000 ''
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 24 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "failed (network), not a missing release" "$err"
  no_network
  finish_case
}

test_index_download_failure_is_not_a_skip() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err" status=0
  export GITHUB_TOKEN=token-should-not-leak
  run_plan --majors 22,24,26 >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "https://nodejs.org/dist/index.json" "$err"
  grep -qF "not treating that as no stable release" "$err"
  grep -qF "https://nodejs.org/dist/index.json" "$CURL_LOG"
  if grep -qF "token-should-not-leak" "$err" "$CURL_LOG"; then
    finish_case
    return 1
  fi
  finish_case
}

test_missing_fixture_is_not_a_404() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err" status=0
  mkdir -p "$rel"
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 24 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "does not guess a missing release" "$err"
  no_network
  finish_case
}

# --- publish --------------------------------------------------------------

test_publish_creates_without_overwrite_flag() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err"
  mkdir -p "$rel" "$assets"
  write_release "$rel" v24.11.1 404 '{"message":"Not Found"}'
  pack_asset "$assets" v24.11.1 "static-node"
  export RELEASE_FIXTURE_DIR="$rel"
  export GITHUB_TOKEN=token-should-not-leak
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err"
  grep -qF -- "--latest=false" "$GH_LOG"
  grep -qF "release create node-v24.11.1" "$GH_LOG"
  grep -qF "release upload node-v24.11.1" "$GH_LOG"
  grep -qF "node-v24.11.1-linux-x64.tar.xz" "$GH_LOG"
  grep -qF "node-v24.11.1-linux-x64.tar.xz.sha256" "$GH_LOG"
  grep -qF "node-v24.11.1-linux-x64.tar.xz.manifest.json" "$GH_LOG"
  if grep -qF -- "--clobber" "$GH_LOG"; then
    finish_case
    return 1
  fi
  grep -qF "not affiliated" "${GH_LOG}.notes"
  grep -qF "cannot load native addons" "${GH_LOG}.notes"
  grep -qF "https://github.com/nodejs/node/releases/tag/v24.11.1" "${GH_LOG}.notes"
  if grep -qF "token-should-not-leak" "$GH_LOG" "$err" "${GH_LOG}.notes"; then
    finish_case
    return 1
  fi
  no_network
  finish_case
}

test_publish_skips_existing_assets() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err"
  mkdir -p "$rel" "$assets"
  pack_asset "$assets" v24.11.1 "static-node"
  attest_full "$rel" v24.11.1 "$(awk '{print $1}' "$assets/node-v24.11.1-linux-x64.tar.xz.sha256")"
  export RELEASE_FIXTURE_DIR="$rel"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err"
  [[ ! -s "$GH_LOG" ]]
  grep -qF "not overwriting" "$err"
  no_network
  finish_case
}

test_publish_partial_upload_and_missing_sha() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$rel" "$assets"
  write_release "$rel" v22.21.1 200 '{"assets":[{"name":"node-v22.21.1-linux-x64.tar.xz"}]}'
  pack_asset "$assets" v22.21.1 "static-node"
  rm -f "${assets}/node-v22.21.1-linux-x64.tar.xz.sha256"
  export RELEASE_FIXTURE_DIR="$rel"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v22.21.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  [[ ! -s "$GH_LOG" ]]
  grep -qF "will not be overwritten" "$err"
  no_network
  finish_case
}

test_publish_uploads_only_missing_sha() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$rel" "$assets"
  write_release "$rel" v22.21.1 200 '{"assets":[{"name":"node-v22.21.1-linux-x64.tar.xz"}]}'
  pack_asset "$assets" v22.21.1 "static-node"
  export RELEASE_FIXTURE_DIR="$rel"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v22.21.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  [[ ! -s "$GH_LOG" ]]
  grep -qF "will not be overwritten" "$err"
  no_network
  finish_case
}

test_publish_refuses_existing_signature() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err"
  mkdir -p "$rel" "$assets"
  write_release "$rel" v24.11.1 404 '{}'
  pack_asset "$assets" v24.11.1 "static-node"
  printf '%s\n' "signature" > "${assets}/node-v24.11.1-linux-x64.tar.xz.asc"
  export RELEASE_FIXTURE_DIR="$rel"
  if bash "$script" publish --repo example/node-static-build-service \
    --version v24.11.1 --assets-dir "$assets" >"${case_dir}/out" 2>"$err"; then return 1; fi
  grep -qF "refusing a supplied signature" "$err"
  [[ ! -s "$GH_LOG" ]]
  no_network
  finish_case
}

test_publish_checksum_mismatch_before_github() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$rel" "$assets"
  write_release "$rel" v24.11.1 404 '{}'
  pack_asset "$assets" v24.11.1 "static-node"
  printf '%s\n' "0000000000000000000000000000000000000000000000000000000000000000  node-v24.11.1-linux-x64.tar.xz" \
    > "${assets}/node-v24.11.1-linux-x64.tar.xz.sha256"
  export RELEASE_FIXTURE_DIR="$rel"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "checksum mismatch" "$err"
  [[ ! -s "$GH_LOG" ]]
  no_network
  finish_case
}

test_publish_missing_tarball_does_not_create() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$rel" "$assets"
  write_release "$rel" v24.11.1 404 '{}'
  export RELEASE_FIXTURE_DIR="$rel"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "local tarball missing" "$err"
  grep -qF "release was not created" "$err"
  [[ ! -s "$GH_LOG" ]]
  no_network
  finish_case
}

test_publish_private_refuses() {
  begin_case
  local assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$assets"
  pack_asset "$assets" v24.11.1 "static-node"
  export REPO_PRIVATE=true
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "refusing to publish: repository.private is true" "$err"
  [[ ! -s "$GH_LOG" ]]
  no_network
  finish_case
}

test_publish_live_without_token_does_not_call_github() {
  begin_case
  local assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$assets"
  pack_asset "$assets" v24.11.1 "static-node"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "GITHUB_TOKEN is required" "$err"
  [[ ! -s "$GH_LOG" ]]
  no_network
  finish_case
}

test_publish_lookup_failure_does_not_create() {
  begin_case
  local assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$assets"
  pack_asset "$assets" v24.11.1 "static-node"
  export GITHUB_TOKEN=token-should-not-leak
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "not a missing release" "$err"
  [[ ! -s "$GH_LOG" ]]
  grep -qF "api.github.com/repos/example/node-static-build-service/releases/tags/node-v24.11.1" "$CURL_LOG"
  if grep -qF "token-should-not-leak" "$CURL_LOG" "$err"; then
    finish_case
    return 1
  fi
  finish_case
}

# --- workflow file --------------------------------------------------------

test_workflow_shape() {
  python3 - "$workflow" "$script" <<'PY'
import json
import re
import sys
from pathlib import Path
import yaml

workflow, script = sys.argv[1:]

class Loader(yaml.SafeLoader):
    pass

for key, resolvers in list(Loader.yaml_implicit_resolvers.items()):
    Loader.yaml_implicit_resolvers[key] = [
        item for item in resolvers if item[0] != "tag:yaml.org,2002:bool"
    ]

with open(workflow, encoding="utf-8") as fh:
    raw = fh.read()
    fh.seek(0)
    doc = yaml.load(fh, Loader=Loader)

text = raw
if "--clobber" in text:
    raise SystemExit("workflow contains --clobber")
if "secrets." in text:
    raise SystemExit("workflow references a stored secret")
on = doc["on"]
if set(on) != {"workflow_dispatch", "schedule", "push", "pull_request"}:
    raise SystemExit(f"triggers are {list(on)}")
if on["push"] != {"branches": ["main"], "paths": [".github/workflows/build-node.yml"]}:
    raise SystemExit("push release checks should run only when main receives the workflow")
if on["schedule"] != [{"cron": "15 4 * * *"}]:
    raise SystemExit(f"unexpected schedule: {on['schedule']}")
major = on["workflow_dispatch"]["inputs"]["major"]
if major["default"] != "all":
    raise SystemExit("major default is not all")
policy = json.loads(Path(workflow).parents[1].joinpath("scripts/release-policy.json").read_bytes())
if major["options"] != ["all", *map(str, policy["tracked_majors"])]:
    raise SystemExit(f"major options must match release-policy.json: {major['options']}")

if doc["permissions"] != {}:
    raise SystemExit(f"workflow permissions are {doc['permissions']}")
if doc["concurrency"]["cancel-in-progress"] != "${{ github.event_name == 'pull_request' }}":
    raise SystemExit("only superseded PR verification runs may be canceled")
if doc["concurrency"]["group"] != (
    "build-node-${{ github.repository }}-${{ github.ref }}-"
    "${{ (github.event_name == 'pull_request' || inputs.node_version) && 'verify' || 'release' }}"
):
    raise SystemExit("fixed-version builds and scheduled releases must queue separately per ref")

jobs = dict(doc["jobs"])
native = jobs.pop("native")
if (on["pull_request"] or native["name"] != "Native build verification" or
        native["needs"] != ["plan", "compile"] or native["permissions"] != {} or
        "always()" not in native["if"] or "github.event_name == 'pull_request'" not in native["if"]):
    raise SystemExit("the native status must run after both jobs including failures and docs-only PRs")
if "github.event.pull_request.head.repo.full_name == github.repository" not in jobs["plan"]["if"]:
    raise SystemExit("the PR verification job must only run for same-repository changes")
if "github.event_name != 'pull_request'" not in jobs["release"]["if"]:
    raise SystemExit("PR verification may not publish")
resolve = next(step for step in jobs["plan"]["steps"] if step.get("id") == "decide")
if "node_policy.py regression" not in resolve["run"]:
    raise SystemExit("PR regression build must use the original failing Node version")
if list(jobs) != ["plan", "compile", "release", "finalize", "audit", "builders", "advisories", "timings"]:
    raise SystemExit(f"jobs are {list(jobs)}")
timings = jobs["timings"]
if (timings["permissions"] != {"contents": "read", "actions": "read"} or
        timings["needs"] != ["plan", "compile", "release"] or
        "github.event.repository.private == false" not in timings["if"] or
        "needs.plan.result != 'skipped'" not in timings["if"] or
        timings.get("continue-on-error") != "true"):
    raise SystemExit("timing reports must be optional and read-only for public builds")

def run_text(job):
    parts = []
    for step in job["steps"]:
        if "run" in step:
            parts.append(step["run"])
    return "\n".join(parts)

release = jobs["release"]
sign_permissions = {"contents": "write", "id-token": "write", "attestations": "write"}
if (release["uses"] != "./.github/workflows/publish-node.yml" or "secrets" in release or
        release["permissions"] != sign_permissions or
        str(release["strategy"]["fail-fast"]).lower() != "false" or
        "needs.plan.outputs.releases" not in release["strategy"]["matrix"]["include"] or
        release["with"] != {"version": "${{ matrix.version }}", "arch": "${{ matrix.arch }}",
                            "repair": "${{ matrix.repair }}"}):
    raise SystemExit("each planned version needs an independent release")
publish_text = Path(workflow).with_name("publish-node.yml").read_text()
publish_doc = yaml.load(publish_text, Loader=Loader)
publish = publish_doc["jobs"]["publish"]
sign = publish_doc["jobs"]["sign"]
provenance = publish_doc["jobs"]["provenance"]
if (set(publish_doc["on"]) != {"workflow_call"} or publish_doc["permissions"] != {} or
        set(publish_doc["jobs"]) != {"publish", "sign", "provenance"} or "secrets." in publish_text or
        publish["permissions"] != {"contents": "write"} or
        "github.event.repository.private == false" not in publish["if"] or
        "github.event_name != 'pull_request'" not in publish["if"] or
        "!github.event.inputs.node_version" not in publish["if"] or
        "build-node.yml@refs/heads/main" not in publish["if"]):
    raise SystemExit("publisher must be isolated, gated, and unable to issue attestations")
download = next(step for step in publish["steps"] if step.get("uses","").startswith("actions/download-artifact@"))
if (download["with"].get("name") != "node-${{ inputs.version }}-linux-${{ inputs.arch }}" or
        "inputs.version" not in publish["concurrency"]["group"] or
        "inputs.arch" in publish["concurrency"]["group"] or
        "!inputs.repair" not in download["if"]):
    raise SystemExit("a publisher must download only its own tested artifact")
if (sign["permissions"] != sign_permissions or sign["needs"] != "publish" or
        sign["uses"] != "./.github/workflows/sign-node.yml" or "secrets" in sign or
        "needs.publish.result == 'success'" not in sign["if"] or
        "needs.publish.outputs.sha256 != ''" not in sign["if"] or
        sign["with"] != {"version": "${{ inputs.version }}", "arch": "${{ inputs.arch }}",
                         "sha256": "${{ needs.publish.outputs.sha256 }}"}):
    raise SystemExit("signing must follow its own successful publish with a tested digest")
if (provenance["permissions"] != {**sign_permissions, "contents": "read"} or
        provenance["needs"] != "publish" or "!inputs.repair" not in provenance["if"] or
        "needs.publish.outputs.sha256 != ''" not in provenance["if"] or
        provenance["env"]["ARCHIVE"] != download["with"]["name"] + ".tar.xz" or
        "gh attestation verify" not in run_text(provenance)):
    raise SystemExit("only packages tested and published in this run can receive provenance")
sign_text = Path(workflow).with_name("sign-node.yml").read_text()
sign_doc = yaml.load(sign_text, Loader=Loader)
sign_job = sign_doc["jobs"]["sign"]
if (set(sign_doc["on"]) != {"workflow_call", "workflow_dispatch"} or
        sign_doc["permissions"] != {} or sign_job["permissions"] != sign_permissions or
        "secrets." in sign_text or "pull_request" in sign_text or
        "github.event.repository.private == false" not in sign_job["if"] or
        "github.ref == 'refs/heads/main'" not in sign_job["if"]):
    raise SystemExit("signing workflow must be isolated and limited to public main")
if jobs["plan"]["permissions"] != {"contents": "read", "actions": "read"}:
    raise SystemExit("plan is not read-only")
finalize = jobs["finalize"]
if (finalize["permissions"] != {"contents": "write", "attestations": "read"} or
        finalize["needs"] != ["plan", "release"] or
        any(guard not in finalize["if"] for guard in (
            "!cancelled()", "needs.release.result != 'skipped'", "github.event.repository.private == false",
            "github.ref == 'refs/heads/main'", "github.event.repository.default_branch == 'main'",
            "github.event_name != 'pull_request'", "!inputs.node_version")) or
        "sign-node.py finalize" not in run_text(finalize) or
        "NODE_STAGE_COMMIT" not in publish_text or "NODE_STAGE_COMMIT" not in sign_text):
    raise SystemExit("finalization must be limited to approved builds of the public default branch")
audit = jobs["audit"]
if (audit["permissions"] != {"contents": "read", "attestations": "read"} or
        audit["needs"] != ["plan", "release", "finalize"] or "!cancelled()" not in audit["if"] or
        "github.event_name != 'pull_request'" not in audit["if"] or "!inputs.node_version" not in audit["if"] or
        "needs.plan.outputs.failures" not in text or "sign-node.py audit" not in run_text(audit) or
        "--error-list" not in run_text(jobs["plan"])):
    raise SystemExit("release failures must be reported independently in a read-only job")
builders, advisories = jobs["builders"], jobs["advisories"]
for job in (builders, advisories):
    if (job["permissions"] != {"contents": "read"} or job.get("continue-on-error") != "true" or
            "github.repository == 'zackzergzeng/node-static-build-service'" not in job["if"]):
        raise SystemExit("advisory reports must be optional, read-only and confined to this repository")
if ("github.event_name != 'pull_request'" not in builders["if"] or "!inputs.node_version" not in builders["if"]
        or "github.ref == 'refs/heads/main'" not in builders["if"]
        or builders["strategy"]["matrix"]["arch"] != ["x64", "arm64"]
        or builders["runs-on"] != jobs["compile"]["runs-on"]
        or "--network none --read-only" not in run_text(builders)):
    raise SystemExit("inspect current builders only on native public release runners")
verified = next(step for step in audit["steps"] if step.get("id") == "verified")
handoff = audit["steps"][-1]
if (verified.get("continue-on-error") or "--components" not in verified["run"] or
        "steps.verified.outcome == 'success'" not in handoff["if"] or handoff.get("continue-on-error") != "true" or
        advisories["needs"] != ["audit", "builders"] or "needs.audit.result == 'success'" not in advisories["if"]
        or "dependency_review.py" not in run_text(advisories)
        or handoff["with"]["name"] != advisories["steps"][1]["with"]["name"]
        or "github.run_attempt" not in handoff["with"]["name"]):
    raise SystemExit("only hand off successfully audited data within the same attempt")
if any(set(jobs[name].get("needs", [])) & {"builders", "advisories"}
       for name in ("plan", "compile", "release", "finalize", "audit")):
    raise SystemExit("advisory services must never gate publication or verification")
if jobs["compile"]["permissions"] != {"contents": "read"}:
    raise SystemExit("compile is not read-only")
if jobs["compile"]["timeout-minutes"] != 300:
    raise SystemExit("compile timeout is not 300 minutes")
if not (60 <= jobs["compile"]["timeout-minutes"] <= 360):
    raise SystemExit("compile timeout is outside the hosted limit")
if str(jobs["compile"]["strategy"]["fail-fast"]).lower() != "false":
    raise SystemExit("compile matrix fail-fast is not false")
if "github.event.repository.private == false" not in jobs["compile"]["if"]:
    raise SystemExit("compile is missing the public guard")
if "github.event.repository.private == false" not in jobs["release"]["if"]:
    raise SystemExit("release is missing the public guard")
if "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)" not in jobs["release"]["if"]:
    raise SystemExit("release is missing the default branch guard")
if "!inputs.node_version" not in jobs["release"]["if"]:
    raise SystemExit("pinned regression builds may publish")

ci = yaml.load(Path(workflow).with_name("ci.yml").read_text(), Loader=Loader)
custom = yaml.load(Path(workflow).with_name("custom-deps.yml").read_text(), Loader=Loader)
integration = custom["jobs"]["integration"]
if (custom["permissions"] != {"contents": "read"} or "permissions" in integration or
        integration["strategy"]["matrix"]["arch"] != ["x64", "arm64"] or
        "custom-integration.sh" not in run_text(integration) or
        "check-and-build.sh --config" not in run_text(integration) or
        any(item in run_text(integration) for item in ("PUBLISH_GITHUB_REPO", "SIGN_KEY_ID", "secrets."))):
    raise SystemExit("custom compilation must run on both architectures without publishing")
if ci["permissions"] != {"contents": "read"}:
    raise SystemExit("CI needs only read access")
for job in [*jobs.values(), publish, sign, sign_job, provenance, integration, *ci["jobs"].values()]:
    for step in job.get("steps", []):
        if "uses" in step and not re.fullmatch(r".+@[0-9a-f]{40}", step["uses"]):
            raise SystemExit(f"unversioned action: {step['uses']}")
        if step.get("uses", "").startswith("actions/checkout"):
            if str(step["with"]["persist-credentials"]).lower() != "false":
                raise SystemExit("checkout persists credentials")
        if step.get("uses", "").startswith("actions/upload-artifact"):
            if step["with"].get("retention-days") != 7:
                raise SystemExit("artifact retention is not 7 days")

compile_run = run_text(jobs["compile"])
docker_at = compile_run.index("docker build")
run_at = compile_run.index("docker run")
unset_at = compile_run.index("unset GH_TOKEN GITHUB_TOKEN")
if not (unset_at < docker_at < run_at):
    raise SystemExit("credentials are not cleared before docker")
docker_block = compile_run[run_at:]
for forbidden in ("GH_TOKEN", "GITHUB_TOKEN", "PUBLISH_GITHUB_REPO", "secrets."):
    if forbidden in docker_block:
        raise SystemExit(f"docker run block contains {forbidden}")
if "-e NODE_VERSION" not in docker_block or "check-and-build.sh" not in docker_block:
    raise SystemExit("compile does not pin NODE_VERSION into check-and-build.sh")
if "nodejs.org" in compile_run:
    raise SystemExit("compile resolves versions again")

def step_env(job, step_name):
    for step in job["steps"]:
        if step.get("name") == step_name:
            return step.get("env") or {}
    raise SystemExit(f"missing step {step_name}")

token_expr = "${{ github.token }}"
plan_env = step_env(jobs["plan"], "Resolve missing public releases")
release_env = step_env(publish, "Publish missing assets")
if plan_env.get("GITHUB_TOKEN") != token_expr:
    raise SystemExit("plan step does not pass github.token")
if release_env.get("GITHUB_TOKEN") != token_expr:
    raise SystemExit("publish step does not pass github.token")
for step in jobs["compile"]["steps"]:
    if "GITHUB_TOKEN" in (step.get("env") or {}) or "GH_TOKEN" in (step.get("env") or {}):
        raise SystemExit("compile step env maps a GitHub token")

plan_run = run_text(jobs["plan"])
if "docker run" in plan_run or "release upload" in plan_run:
    raise SystemExit("plan job builds or publishes")
release_run = run_text(publish)
if "docker" in release_run:
    raise SystemExit("release job starts docker")
if "fromJson(needs.plan.outputs.versions)" not in text:
    raise SystemExit("compile does not pin the planned versions")
if "WITHOUT_NPM=0" not in docker_block or "WITHOUT_COREPACK=0" not in docker_block:
    raise SystemExit("workflow does not pin the canonical full build")
if ("--arch all" not in plan_run or "ubuntu-24.04-arm" not in jobs["compile"]["runs-on"] or
        "arm64:aarch64" not in compile_run or "process.arch" not in compile_run or
        sign_job["env"]["NODE_ARCH"] != "${{ inputs.arch }}"):
    raise SystemExit("both architectures need native builds, runtime checks and signing")
if "node-${NODE_VERSION}-linux-${TARGET_ARCH}.tar.xz" not in compile_run:
    raise SystemExit("compile does not use the canonical archive name")
if "linux-x64-full" in text or "linux-x64-local" in text:
    raise SystemExit("workflow offers a non-canonical asset name")
if ".manifest.json" not in compile_run:
    raise SystemExit("compile does not keep the full-distribution manifest")
if not all(term in compile_run for term in ("node_inventory.py", "node-smoke.js", "BUILDER_REVISION")):
    raise SystemExit("verify the installed dependencies and run runtime tests before upload")
if "--latest=false" not in open(script, encoding="utf-8").read():
    raise SystemExit("publish script dropped --latest=false")
print("workflow shape ok")
PY
}

test_node_version_pin_still_exists() {
  grep -q 'NODE_VERSION' "${root}/check-and-build.sh"
}

test_old_asset_requires_manual_migration() {
  begin_case
  local rel="${case_dir}/rel" out="${case_dir}/out" err="${case_dir}/err" status=0
  mkdir -p "$rel"
  write_release "$rel" v24.11.1 200 '{"assets":[{"name":"node-v24.11.1-linux-x64.tar.xz"}]}'
  export RELEASE_FIXTURE_DIR="$rel"
  run_plan --majors 24 --index "$index" >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  [[ ! -s "$out" ]]
  grep -qF "existing node-v24.11.1-linux-x64.tar.xz is not a verified full distribution and will not be overwritten" "$err"
  no_network
  finish_case
}

test_configure_args_follow_upstream_help() {
  begin_case
  local out="${case_dir}/out" err="${case_dir}/err" status=0
  local build="${root}/check-and-build.sh"
  local old_help new_help
  old_help=$'  --enable-static    build as static library\n  --without-npm    do not install npm\n  --without-corepack    do not install the bundled Corepack\n'
  new_help=$'  --without-npm    do not install npm\n  --with-corepack    do install the bundled Corepack\n'
  printf '%s' "$old_help" | WITHOUT_NPM=0 WITHOUT_COREPACK=0 bash "$build" --select-configure-args >"$out"
  [[ "$(cat "$out")" == $'--enable-static\n--fully-static' ]]
  printf '%s' "$old_help" | WITHOUT_COREPACK=1 bash "$build" --select-configure-args >"$out"
  [[ "$(cat "$out")" == $'--enable-static\n--fully-static\n--without-corepack' ]]
  printf '%s' "$old_help" | WITHOUT_NPM=1 bash "$build" --select-configure-args >"$out"
  [[ "$(cat "$out")" == $'--enable-static\n--fully-static\n--without-npm' ]]
  printf '%s' "$new_help" | WITHOUT_COREPACK=0 WITHOUT_NPM=0 bash "$build" --select-configure-args >"$out"
  [[ "$(cat "$out")" == '--fully-static' ]]
  printf '%s' "$new_help" | WITHOUT_COREPACK=1 bash "$build" --select-configure-args >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "WITHOUT_COREPACK=1 is not supported" "$err"
  [[ "$(WITHOUT_NPM=0 WITHOUT_COREPACK=0 bash "$build" --print-distribution)" == "canonical" ]]
  [[ "$(WITHOUT_NPM=1 bash "$build" --print-distribution)" == "local" ]]
  [[ "$(WITHOUT_COREPACK=1 bash "$build" --print-distribution)" == "local" ]]
  status=0
  WITH_NPM=0 bash "$build" --print-distribution >"$out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "WITH_NPM is not supported" "$err"
  finish_case
}

test_package_layout_smoke() {
  begin_case
  local pkg="${case_dir}/pkg" out="${case_dir}/out" file
  local -a check=(bash "${root}/check-and-build.sh" --check-package-layout "$pkg")
  export DATA_DIR="${case_dir}/data" WITHOUT_NPM=0
  write_package_tree "$pkg" notice
  printf 'upstream README\n' > "$pkg/README.md"
  printf 'upstream changelog\n' > "$pkg/CHANGELOG.md"
  "${check[@]}" > "$out" 2>&1
  for file in README.md CHANGELOG.md LICENSE.npm; do
    mv "$pkg/$file" "$pkg/saved"
    if "${check[@]}" > "$out" 2>&1; then return 1; fi
    grep -Fq "$file" "$out"
    mv "$pkg/saved" "$pkg/$file"
  done
  chmod a-x "$pkg/lib/node_modules/npm/bin/npx-cli.js"
  if "${check[@]}" > "$out" 2>&1; then return 1; fi
  grep -Fq "non-executable CLI" "$out"
  no_network
  finish_case
}

test_incomplete_full_archive_is_not_published() {
  begin_case
  local rel="${case_dir}/rel" assets="${case_dir}/assets" err="${case_dir}/err" status=0
  mkdir -p "$rel" "$assets"
  write_release "$rel" v24.11.1 404 '{}'
  printf 'not a package\n' > "${assets}/node-v24.11.1-linux-x64.tar.xz"
  export RELEASE_FIXTURE_DIR="$rel"
  bash "$script" publish \
    --repo example/node-static-build-service \
    --version v24.11.1 \
    --assets-dir "$assets" >"${case_dir}/out" 2>"$err" || status=$?
  [[ "$status" -ne 0 ]]
  grep -qF "full archive is not a readable tar.xz" "$err"
  [[ ! -s "$GH_LOG" ]]
  no_network
  finish_case
}

ok "pins stable full versions and ignores rc, non-src, and arm64 assets" test_pins_stable_versions
ok "a verified full release is not built again" test_verified_full_release_skips
ok "a major that is not in the index is skipped" test_missing_major_skips
ok "a major that only has a release candidate is skipped" test_rc_only_major_skips
ok "a private repository skips planning without network" test_private_skips_without_network
ok "an unset public flag refuses to plan" test_private_unset_refuses
ok "majors other than 22, 24, and 26 are rejected" test_unsupported_major
ok "a broken index is an error, not a clean skip" test_bad_index_is_not_a_skip
ok "HTTP 401 is an auth failure, not a missing release" test_auth_failure_is_not_missing
ok "HTTP 500 is an API failure, not a missing release" test_server_error_is_not_missing
ok "a network status is not a missing release" test_network_status_is_not_missing
ok "an index download failure names the network and leaks no token" test_index_download_failure_is_not_a_skip
ok "a missing offline fixture is not treated as HTTP 404" test_missing_fixture_is_not_a_404
ok "a missing release is created without an overwrite flag" test_publish_creates_without_overwrite_flag
ok "assets that already exist are not uploaded again" test_publish_skips_existing_assets
ok "an existing tar without a manifest is not given one" test_publish_partial_upload_and_missing_sha
ok "an existing tar is not attested by a later checksum upload" test_publish_uploads_only_missing_sha
ok "hosted publishing rejects an untrusted local signature" test_publish_refuses_existing_signature
ok "a checksum mismatch stops before GitHub is called" test_publish_checksum_mismatch_before_github
ok "a missing local tarball does not create a release" test_publish_missing_tarball_does_not_create
ok "publish refuses a private repository" test_publish_private_refuses
ok "publish without a token does not call GitHub" test_publish_live_without_token_does_not_call_github
ok "a failed release lookup does not create a release" test_publish_lookup_failure_does_not_create
ok "scheduled and manual builds publish only on the public default branch" test_workflow_shape
ok "check-and-build.sh still accepts a pinned NODE_VERSION" test_node_version_pin_still_exists
ok "an existing canonical tar without a manifest is not overwritten" test_old_asset_requires_manual_migration
ok "configure exclusions are explicit and Node 26 rejects WITHOUT_COREPACK" test_configure_args_follow_upstream_help
ok "fresh archives require upstream docs, licenses and executable package managers" test_package_layout_smoke
ok "a full archive without the npm tree is not published" test_incomplete_full_archive_is_not_published

if [[ "$fail" -ne 0 ]]; then
  say "${fail} check(s) failed"
  exit 1
fi
say "all offline checks passed"
