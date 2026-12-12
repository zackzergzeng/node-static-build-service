#!/usr/bin/env bash
# Exercise the real release CLI against a stateful, offline GitHub fixture.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
script="$root/.github/scripts/node-release.sh"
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

bundle() {
  local payload="$1" tree="$tmp/tree/$name" digest
  rm -rf "$tmp/tree"
  mkdir -p "$tree/bin" "$tree/lib/node_modules/npm/bin"
  printf '%s\n' "$payload" > "$tree/bin/node"
  chmod +x "$tree/bin/node"
  printf 'license\n' > "$tree/LICENSE"
  printf 'license\n' > "$tree/LICENSE.npm"
  printf 'notice\n' > "$tree/NOTICE"
  printf 'license\n' > "$tree/lib/node_modules/npm/LICENSE"
  printf '{"name":"npm","version":"1.0.0"}\n' > "$tree/lib/node_modules/npm/package.json"
  for launcher in npm npx; do
    printf '#!/usr/bin/env node\n' > "$tree/lib/node_modules/npm/bin/$launcher-cli.js"
    chmod +x "$tree/lib/node_modules/npm/bin/$launcher-cli.js"
    ln -s "../lib/node_modules/npm/bin/$launcher-cli.js" "$tree/bin/$launcher"
  done
  tar -C "$tmp/tree" -cJf "$local_dir/$archive" "$name"
  digest="$(sha256sum < "$local_dir/$archive" | awk '{print $1}')"
  printf '%s  %s\n' "$digest" "$archive" > "$local_dir/$archive.sha256"
  jq -n --arg hash "$digest" --arg archive "$archive" \
    '{archive:$archive,sha256:$hash,distribution:"full",npm:true,npx:true}' > "$local_dir/$archive.manifest.json"
}

publish() {
  bash "$script" publish --repo example/builds --version "$version" --assets-dir "$local_dir"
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

reset_remote
bundle first
first_hash="$(awk '{print $1}' "$local_dir/$archive.sha256")"
export FAIL_UPLOAD="$archive.sha256"
must_fail publish
unset FAIL_UPLOAD
[[ -f "$files/$archive" && ! -e "$files/$archive.sha256" && ! -e "$files/$archive.manifest.json" ]]
[[ "$(plan)" == "$version" ]]

bundle second
[[ "$(awk '{print $1}' "$local_dir/$archive.sha256")" != "$first_hash" ]]
[[ "$(publish)" == uploaded ]]
[[ "$(jq -r .sha256 "$files/$archive.manifest.json")" == "$first_hash" ]]
[[ "$(awk '{print $1}' "$files/$archive.sha256")" == "$first_hash" ]]
[[ "$(sha256sum < "$files/$archive" | awk '{print $1}')" == "$first_hash" ]]
[[ -z "$(plan)" && "$(publish)" == present ]]
echo "ok  interrupted upload resumes against the original archive after a different rebuild"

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
printf 'signature A\n' > "$local_dir/$archive.asc"
[[ "$(publish)" == uploaded ]]
[[ "$(publish)" == present ]]
printf 'signature B\n' > "$local_dir/$archive.asc"
must_fail publish
[[ "$(cat "$files/$archive.asc")" == "signature A" ]]
echo "ok  retry after checksum upload and identical signature upload are idempotent"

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

# Run the real Actions publisher against the offline fixture. Only planned
# archives can reach the signing matrix, and the hash must come from the tar.
mkdir -p "$tmp/run/dist/$name"
cp "$local_dir/$archive"{,.sha256,.manifest.json} "$tmp/run/dist/$name/"
ln -s "$root/.github" "$tmp/run/.github"
cd "$tmp/run"
python3 - <<'PY' > publish.sh
import yaml
with open(".github/workflows/build-node.yml", encoding="utf-8") as stream:
    steps = yaml.safe_load(stream)["jobs"]["release"]["steps"]
print(next(s["run"] for s in steps if s.get("id") == "publish"))
PY
export GITHUB_OUTPUT="$tmp/outputs" GITHUB_REPOSITORY=example/builds
export PLANNED='["v26.13.1"]'
must_fail bash publish.sh
PLANNED="$(jq -cn --arg v "$version" '[$v]')"
printf 'untrusted signature\n' > "dist/$name/$archive.asc"
must_fail bash publish.sh
rm "dist/$name/$archive.asc"
[[ ! -s "$GITHUB_OUTPUT" ]]
bash publish.sh
output="$(cat "$GITHUB_OUTPUT")"
[[ "$output" == archives=* ]]
jq -e --arg version "$version" --arg hash "$(sha256sum < "$local_dir/$archive" | cut -d' ' -f1)" \
  '. == [{version:$version,sha256:$hash}]' <<< "${output#archives=}" >/dev/null
echo "ok  only planned archives and their tested digests reach the signing workflow"
