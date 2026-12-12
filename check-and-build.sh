#!/usr/bin/env bash
# Check nodejs.org for the newest stable release of NODE_MAJOR and, when this
# architecture has no static build of it yet, build a fully static node
# (--fully-static, musl) in place. Runs inside the
# node-static-build-service container; every build dependency is installed by
# the Dockerfile, so nothing is installed at run time.
#
# Steps for a build: GPG-verify SHASUMS256.txt, download and SHA256-check the
# source, extract it fresh, apply any requested dependency pins, configure,
# make install into a staging directory, retain the runtime and package managers,
# add upstream documentation and notices, verify layout and static linkage,
# rename into place, pack, optionally sign and publish to a GitHub Release.
#
#   check-and-build.sh            check, and build when a release is missing
#   check-and-build.sh --check    check only: report the latest release, verify
#                                 the GPG signature of SHASUMS256.txt, no build
#
# Layout under DATA_DIR (default /data):
#   output/node-<ver>-linux-<arch>/bin/node        finished static build
#   output/node-<ver>-linux-<arch>.tar.xz(.sha256) the same directory, packed
#   work/                                           downloads, keyring, sources
#   logs/check-and-build.log                        this script's own log
#   logs/build-node-<ver>-linux-<arch>.log          compiler output (make)

set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: check-and-build.sh [--config FILE] [--check]
       check-and-build.sh --list-deps

  --list-deps      Print a JSON configuration from verified Node sources.
  --config FILE    Build a local custom archive with pinned dependencies.
  --check          Verify the Node release without compiling. With a config,
                   also download and verify the selected dependency sources.

Environment:
  NODE_DEPS_FILE           JSON configuration path, also usable from cron.
  NODE_MAJOR=24            Major line to follow.
  NODE_VERSION             Pin an exact version (e.g. v24.22.3) instead of
                           following the newest release of NODE_MAJOR.
  DATA_DIR=/data           Root of output/, work/ and logs/.
  OUTPUT_ROOT, WORK_DIR, LOG_DIR
                           Override those three directories individually.
  JOBS                     make -j value. Default: CPU count, capped at one
                           job per 2 GiB of memory.
  WITHOUT_NPM=0            Default installs Node's bundled npm and npx.
                           Set to 1 to pass --without-npm. That tree is named
                           with a -local suffix and is not published as the
                           canonical release asset. npm and npx are JavaScript
                           scripts, not static executables.
  WITHOUT_COREPACK=0       Default keeps Node's own Corepack default. Set to
                           1 to pass --without-corepack when this Node version
                           still has that option (22 and 24). Node 26 has no
                           such option and the request fails. A value of 1
                           also forces the -local name and is not published.
  OPENSSL_VERSION          Replace the bundled OpenSSL (downloaded and
                           SHA256-checked from the OpenSSL GitHub release).
                           Uses OUTPUT_ROOT/openssl-<version>/ for this build.
                           Unset: keep the OpenSSL shipped with Node.js.
  SKIP_GPG_VERIFY=1        Skip GPG verification of SHASUMS256.txt (warns).
  NODE_KEYRING             Local Node.js release keyring (.kbx). Default: download
                           nodejs/release-keys gpg/pubring.kbx, cached in WORK_DIR.
  KEYRING_MAX_AGE_DAYS=7   Refresh the cached keyring after this many days.
  KEEP_SOURCE=1            Keep the downloaded source tarball after a build.
  OUTPUT_UID, OUTPUT_GID   chown the finished output to this owner.
  NOTIFY_WEBHOOK           POST a short message on build success or failure.
  NOTIFY_FORMAT=plain      plain -> {"text": msg}; wecom | dingtalk ->
                           {"msgtype":"text","text":{"content": msg}};
                           feishu -> {"msg_type":"text","content":{"text": msg}}.
  NOTIFY_HOST              Name used in notifications (default: hostname).
  PUBLISH_GITHUB_REPO      owner/repo to publish to, e.g.
                           zackzergzeng/node-static-build-service.
                           Unset: keep artifacts local only. Creates a GitHub
                           Release tagged node-v<version> if needed (not marked
                           "Latest"), then uploads the tarball, .sha256,
                           .manifest.json and .asc (when signing). Existing assets are never
                           overwritten. x64 and arm64 hosts append to the same
                           release.
  GH_TOKEN                 Fine-grained PAT with Contents: Read and write.
                           Read by the gh CLI from the environment; never
                           written to the repository. GITHUB_TOKEN is also
                           accepted.
  SIGN_KEY_ID              When set, require a verified detached signature
                           (*.tar.xz.asc) from this key before publication.
  GNUPGHOME                Signing keyring directory (gpg default if unset).
                           Mount it into the container; mode 700.
