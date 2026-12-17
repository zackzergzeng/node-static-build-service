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
# rename into place and pack. Run release.sh on the host to sign or publish.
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
       check-and-build.sh --preview-logs

  --preview-logs   Show the next log rotation and expiration without writing.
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
  MIN_WORK_MIB=5120        Free space for a build before custom dependency costs.
  MIN_OUTPUT_MIB=512       Free space for staging and packing.
  CHECK_LOG_MAX_MIB=10     Rotate the check log at startup. 0 disables rotation.
  CHECK_LOG_BACKUPS=5      Number of rotated check logs to retain (at least 1).
  BUILD_LOG_RETENTION_DAYS=30
                           Expire old compiler logs. 0 disables expiration.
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
  SKIP_GPG_VERIFY=1        Skip GPG verification of SHASUMS256.txt (warns).
  NODE_KEYRING             Local Node.js release keyring (.kbx). Default: download
                           nodejs/release-keys gpg/pubring.kbx, cached in WORK_DIR.
  KEYRING_MAX_AGE_DAYS=7   Refresh the cached keyring after this many days.
  KEEP_SOURCE=1            Keep the downloaded source tarball after a build.
  OUTPUT_UID, OUTPUT_GID   chown the finished output to this owner.

Use dependencies.openssl in the JSON file to change OpenSSL.
Run release.sh on the host for isolated verification, signing and publication.
USAGE
}

CHECK_ONLY=0
LIST_DEPS=0
PREVIEW_LOGS=0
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
  --preview-logs) PREVIEW_LOGS=1 ;;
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
if (( PREVIEW_LOGS + LIST_DEPS + CHECK_ONLY + SELECT_CONFIGURE_ARGS + PRINT_DISTRIBUTION + CHECK_PACKAGE_LAYOUT > 1 )); then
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
openssl_version=""
SKIP_GPG_VERIFY="${SKIP_GPG_VERIFY:-0}"
NODE_KEYRING="${NODE_KEYRING:-}"
KEYRING_MAX_AGE_DAYS="${KEYRING_MAX_AGE_DAYS:-7}"
KEEP_SOURCE="${KEEP_SOURCE:-0}"
ts() { date '+%Y-%m-%d %H:%M:%S %Z'; }
log() { echo "$(ts) $*"; }
die() { echo "$(ts) ERROR: $*" >&2; exit 1; }

# shellcheck source=.github/scripts/node-build.sh
source "$script_dir/node-build.sh"

[[ "${NODE_MAJOR}" =~ ^[0-9]+$ ]] || die "NODE_MAJOR must be an integer"
[[ -z "${NODE_VERSION}" || "${NODE_VERSION}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
  die "NODE_VERSION must look like v24.22.3"
[[ "${KEYRING_MAX_AGE_DAYS}" =~ ^[0-9]+$ ]] || die "KEYRING_MAX_AGE_DAYS must be an integer"
[[ -z "${OPENSSL_VERSION:-}" ]] || die "OPENSSL_VERSION was removed. Set dependencies.openssl in --config FILE instead."
for var in SIGN_KEY_ID GNUPGHOME GH_TOKEN GITHUB_TOKEN PUBLISH_GITHUB_REPO NOTIFY_WEBHOOK; do
  [[ -z "${!var:-}" ]] || die "Remove $var from the builder. Use release.sh on the host."
done
if [[ -n "${WITH_NPM+x}" ]]; then
  die "WITH_NPM is not supported; use WITHOUT_NPM=0 or WITHOUT_NPM=1"
fi
WITHOUT_NPM="${WITHOUT_NPM:-0}"
for flag in WITHOUT_NPM WITHOUT_COREPACK SKIP_GPG_VERIFY KEEP_SOURCE; do
  case "${!flag}" in 0|1) ;; *) die "${flag} must be 0 or 1" ;; esac
done

deps_tool() {
  python3 -B "$script_dir/node_deps.py" "$@"
}

check_space() {
  python3 -B "$script_dir/node_storage.py" space "$WORK_DIR" "$OUTPUT_ROOT" "$1" "$version" <<< "$deps_plan"
}

