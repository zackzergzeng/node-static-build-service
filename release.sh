#!/usr/bin/env bash
# Run on a Linux Docker host. Never mount the Docker socket into a build.
set -euo pipefail
die() { echo "ERROR: $*" >&2; exit 1; }
case "${1:-}" in
  -h|--help)
    echo "Usage: [NODE_VERSION=vX.Y.Z] bash release.sh [--existing]"
    echo "Default: build then verify. SIGN_KEY_ID enables signing. PUBLISH_GITHUB_REPO enables upload."
    echo "PUBLISH_ARCHES=current (default) publishes one architecture. Set all on both hosts to share a draft."
    exit ;;
  --existing) [[ -n "${NODE_VERSION:-}" ]] || die "--existing requires NODE_VERSION" ;;
  "") ;;
  *) die "unknown option: $1" ;;
esac
(( $# <= 1 )) || die "too many arguments"
[[ -z "${OPENSSL_VERSION:-}${NODE_DEPS_FILE:-}" && "${WITHOUT_NPM:-0}" == 0 &&
   "${WITHOUT_COREPACK:-0}" == 0 && "${SKIP_GPG_VERIFY:-0}" == 0 ]] ||
  die "only standard, verified builds can be released. Use check-and-build.sh --config for local builds"
image="${BUILDER_IMAGE:-node-static-build-service}"
data="${DATA_DIR:-$PWD/data}"
mkdir -p "$data"
data="$(realpath "$data")"
if [[ -n "${SIGN_KEY_ID:-}" ]]; then
  keys="$(realpath "${GNUPGHOME:?set GNUPGHOME to a dedicated signing directory}")"
  [[ -d "$keys" && "$keys/" != "$data/"* && "$data/" != "$keys/"* ]] ||
    die "the keyring must be outside the build volume"
fi
if [[ -n "${PUBLISH_GITHUB_REPO:-}" ]]; then
  case "${PUBLISH_ARCHES:-current}" in
    current|all) ;;
    *) die "PUBLISH_ARCHES must be current or all" ;;
  esac
  export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:?set GH_TOKEN for publishing}}"
fi
case "$(uname -m)" in
  x86_64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) die "unsupported host" ;;
esac
run=(docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp --cap-drop ALL --security-opt no-new-privileges)
# All stages use the same local image ID, even if the image tag changes mid-build.
image="$(docker image inspect --format '{{.Id}}' "$image")"
version="${NODE_VERSION:-}"
if [[ -z "$version" ]]; then
  version="$("${run[@]}" -e NODE_MAJOR="${NODE_MAJOR:-24}" "$image" node-deliver.sh resolve)"
fi
[[ "$version" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "invalid or missing Node version"
export NODE_VERSION="v${version#v}"
file="node-$NODE_VERSION-linux-$arch.tar.xz"
stage="$(mktemp -d)"
notify() {
  if [[ -n "${NOTIFY_WEBHOOK:-}" ]]; then
    "${run[@]}" -e NOTIFY_WEBHOOK -e NOTIFY_FORMAT -e NOTIFY_HOST="${NOTIFY_HOST:-$(hostname)}" \
      "$image" node-deliver.sh notify "$file $1" || echo "notification failed" >&2
  fi
}
finish() {
  local rc=$?
  rm -rf "$stage"
  if (( rc != 0 )); then notify "failed in stage $step"; fi
}
step=build
trap finish EXIT
if [[ "${1:-}" != --existing ]]; then
  notify "starting"
  "${run[@]}" -e NODE_VERSION -e JOBS -e KEEP_SOURCE -e MIN_WORK_MIB -e MIN_OUTPUT_MIB \
    -e CHECK_LOG_MAX_MIB -e CHECK_LOG_BACKUPS -e BUILD_LOG_RETENTION_DAYS \
    -v "$data:/data" "$image" check-and-build.sh
fi

step=verify
# Take a private snapshot before testing. A concurrent build cannot change
# the bytes seen by the signer, and the build volume never receives a key.
out="$data/output"
[[ -d "$out" && ! -L "$out" ]] || die "missing output directory"
for suffix in '' .sha256 .manifest.json .asc; do
  path="$out/$file$suffix"
  [[ ! -L "$path" ]] || die "unexpected symlink $path"
  if [[ -e "$path" ]]; then
    [[ -f "$path" ]] || die "invalid file $path"
    cp "$path" "$stage/"
  fi
done
[[ -s "$stage/$file" ]] || die "missing archive $file"
[[ ! -e "$stage/$file.asc" || -n "${SIGN_KEY_ID:-}" ]] || die "set SIGN_KEY_ID to verify the existing signature"
EXPECTED_SHA256="$(sha256sum < "$stage/$file" | cut -d' ' -f1)"
export EXPECTED_SHA256
isolated=("${run[@]}" --read-only --tmpfs "/tmp:exec,mode=1777" -w /dist -v "$stage:/dist:ro" -e NODE_VERSION -e EXPECTED_SHA256)
"${isolated[@]}" --network none "$image" node-deliver.sh verify
echo "Verified $file SHA-256 $EXPECTED_SHA256"

if [[ -n "${SIGN_KEY_ID:-}" ]]; then
  step=sign
  mkdir "$stage/signed"
  "${isolated[@]}" --network none -e SIGN_KEY_ID -e GNUPGHOME=/keys \
    -v "$keys:/keys" -v "$stage/signed:/signed" "$image" node-deliver.sh sign
  for suffix in .asc .sha256 .manifest.json; do
    path="$file$suffix"
    if [[ ! -e "$stage/$path" ]]; then
      cp "$stage/signed/$path" "$stage/$path"
      cmp -s "$out/$file" "$stage/$file" || die "archive changed after verification"
      cp -n "$stage/$path" "$out/$path"
      cmp -s "$out/$path" "$stage/$path" || die "existing $path conflicts"
    fi
  done
  cp "$stage/signed/public.asc" "$stage/"
  echo "Verified signature $file.asc"
fi
if [[ -n "${PUBLISH_GITHUB_REPO:-}" ]]; then
  step=publish
  "${isolated[@]}" -e PUBLISH_GITHUB_REPO -e PUBLISH_ARCHES="${PUBLISH_ARCHES:-current}" \
    -e GH_TOKEN -e SIGN_KEY_ID "$image" node-deliver.sh publish
fi
notify "completed through $step (SHA-256 $EXPECTED_SHA256)"