USAGE
}

CHECK_ONLY=0
LIST_DEPS=0
NODE_DEPS_FILE="${NODE_DEPS_FILE:-}"
config_arg=""
SELECT_CONFIGURE_ARGS=0
PRINT_DISTRIBUTION=0
CHECK_PACKAGE_LAYOUT=0
PACKAGE_LAYOUT_DIR=""
while (( $# )); do
  case "$1" in
  --config)
    if [[ -n "$config_arg" || -z "${2:-}" || "$2" == --* ]]; then
      echo "ERROR: --config needs one file" >&2
      exit 2
    fi
    config_arg="$2"
    shift
    ;;
  --list-deps) LIST_DEPS=1 ;;
  --check) CHECK_ONLY=1 ;;
  --select-configure-args) SELECT_CONFIGURE_ARGS=1 ;;
  --print-distribution) PRINT_DISTRIBUTION=1 ;;
  --check-package-layout)
    PACKAGE_LAYOUT_DIR="${2:?}"
    CHECK_PACKAGE_LAYOUT=1
    shift
    ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
  esac
  shift
done
NODE_DEPS_FILE="${config_arg:-$NODE_DEPS_FILE}"
if (( LIST_DEPS + CHECK_ONLY + SELECT_CONFIGURE_ARGS + PRINT_DISTRIBUTION + CHECK_PACKAGE_LAYOUT > 1 )); then
  usage >&2
  exit 2
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d "${script_dir}/.github/scripts" ]]; then script_dir+=/.github/scripts; fi
# shellcheck source=.github/scripts/node-common.sh
source "$script_dir/node-common.sh"
DATA_DIR="${DATA_DIR:-/data}"
OUTPUT_ROOT="${OUTPUT_ROOT:-${DATA_DIR}/output}"
WORK_DIR="${WORK_DIR:-${DATA_DIR}/work}"
LOG_DIR="${LOG_DIR:-${DATA_DIR}/logs}"
INDEX_URL="${NODE_INDEX_URL:-https://nodejs.org/dist/index.json}"
DIST_URL="${NODE_DIST_URL:-https://nodejs.org/dist}"
KEYRING_URL="${NODE_RELEASE_KEYRING_URL:-https://github.com/nodejs/release-keys/raw/HEAD/gpg/pubring.kbx}"
NODE_MAJOR="${NODE_MAJOR:-24}"
NODE_VERSION="${NODE_VERSION:-}"
WITHOUT_COREPACK="${WITHOUT_COREPACK:-0}"
OPENSSL_VERSION="${OPENSSL_VERSION:-}"
SKIP_GPG_VERIFY="${SKIP_GPG_VERIFY:-0}"
NODE_KEYRING="${NODE_KEYRING:-}"
KEYRING_MAX_AGE_DAYS="${KEYRING_MAX_AGE_DAYS:-7}"
KEEP_SOURCE="${KEEP_SOURCE:-0}"
NOTIFY_WEBHOOK="${NOTIFY_WEBHOOK:-}"
NOTIFY_FORMAT="${NOTIFY_FORMAT:-plain}"
NOTIFY_HOST="${NOTIFY_HOST:-$(hostname 2>/dev/null || echo unknown)}"
PUBLISH_GITHUB_REPO="${PUBLISH_GITHUB_REPO:-}"
SIGN_KEY_ID="${SIGN_KEY_ID:-}"

ts() { date '+%Y-%m-%d %H:%M:%S %Z'; }
log() { echo "$(ts) $*"; }
die() { echo "$(ts) ERROR: $*" >&2; exit 1; }

# shellcheck source=.github/scripts/node-build.sh
source "$script_dir/node-build.sh"

