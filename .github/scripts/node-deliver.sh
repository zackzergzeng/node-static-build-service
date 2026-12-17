#!/usr/bin/env bash
# Container entry points for release.sh. Working directory is a read-only
# snapshot. No signing or publishing step runs the packaged executables.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
script_dir=$here
# shellcheck source=.github/scripts/node-common.sh
source "$here/node-common.sh"
die() { echo "ERROR: $*" >&2; exit 1; }

case "${1:-}" in
  resolve)
    [[ "$NODE_MAJOR" =~ ^[0-9]+$ ]] || die "invalid NODE_MAJOR"
    curl -fsSL --retry 2 --max-time 60 https://nodejs.org/dist/index.json | select_version "$NODE_MAJOR"
    exit ;;
  notify)
    msg="[node-static-build ${NOTIFY_HOST:-host}] $2"
    case "${NOTIFY_FORMAT:-plain}" in
      plain) body="$(jq -cn --arg m "$msg" '{text: $m}')" ;;
      wecom|dingtalk) body="$(jq -cn --arg m "$msg" '{msgtype:"text", text:{content:$m}}')" ;;
      feishu) body="$(jq -cn --arg m "$msg" '{msg_type:"text", content:{text:$m}}')" ;;
      *) die "unknown notification format" ;;
    esac
    curl --fail --silent --show-error --max-time 20 -H 'Content-Type: application/json' \
      --data "$body" "$NOTIFY_WEBHOOK" >/dev/null
    exit ;;
esac

[[ "$NODE_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "invalid Node version"
case "$(uname -m)" in
  x86_64) arch=x64 ;;
  arm64|aarch64) arch=arm64 ;;
  *) die "unsupported runner" ;;
esac
name="node-$NODE_VERSION-linux-$arch"
file="$name.tar.xz"
[[ -f "$file" && ! -L "$file" && "$(file_sha "$file")" == "$EXPECTED_SHA256" ]] ||
  die "archive changed between stages"
for suffix in sha256 manifest.json; do
  if [[ -f "$file.$suffix" && ! -L "$file.$suffix" ]]; then
    check="$file.$suffix"
    metadata check "$file" "$EXPECTED_SHA256" "$check" "$check"
  elif [[ ! -f "$file.asc" || "$1" == publish ]]; then
    die "missing $file.$suffix"
  fi
done

case "$1" in
  verify)
    [[ -z "${GNUPGHOME:-}${SIGN_KEY_ID:-}${GH_TOKEN:-}${GITHUB_TOKEN:-}" ]] || die "verify requires an isolated container"
    require_full_archive "$file"
    temp="$(mktemp -d)"
    trap 'rm -rf "$temp"' EXIT
    tar --no-same-owner -xJf "$file" -C "$temp"
    root="$temp/$name"
    "$here/check-and-build.sh" --check-package-layout "$root"
    readelf -lW "$root/bin/node" > "$temp/headers"
    readelf -dW "$root/bin/node" > "$temp/dynamic"
    if grep -qw INTERP "$temp/headers" || grep -q '(NEEDED)' "$temp/dynamic"; then
      die "dynamic executable"
    fi
    python3 -B "$here/node_platform.py" check "$root"
    python3 -B "$here/node_inventory.py" check "$root" "$NODE_VERSION" "$arch"
    timeout 60 "$root/bin/node" "$here/node-smoke.js" "$NODE_VERSION" "$arch"
    ;;
  sign)
    [[ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ]] || die "signer must not receive a GitHub token"
    output="${SIGN_OUTPUT:-/signed}"
    key="${SIGN_KEY_ID:?}"
    if [[ -f "$file.asc" ]]; then
      cp "$file.asc" "$output/$file.asc"
    else
      gpg --batch --pinentry-mode loopback --detach-sign --armor \
        -u "$key" --output "$output/$file.asc" -- "$file"
    fi
    verify_local_signature "$file" "$output/$file.asc" "$key" || die "invalid signature for the selected key"
    gpg --batch --armor --export -- "${key%!}" > "$output/public.asc"
    [[ -s "$output/public.asc" ]] || die "missing public key"
    # A verified existing signature can restore missing metadata without repacking.
    printf '%s  %s\n' "$EXPECTED_SHA256" "$file" > "$output/$file.sha256"
    metadata manifest "$file" "$EXPECTED_SHA256" > "$output/$file.manifest.json"
    ;;
  publish)
    [[ -z "${GNUPGHOME:-}" ]] || die "publisher must not receive a private keyring"
    if [[ -n "${SIGN_KEY_ID:-}" ]]; then
      GNUPGHOME="$(mktemp -d)"
      export GNUPGHOME
      trap 'gpgconf --kill all || true; rm -rf "$GNUPGHOME"' EXIT
      gpg --batch --import public.asc
    fi
    # Read the version from the verified record. Never run node with the PAT.
    BUILD_OPENSSL="$(tar -xJOf "$file" "$name/dependencies.json" | jq -er '.runtime.openssl | select(test("^[0-9a-zA-Z.+_-]+$"))')"
    export BUILD_OPENSSL
    bash "$here/node-release.sh" publish --self-hosted --repo "${PUBLISH_GITHUB_REPO:?}" \
      --version "$NODE_VERSION" --arch "$arch" --assets-dir "$PWD"
    ;;
  *) die "expected resolve, verify, sign, publish or notify" ;;
esac