maintain_logs() {
  [[ ! -L "$LOG_DIR" ]] || die "refusing a symlink for LOG_DIR: $LOG_DIR"
  exec 8<"$LOG_DIR"
  if flock -n 8; then
    python3 -B "$script_dir/node_storage.py" logs "$LOG_DIR" "$PREVIEW_LOGS"
  else
    echo "Skipping log maintenance while another job uses $LOG_DIR" >&2
  fi
}

check_log_path() {
  [[ ! -L "$1" && ( ! -e "$1" || ( -f "$1" && -w "$1" && "$(stat -c %h "$1")" == 1 ) ) ]] ||
    die "unsafe or unwritable log file: $1"
}

if [[ "$PREVIEW_LOGS" == 1 ]]; then
  [[ -z "$config_arg" ]] || die "--preview-logs does not take --config"
  if [[ -d "$LOG_DIR" ]]; then
    echo "Log maintenance preview for $LOG_DIR. No files will change."
    maintain_logs
  else
    echo "No log directory at $LOG_DIR"
  fi
  exit 0
fi

# Read once. The same normalized plan determines the cache key and the build.
deps_plan=""
if [[ -n "$NODE_DEPS_FILE" ]]; then
  [[ "$LIST_DEPS" == 0 ]] || die "--list-deps reads the original sources. Omit --config and unset NODE_DEPS_FILE"
  deps_plan="$(WITHOUT_NPM="$WITHOUT_NPM" WITHOUT_COREPACK="$WITHOUT_COREPACK" deps_tool normalize "$NODE_DEPS_FILE")"
  configured_node="$(jq -r '.node // empty' <<< "$deps_plan")"
  if [[ -n "$configured_node" ]]; then
    [[ -z "$NODE_VERSION" || "v${NODE_VERSION#v}" == "$configured_node" ]] ||
      die "NODE_VERSION conflicts with the configured Node version"
    NODE_VERSION="$configured_node"
  fi
  openssl_version="$(jq -r '.dependencies.openssl | select(.from_node == null) | .version // empty' <<< "$deps_plan")"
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
maintain_logs >&2
# Keep a shared lock until all writers exit, including the final tee flush.
flock -s 8
check_log_path "$LOG_DIR/check-and-build.log"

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
if [[ -n "${NODE_PACKAGE_VERSION:-}" ]]; then
  [[ "$distribution_scope" == canonical && -z "$deps_plan" && -n "$NODE_VERSION" ]] ||
    die "NODE_PACKAGE_VERSION requires a pinned full build"
  upstream="$(python3 -B "$script_dir/node_policy.py" source "$NODE_PACKAGE_VERSION")"
  [[ "$upstream" == "$version" ]] || die "package version does not match the source"
fi
local_options="WITHOUT_NPM=${WITHOUT_NPM} WITHOUT_COREPACK=${WITHOUT_COREPACK}"
if [[ -n "$deps_plan" ]]; then
  profile="$(printf '%s' "$deps_plan" | sha256sum | cut -c1-16)"
  name="node-${version}-linux-${ARCH}-custom-${profile}"
elif [[ "${distribution_scope}" == "canonical" ]]; then
  name="node-${NODE_PACKAGE_VERSION:-$version}-linux-${ARCH}"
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

set_output_owner() {
  local -a files
  if [[ -n "${OUTPUT_UID:-}" ]]; then
    files=("${final_dir}" "${package}" "${package}.sha256")
    [[ -e "${package}.manifest.json" ]] && files+=("${package}.manifest.json")
    chown -R "${OUTPUT_UID}:${OUTPUT_GID:-${OUTPUT_UID}}" "${files[@]}" ||
      log "WARNING: chown failed"
  fi
}