[[ "${NODE_MAJOR}" =~ ^[0-9]+$ ]] || die "NODE_MAJOR must be an integer"
[[ -z "${NODE_VERSION}" || "${NODE_VERSION}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
  die "NODE_VERSION must look like v24.22.3"
[[ "${KEYRING_MAX_AGE_DAYS}" =~ ^[0-9]+$ ]] || die "KEYRING_MAX_AGE_DAYS must be an integer"
if [[ -n "$OPENSSL_VERSION" ]]; then
  [[ "$OPENSSL_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "OPENSSL_VERSION must look like 3.5.10"
  OUTPUT_ROOT+="/openssl-${OPENSSL_VERSION}"
fi
if [[ -n "${WITH_NPM+x}" ]]; then
  die "WITH_NPM is not supported; use WITHOUT_NPM=0 or WITHOUT_NPM=1"
fi
WITHOUT_NPM="${WITHOUT_NPM:-0}"
for flag in WITHOUT_NPM WITHOUT_COREPACK SKIP_GPG_VERIFY KEEP_SOURCE; do
  case "${!flag}" in 0|1) ;; *) die "${flag} must be 0 or 1" ;; esac
done
case "${NOTIFY_FORMAT}" in plain|wecom|dingtalk|feishu) ;; *) die "NOTIFY_FORMAT must be plain, wecom, dingtalk or feishu" ;; esac

deps_tool() {
  python3 -B "$script_dir/node_deps.py" "$@"
}

# Read once. The same normalized plan determines the cache key and the build.
deps_plan=""
if [[ -n "$NODE_DEPS_FILE" ]]; then
  [[ "$LIST_DEPS" == 0 ]] || die "--list-deps reads the original sources. Omit --config and unset NODE_DEPS_FILE"
  [[ -z "$OPENSSL_VERSION" ]] || die "put openssl in dependencies instead of combining a config with OPENSSL_VERSION"
  deps_plan="$(WITHOUT_NPM="$WITHOUT_NPM" WITHOUT_COREPACK="$WITHOUT_COREPACK" deps_tool normalize "$NODE_DEPS_FILE")"
  configured_node="$(jq -r '.node // empty' <<< "$deps_plan")"
  if [[ -n "$configured_node" ]]; then
    [[ -z "$NODE_VERSION" || "v${NODE_VERSION#v}" == "$configured_node" ]] ||
      die "NODE_VERSION conflicts with the configured Node version"
    NODE_VERSION="$configured_node"
  fi
  OPENSSL_VERSION="$(jq -r '.dependencies.openssl | select(.from_node == null) | .version // empty' <<< "$deps_plan")"
fi

if [[ "${SELECT_CONFIGURE_ARGS}" -eq 1 ]]; then
  select_configure_args "$(cat)"
  printf '%s\n' "${configure_args[@]}"
  exit 0
fi
if [[ "${PRINT_DISTRIBUTION}" -eq 1 ]]; then
  distribution_scope
  exit 0
fi

if [[ "${CHECK_PACKAGE_LAYOUT}" -eq 1 ]]; then
  assert_package_complete "${PACKAGE_LAYOUT_DIR}"
  if [[ -n "$deps_plan" ]]; then
    pin="${NODE_VERSION:-$(jq -er .node "$PACKAGE_LAYOUT_DIR/DEPENDENCIES.json")}"
    deps_tool verify "$PACKAGE_LAYOUT_DIR" --node "$pin" <<< "$deps_plan"
  fi
  exit 0
fi

mkdir -p "${OUTPUT_ROOT}" "${WORK_DIR}" "${LOG_DIR}"

# Keep the exported JSON separate from diagnostics and the persistent log.
if [[ "$LIST_DEPS" == 1 ]]; then
  exec 7>&1
  exec > >(tee -a "${LOG_DIR}/check-and-build.log" >&2) 2>&1
else
  exec > >(tee -a "${LOG_DIR}/check-and-build.log") 2>&1
fi
logger_pid=$!
# A caller can read the final status as soon as the script exits. Drain the
# log pipe first, including on errors, without masking the build exit code.
flush_log() {
  exec 1>&- 2>&-
  wait "$logger_pid" || :
}
trap flush_log EXIT

# ARCH names the output; OPENSSL_CONFIG_ARCH is the deps/openssl/config target.
case "$(uname -m)" in
  x86_64) ARCH=x64; OPENSSL_CONFIG_ARCH=linux-x86_64 ;;
  aarch64|arm64) ARCH=arm64; OPENSSL_CONFIG_ARCH=linux-aarch64 ;;
  *) die "unsupported architecture: $(uname -m)" ;;
esac

notify() {
  [[ -n "${NOTIFY_WEBHOOK}" ]] || return 0
  local msg="[node-static-build ${NOTIFY_HOST} ${ARCH}] $1" body
  case "${NOTIFY_FORMAT}" in
    plain) body="$(jq -cn --arg m "${msg}" '{text: $m}')" ;;
    wecom|dingtalk) body="$(jq -cn --arg m "${msg}" '{msgtype: "text", text: {content: $m}}')" ;;
    feishu) body="$(jq -cn --arg m "${msg}" '{msg_type: "text", content: {text: $m}}')" ;;
  esac
  curl --fail --silent --show-error --max-time 20 \
    -H 'Content-Type: application/json' --data "${body}" "${NOTIFY_WEBHOOK}" >/dev/null ||
    log "WARNING: notification to NOTIFY_WEBHOOK failed"
}

# Download to a temporary name, then rename, so an interrupted download never
# looks like a finished file.
download() {
  local output="$1" url="$2"
  curl --fail --location --silent --show-error --retry 3 --connect-timeout 30 \
    --output "${output}.part" "${url}" || { rm -f "${output}.part"; return 1; }
  [[ -s "${output}.part" ]] || { rm -f "${output}.part"; return 1; }
  mv -f "${output}.part" "${output}"
}

find_latest() {
  curl --fail --location --silent --show-error --retry 3 --connect-timeout 30 "${INDEX_URL}" |
    select_version "${NODE_MAJOR}"
}

# Prints the keyring path to use.
resolve_keyring() {
  if [[ -n "${NODE_KEYRING}" ]]; then
    [[ -f "${NODE_KEYRING}" ]] || die "NODE_KEYRING not found: ${NODE_KEYRING}"
    echo "${NODE_KEYRING}"
    return
  fi
  local dir="${WORK_DIR}/keyring" cached="${WORK_DIR}/keyring/pubring.kbx" tmp first
  mkdir -p "${dir}"
  if [[ -s "${cached}" && -z "$(find "${cached}" -mtime "+${KEYRING_MAX_AGE_DAYS}" 2>/dev/null)" ]]; then
    echo "${cached}"
    return
  fi
  tmp="${dir}/pubring.kbx.new"
  if download "${tmp}" "${KEYRING_URL}"; then
    first="$(head -c 1 "${tmp}" | tr -d '\000')"
    if [[ "${first}" == "<" ]]; then
      rm -f "${tmp}"
      [[ -s "${cached}" ]] || die "keyring download is not a keyring (got HTML?): ${KEYRING_URL}"
      log "WARNING: keyring download looks like HTML; using cached ${cached}" >&2
    else
      mv -f "${tmp}" "${cached}"
      log "refreshed Node.js release keyring: ${cached}" >&2
    fi
  else
    [[ -s "${cached}" ]] || die "could not download Node.js release keyring: ${KEYRING_URL}"
    log "WARNING: keyring refresh failed; using cached ${cached}" >&2
  fi
  echo "${cached}"
}

# Writes a verified SHASUMS256.txt for ${version} to $1.
fetch_verified_shasums() {
  local sums="$1" asc="$1.asc" keyring gnupg_home
  if [[ "${SKIP_GPG_VERIFY}" == "1" ]]; then
    echo "************************************************************************" >&2
    echo "WARNING: SKIP_GPG_VERIFY=1; SHASUMS256.txt is NOT signature-checked." >&2
    echo "************************************************************************" >&2
    download "${sums}" "${DIST_URL}/${version}/SHASUMS256.txt" ||
      die "failed to download SHASUMS256.txt for ${version}"
    return
  fi
  keyring="$(resolve_keyring)"
  download "${asc}" "${DIST_URL}/${version}/SHASUMS256.txt.asc" ||
    die "failed to download SHASUMS256.txt.asc for ${version}"
  gnupg_home="$(mktemp -d "${WORK_DIR}/gnupg-home.XXXXXX")"
  chmod 700 "${gnupg_home}"
  if ! { GNUPGHOME="${gnupg_home}" gpg --batch --no-default-keyring --keyring "${keyring}" \
           --verify "${asc}" &&
         GNUPGHOME="${gnupg_home}" gpg --batch --no-default-keyring --keyring "${keyring}" \
           --yes --output "${sums}" --decrypt "${asc}"; }; then
    GNUPGHOME="${gnupg_home}" gpgconf --kill all >/dev/null 2>&1 || true
    rm -rf "${gnupg_home}" "${sums}"
    die "GPG verification of SHASUMS256.txt.asc for ${version} failed"
  fi
  GNUPGHOME="${gnupg_home}" gpgconf --kill all >/dev/null 2>&1 || true
  rm -rf "${gnupg_home}"
  [[ -s "${sums}" ]] || die "GPG produced an empty SHASUMS256.txt"
  log "GPG signature OK: ${version}/SHASUMS256.txt.asc"
}