cache_matches_options() {
  [[ -x "${final_dir}/bin/node" ]] || return 1
  # Never call an old static binary up to date after rebuilding the image.
  if [[ -f /etc/node-static-platform.json ]]; then
    python3 -B "$script_dir/node_platform.py" check "$final_dir" ||
      die "cache platform or notices changed or missing. Keep $final_dir and select a fresh BUILD_DATA_DIR or OUTPUT_ROOT"
  fi
  if [[ -n "$deps_plan" ]]; then
    deps_tool verify "$final_dir" --node "$version" <<< "$deps_plan" || die "custom cache verification failed"
    return 0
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
    if [[ -e "$package.asc" || -L "$package.asc" ]]; then
      die "archive missing for existing signature: $package.asc; local files kept"
    fi
    return 1
  fi
  [[ -f "$package" && -s "$package" && ! -L "$package" ]] || die "invalid cached archive: $package"
  hash="$(file_sha "$package")" || die "cannot read $package"
  if [[ -f /etc/node-static-platform.json ]] &&
     ! tar -xJOf "$package" "$name/platform.json" | cmp -s - /etc/node-static-platform.json; then
    die "archived platform changed or missing. Keep $package and select a fresh BUILD_DATA_DIR or OUTPUT_ROOT"
  fi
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
  # Only the isolated signing container may use the release keyring.
  if [[ -z "$cached_hash" && ( -e "$package.asc" || -L "$package.asc" ) ]]; then
    die "missing metadata for signed archive $package; preserve it for manual recovery"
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
      check_space repack
      pack_output
    fi
  fi
  set_output_owner
  exit 0
fi

if [[ "$LIST_DEPS" == 0 && "$CHECK_ONLY" == 0 ]]; then
  if [[ -e "$package.asc" || -L "$package.asc" ]]; then
    die "refusing to replace signed output. Keep $package and select a fresh BUILD_DATA_DIR or OUTPUT_ROOT"
  fi
  check_space build
  check_log_path "$LOG_DIR/build-$name.log"
  [[ -f /etc/alpine-release ]] || die "the build must run inside Alpine Linux (the service image)"
  check_build_tools
else
  check_space sources
fi
command -v gpg >/dev/null 2>&1 || [[ "${SKIP_GPG_VERIFY}" == "1" ]] || die "gpg is required"
JOBS="${JOBS:-$(default_jobs)}"
[[ "${JOBS}" =~ ^[1-9][0-9]*$ ]] || die "JOBS must be a positive integer"
archive="${WORK_DIR}/node-${version}.tar.gz"
donors=()
ossl=""
ossl_sha=""
source_dir="${WORK_DIR}/node-${version}"
staging="${OUTPUT_ROOT}/.staging-${name}"
build_log="${LOG_DIR}/build-${name}.log"
start_seconds=$SECONDS

cleanup_failed() {
  rm -rf "${staging}" "${source_dir}" "${WORK_DIR}"/gnupg-home.*
}
on_exit() {
  local status=$?
  if [[ "${status}" -ne 0 ]]; then
    cleanup_failed
    log "FAILED: ${name} (exit ${status}); build log: ${build_log}"
  fi
}
if [[ "$LIST_DEPS" == 1 || "$CHECK_ONLY" == 1 ]]; then
  trap 'cleanup_sources; flush_log' EXIT
else
  trap 'on_exit; flush_log' EXIT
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
compile_start=$SECONDS
compile_node
package_start=$SECONDS
prune_output
cd "${WORK_DIR}"

add_distribution_files "${staging}"
python3 -B "$script_dir/node_platform.py" package "$staging"
assert_package_complete "${staging}"
verify_static
if [[ -n "$deps_plan" ]]; then
  deps_tool record "$source_dir" --dest "$staging" --node "$version" <<< "$deps_plan"
  printf '\nCustom dependency build. See DEPENDENCIES.json for pins, sources and runtime versions.\n' >> "$staging/NOTICE"
elif [[ "${distribution_scope}" == local ]]; then
  printf '%s\n' "${local_options}" > "${staging}/.build-options"
else
  python3 -B "$script_dir/node_inventory.py" create "$staging" "$version" "$ARCH" \
    "$source_dir" "$archive" "$SKIP_GPG_VERIFY" "${configure_args[@]}"
fi
# Invalidate every cache proof before switching trees.
rm -f "${package}.sha256" "${package}.manifest.json"
rm -rf "${final_dir}"
mv "${staging}" "${final_dir}"
log "built: ${final_dir}/bin/node (${version}, OpenSSL ${runtime_openssl}${npm_version:+, npm ${npm_version}}, ${ARCH})"

pack_output
log "Build timing: source=$((compile_start - start_seconds))s compile=$((package_start - compile_start))s package=$((SECONDS - package_start))s"
trap flush_log EXIT

# --- Clean up ---------------------------------------------------------------
cleanup_sources

set_output_owner
elapsed=$((SECONDS - start_seconds))
log "SUCCESS: ${name} in $(( elapsed / 60 )) min"