expected_sha() {
  local sums="$1" name="$2"
  awk -v n="${name}" '$2 == n { print tolower($1); exit }' "${sums}"
}

# --- Which version? ---------------------------------------------------------
if [[ -n "${NODE_VERSION}" ]]; then
  version="v${NODE_VERSION#v}"
  log "NODE_VERSION pinned to ${version}"
else
  version="$(find_latest)" || die "could not read ${INDEX_URL}"
  [[ -n "${version}" ]] || die "no stable v${NODE_MAJOR} release with source in ${INDEX_URL}"
  log "latest Node.js v${NODE_MAJOR} release: ${version} (${ARCH})"
fi

distribution_scope="$(distribution_scope)"
local_options="WITHOUT_NPM=${WITHOUT_NPM} WITHOUT_COREPACK=${WITHOUT_COREPACK}"
if [[ -n "$deps_plan" ]]; then
  profile="$(printf '%s' "$deps_plan" | sha256sum | cut -c1-16)"
  name="node-${version}-linux-${ARCH}-custom-${profile}"
elif [[ "${distribution_scope}" == "canonical" ]]; then
  name="node-${version}-linux-${ARCH}"
else
  name="node-${version}-linux-${ARCH}-local"
fi
final_dir="${OUTPUT_ROOT}/${name}"
package="${OUTPUT_ROOT}/${name}.tar.xz"

write_missing_sidecars() {
  local hash="$1"
  if [[ ! -e "${package}.sha256" ]]; then
    printf '%s  %s.tar.xz\n' "$hash" "$name" > "${package}.sha256.tmp"
    mv -f "${package}.sha256.tmp" "${package}.sha256"
  fi
  if [[ "$distribution_scope" == canonical && ! -e "${package}.manifest.json" ]]; then
    metadata manifest "${name}.tar.xz" "$hash" > "${package}.manifest.json.tmp"
    mv -f "${package}.manifest.json.tmp" "${package}.manifest.json"
  fi
}

pack_output() {
  local tmp="${OUTPUT_ROOT}/.${name}.tar.xz.tmp" hash
  rm -f "${tmp}"
  tar -C "${OUTPUT_ROOT}" -cJf "${tmp}" "${name}"
  if [[ -e "${package}.asc" ]] && ! cmp -s "${tmp}" "${package}"; then
    rm -f "${package}.asc"
  fi
  # A stopped pack must leave the cache eligible for repair on the next run.
  rm -f "${package}.sha256" "${package}.manifest.json"
  mv -f "${tmp}" "${package}"
  hash="$(file_sha "$package")"
  write_missing_sidecars "$hash"
  log "packed: ${package} (${hash})"
}

sign_package() {
  local signature="${package}.asc" tmp="${package}.asc.tmp"
  if [[ -e "$signature" || -L "$signature" ]]; then
    verify_local_signature "$package" "$signature" "$SIGN_KEY_ID" || {
      log "ERROR: existing signature does not verify with the configured key: $signature"
      return 1
    }
    log "verified existing signature: $signature"
    return 0
  fi
  rm -f "$tmp" || return 1
  if ! gpg --batch --yes --pinentry-mode loopback --detach-sign --armor \
        -u "$SIGN_KEY_ID" --output "$tmp" -- "$package" ||
     ! verify_local_signature "$package" "$tmp" "$SIGN_KEY_ID"; then
    rm -f "$tmp"
    log "ERROR: failed to sign and verify $package with SIGN_KEY_ID"
    return 1
  fi
  mv -f "$tmp" "$signature" || return 1
  log "signed and verified: $signature"
}

gh_has_auth() {
  if [[ -n "${GH_TOKEN:-}" || -n "${GITHUB_TOKEN:-}" ]]; then
    return 0
  fi
  GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 gh auth status >/dev/null 2>&1
}

publish_artifacts() {
  local result openssl="${runtime_openssl:-}"
  if [[ -z "$openssl" ]]; then
    openssl="$("${final_dir}/bin/node" -p 'process.versions.openssl')" || return 1
  fi
  result="$(BUILD_OPENSSL="$openssl" bash "${script_dir}/node-release.sh" publish --self-hosted \
    --repo "$PUBLISH_GITHUB_REPO" --version "$version" --arch "$ARCH" --assets-dir "$OUTPUT_ROOT")" ||
    return 1
  case "$result" in
    uploaded) LAST_PUBLISH_UPLOADED=1 ;;
    present) ;;
    *) log "unexpected publisher result: $result"; return 1 ;;
  esac
}

# A requested signature is mandatory. Keep local files on failure and make
# the process exit status reflect the failed operation, including cache hits.
maybe_sign_and_publish() {
  local -a files
  local failed=0
  LAST_PUBLISH_UPLOADED=0
  if [[ -n "$SIGN_KEY_ID" ]] && ! sign_package; then
    notify "signing failed: ${name}; publication stopped, local artifact kept: ${package}"
    failed=1
  fi

  if [[ -n "${OUTPUT_UID:-}" ]]; then
    files=("${final_dir}" "${package}" "${package}.sha256")
    [[ -e "${package}.manifest.json" ]] && files+=("${package}.manifest.json")
    [[ -e "${package}.asc" ]] && files+=("${package}.asc")
    chown -R "${OUTPUT_UID}:${OUTPUT_GID:-${OUTPUT_UID}}" "${files[@]}" ||
      log "WARNING: chown failed"
  fi

  (( failed == 0 )) || return 1
  [[ -n "$PUBLISH_GITHUB_REPO" ]] || return 0
  if [[ "$distribution_scope" == local ]]; then
    log "keeping ${name} local because dependencies or package exclusions are customized"
    return 0
  fi
  if ! publish_artifacts; then
    log "ERROR: publish failed; local artifacts kept: ${package}"
    notify "publish failed: ${name}; local artifact kept: ${package}"
    return 1
  fi
  log "publish complete: https://github.com/${PUBLISH_GITHUB_REPO}/releases/tag/node-${version}"
}

cache_matches_options() {
  [[ -x "${final_dir}/bin/node" ]] || return 1
  if [[ -n "$deps_plan" ]]; then
    deps_tool verify "$final_dir" --node "$version" <<< "$deps_plan" || die "custom cache verification failed"
    return 0
  fi
  if [[ -n "$OPENSSL_VERSION" ]]; then
    local actual
    actual="$("${final_dir}/bin/node" -p 'process.versions.openssl')" ||
      die "cannot read cached OpenSSL in ${final_dir}"
    [[ "$actual" == "$OPENSSL_VERSION" ]] ||
      die "cached OpenSSL ${actual} does not match ${OPENSSL_VERSION} in ${final_dir}"
  fi
  [[ "${distribution_scope}" == canonical ]] ||
    [[ -f "${final_dir}/.build-options" && "$(<"${final_dir}/.build-options")" == "${local_options}" ]]
}

# Any existing evidence must agree with the tarball before a missing sidecar
# can be recovered. With no evidence, pack again from the checked install tree.
cache_complete() {
  local hash file incomplete=0
  local -a sidecars=("${package}.sha256")
  cached_hash=""
  if [[ ! -e "$package" && ! -L "$package" ]]; then
    if [[ -n "$SIGN_KEY_ID" && ( -e "$package.asc" || -L "$package.asc" ) ]]; then
      die "archive missing for existing signature: $package.asc; local files kept"
    fi
    return 1
  fi
  [[ -f "$package" && -s "$package" && ! -L "$package" ]] || die "invalid cached archive: $package"
  hash="$(file_sha "$package")" || die "cannot read $package"
  if [[ -n "$deps_plan" ]] && ! tar -xJOf "$package" "$name/DEPENDENCIES.json" | cmp -s - "$final_dir/DEPENDENCIES.json"; then
    die "dependency record in $package does not match the installed custom build"
  fi
  if [[ "$distribution_scope" == canonical ]]; then sidecars+=("${package}.manifest.json"); fi
  for file in "${sidecars[@]}"; do
    if [[ ! -e "$file" && ! -L "$file" ]]; then
      incomplete=1
      continue
    fi
    if [[ ! -f "$file" || -L "$file" ]] ||
       ! metadata check "${package##*/}" "$hash" "${file##*/}" "$file"; then
      die "cache conflict: ${file} does not match ${package}; local files kept"
    fi
    cached_hash="$hash"
  done
  (( incomplete == 1 )) || return 0
  # A trusted detached signature can recover both missing sidecars. Never
  # replace its original bytes with a repack from a different installation.
  if [[ -n "$SIGN_KEY_ID" && ( -e "$package.asc" || -L "$package.asc" ) ]]; then
    verify_local_signature "$package" "$package.asc" "$SIGN_KEY_ID" ||
      die "existing signature does not verify with the configured key: $package.asc"
    cached_hash="$hash"
  fi
  if [[ "$distribution_scope" == canonical && -n "$cached_hash" ]]; then
    require_full_archive "$package"
  fi
  return 1
}

# --- Check only -------------------------------------------------------------
if [[ "${CHECK_ONLY}" -eq 1 ]]; then
  if cache_matches_options; then
    assert_package_complete "$final_dir" cached
    if cache_complete; then
      log "STATUS: up to date, already built: ${final_dir}/bin/node"
    else
      log "STATUS: built, packaging incomplete: ${final_dir}/bin/node"
    fi
  else
    log "STATUS: new release, not built yet: ${final_dir}"
  fi
fi
if [[ "$CHECK_ONLY" == 1 && -z "$deps_plan" ]]; then
  check_dir="$(mktemp -d "${WORK_DIR}/check.XXXXXX")"
  trap 'rm -rf "${check_dir}"; flush_log' EXIT
  fetch_verified_shasums "${check_dir}/SHASUMS256.txt"
  sha="$(expected_sha "${check_dir}/SHASUMS256.txt" "node-${version}.tar.gz")"
  [[ "${sha}" =~ ^[0-9a-f]{64}$ ]] || die "SHASUMS256.txt has no entry for node-${version}.tar.gz"
  log "node-${version}.tar.gz sha256 ${sha}"
  exit 0
fi

# --- Single instance --------------------------------------------------------
exec 9>"${WORK_DIR}/.lock"
if ! flock -n 9; then
  [[ "$LIST_DEPS" == 0 && "$CHECK_ONLY" == 0 ]] || die "another build holds the source directory lock"
  log "another check-and-build is running; exiting"
  exit 0
fi

if [[ "$LIST_DEPS" == 0 && "$CHECK_ONLY" == 0 ]] && cache_matches_options; then
  log "already built: ${final_dir}/bin/node"
  assert_package_complete "${final_dir}" cached
  if ! cache_complete; then
    if [[ -n "$cached_hash" ]]; then
      write_missing_sidecars "$cached_hash"
    else
      pack_output
    fi
  fi
  maybe_sign_and_publish
  if [[ "$LAST_PUBLISH_UPLOADED" == 1 ]]; then
    notify "published: ${name} to https://github.com/${PUBLISH_GITHUB_REPO}/releases/tag/node-${version} (sha256 $(cut -d' ' -f1 "${package}.sha256"))"
  fi
  exit 0
fi

if [[ "$LIST_DEPS" == 0 && "$CHECK_ONLY" == 0 ]]; then
  [[ -f /etc/alpine-release ]] || die "the build must run inside Alpine Linux (the service image)"
  check_build_tools
fi
command -v gpg >/dev/null 2>&1 || [[ "${SKIP_GPG_VERIFY}" == "1" ]] || die "gpg is required"
if [[ "$LIST_DEPS" == 0 && -n "${PUBLISH_GITHUB_REPO}" && "${distribution_scope}" == canonical ]]; then
  if [[ ! "${PUBLISH_GITHUB_REPO}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
    log "WARNING: PUBLISH_GITHUB_REPO must look like owner/repo; the build will continue locally"
  elif ! command -v gh >/dev/null 2>&1; then
    log "WARNING: PUBLISH_GITHUB_REPO is set but gh is not installed; the build will continue locally"
  elif ! gh_has_auth; then
    log "WARNING: PUBLISH_GITHUB_REPO is set but neither GH_TOKEN nor GITHUB_TOKEN is available, and gh is not logged in; the build will continue locally"
  elif GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 gh release list --repo "${PUBLISH_GITHUB_REPO}" --limit 1 >/dev/null; then
    log "GitHub repo reachable for publish: ${PUBLISH_GITHUB_REPO}"
  else
    log "WARNING: cannot list releases on ${PUBLISH_GITHUB_REPO}; the build will continue locally"
  fi
fi

JOBS="${JOBS:-$(default_jobs)}"
[[ "${JOBS}" =~ ^[1-9][0-9]*$ ]] || die "JOBS must be a positive integer"
archive="${WORK_DIR}/node-${version}.tar.gz"
donors=()
ossl=""
ossl_sha=""
source_dir="${WORK_DIR}/node-${version}"
staging="${OUTPUT_ROOT}/.staging-${name}"
build_log="${LOG_DIR}/build-${name}.log"
start_epoch="$(date +%s)"

cleanup_failed() {
  rm -rf "${staging}" "${source_dir}" "${WORK_DIR}"/gnupg-home.*
}
on_exit() {
  local status=$?
  if [[ "${status}" -ne 0 ]]; then
    cleanup_failed
    log "FAILED: ${name} (exit ${status}); build log: ${build_log}"
    notify "build failed: ${name} (exit ${status}), log: ${build_log}"
  fi
}
if [[ "$LIST_DEPS" == 1 || "$CHECK_ONLY" == 1 ]]; then
  trap 'cleanup_sources; flush_log' EXIT
else
  trap 'on_exit; flush_log' EXIT
  notify "starting build ${name} (JOBS=${JOBS})"
  log "building ${name} with JOBS=${JOBS}"
fi

# --- Download and verify ----------------------------------------------------
fetch_node_source "$version"
prepare_source
if [[ "$LIST_DEPS" == 1 ]]; then
  deps_tool list "$source_dir" --node "$version" >&7
  exit 0
fi
replace_openssl
if [[ -n "$deps_plan" ]]; then
  mapfile -t donors < <(jq -r '[.dependencies[].from_node // empty] | unique[]' <<< "$deps_plan")
  for donor in "${donors[@]}"; do
    if [[ "$donor" != "$version" ]]; then fetch_node_source "$donor"; fi
  done
  deps_tool prepare "$source_dir" --node "$version" --openssl-sha256 "$ossl_sha" <<< "$deps_plan"
  if [[ "$CHECK_ONLY" == 1 ]]; then exit 0; fi
fi

# --- Build into a staging directory, then rename ----------------------------
rm -rf "${staging}"
runtime_openssl=""
npm_version=""
compile_node
prune_output
cd "${WORK_DIR}"

add_distribution_files "${staging}"
assert_package_complete "${staging}"
verify_static
if [[ -n "$deps_plan" ]]; then
  deps_tool record "$source_dir" --dest "$staging" --node "$version" <<< "$deps_plan"
  printf '\nCustom dependency build. See DEPENDENCIES.json for pins, sources and runtime versions.\n' >> "$staging/NOTICE"
elif [[ "${distribution_scope}" == local ]]; then
  printf '%s\n' "${local_options}" > "${staging}/.build-options"
fi
# Invalidate every cache proof before switching trees.
rm -f "${package}.sha256" "${package}.manifest.json"
rm -rf "${final_dir}"
mv "${staging}" "${final_dir}"
log "built: ${final_dir}/bin/node (${version}, OpenSSL ${runtime_openssl}${npm_version:+, npm ${npm_version}}, ${ARCH})"

pack_output
trap flush_log EXIT

# --- Clean up ---------------------------------------------------------------
cleanup_sources

maybe_sign_and_publish
elapsed=$(( $(date +%s) - start_epoch ))
log "SUCCESS: ${name} in $(( elapsed / 60 )) min"
success_msg="build succeeded: ${name} in $(( elapsed / 60 )) min. artifact: ${package} (sha256 $(cut -d' ' -f1 "${package}.sha256"))"
if [[ -n "${PUBLISH_GITHUB_REPO}" && "${distribution_scope}" == canonical ]]; then
  success_msg="${success_msg}; published to https://github.com/${PUBLISH_GITHUB_REPO}/releases/tag/node-${version}"
fi
notify "${success_msg}"
