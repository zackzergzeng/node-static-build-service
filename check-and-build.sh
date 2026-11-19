#!/usr/bin/env bash
# Check nodejs.org for the newest stable release of NODE_MAJOR and, when this
# architecture has no static build of it yet, build a fully static node
# (--enable-static --fully-static, musl) in place. Runs inside the
# node-static-build-service container; every build dependency is installed by
# the Dockerfile, so nothing is installed at run time.
#
# Steps for a build: GPG-verify SHASUMS256.txt, download and SHA256-check the
# source, extract it fresh, optionally swap in OPENSSL_VERSION, configure,
# make install into a staging directory, verify version and static linkage,
# prune everything but bin/ (and lib/ for the full npm layout), add LICENSE and NOTICE,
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
Usage: check-and-build.sh [--check]

Environment:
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
                           canonical release asset. WITH_NPM=0 is the same
                           exclusion. npm and npx are JavaScript scripts, not
                           static executables.
  WITHOUT_COREPACK=0       Default keeps Node's own Corepack default. Set to
                           1 to pass --without-corepack when this Node version
                           still has that option (22 and 24). Node 26 has no
                           such option and the request fails. A value of 1
                           also forces the -local name and is not published.
  OPENSSL_VERSION          Replace the bundled OpenSSL (downloaded and
                           SHA256-checked from the OpenSSL GitHub release).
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
                           "Latest"), then uploads the tarball, .sha256, and
                           .asc (if present). Existing assets are skipped, never
                           overwritten. x64 and arm64 hosts append to the same
                           release.
  GH_TOKEN                 Fine-grained PAT with Contents: Read and write.
                           Read by the gh CLI from the environment; never
                           written to the repository. GITHUB_TOKEN is also
                           accepted.
  SIGN_KEY_ID              If set and the secret key is in GNUPGHOME, write a
                           detached armored signature (*.tar.xz.asc).
  GNUPGHOME                Signing keyring directory (gpg default if unset).
                           Mount it into the container; mode 700.
USAGE
}

CHECK_ONLY=0
SELECT_CONFIGURE_ARGS=0
PRINT_DISTRIBUTION=0
CHECK_PACKAGE_LAYOUT=0
PACKAGE_LAYOUT_DIR=""
case "${1:-}" in
  "") ;;
  --check) CHECK_ONLY=1 ;;
  --select-configure-args) SELECT_CONFIGURE_ARGS=1 ;;
  --print-distribution) PRINT_DISTRIBUTION=1 ;;
  --check-package-layout)
    PACKAGE_LAYOUT_DIR="${2:?}"
    CHECK_PACKAGE_LAYOUT=1
    ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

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

# Flags other than --prefix. The default passes no Corepack flag, so Node
# keeps its own default. --with-corepack is never passed. WITHOUT_COREPACK=1
# is accepted only when --without-corepack is still a real option.
select_configure_args() {
  local help
  help="$(cat)"
  [[ -n "${help}" ]] || die "configure --help produced no output"
  printf '%s\n' --enable-static
  printf '%s\n' --fully-static
  if [[ "${WITHOUT_COREPACK}" == "1" ]]; then
    if [[ "${help}" == *"--without-corepack"* ]]; then
      printf '%s\n' --without-corepack
    else
      die "WITHOUT_COREPACK=1 is not supported by this Node configure (no --without-corepack). Node 26 leaves Corepack off unless --with-corepack is passed, and this build does not pass --with-corepack."
    fi
  fi
  if [[ "${WITH_NPM}" != "1" ]]; then
    if [[ "${help}" == *"--without-npm"* ]]; then
      printf '%s\n' --without-npm
    else
      die "WITH_NPM=0 is not supported by this Node configure (no --without-npm)"
    fi
  fi
}

# WITHOUT_NPM is the exclusion. WITH_NPM=0 remains the same switch.
resolve_npm_exclusion() {
  local without="${WITHOUT_NPM:-}" with="${WITH_NPM:-}"
  if [[ -n "${without}" && "${without}" != "0" && "${without}" != "1" ]]; then
    die "WITHOUT_NPM must be 0 or 1"
  fi
  if [[ -n "${with}" && "${with}" != "0" && "${with}" != "1" ]]; then
    die "WITH_NPM must be 0 or 1"
  fi
  if [[ "${without}" == "1" && "${with}" == "1" ]] || [[ "${without}" == "0" && "${with}" == "0" ]]; then
    die "WITHOUT_NPM=${without} conflicts with WITH_NPM=${with}"
  fi
  if [[ "${without}" == "1" || "${with}" == "0" ]]; then
    WITH_NPM=0
  else
    WITH_NPM=1
  fi
}

# canonical: default full distribution, archive node-<version>-linux-<arch>.
# local: an explicit exclusion. That tree must not use the canonical name.
distribution_scope() {
  if [[ "${WITH_NPM}" == "1" && "${WITHOUT_COREPACK}" == "0" ]]; then
    printf '%s\n' canonical
  else
    printf '%s\n' local
  fi
}

[[ "${NODE_MAJOR}" =~ ^[0-9]+$ ]] || die "NODE_MAJOR must be an integer"
[[ -z "${NODE_VERSION}" || "${NODE_VERSION}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
  die "NODE_VERSION must look like v24.22.3"
[[ "${KEYRING_MAX_AGE_DAYS}" =~ ^[0-9]+$ ]] || die "KEYRING_MAX_AGE_DAYS must be an integer"
resolve_npm_exclusion
for flag in WITH_NPM WITHOUT_COREPACK SKIP_GPG_VERIFY KEEP_SOURCE; do
  case "${!flag}" in 0|1) ;; *) die "${flag} must be 0 or 1" ;; esac
done
case "${NOTIFY_FORMAT}" in plain|wecom|dingtalk|feishu) ;; *) die "NOTIFY_FORMAT must be plain, wecom, dingtalk or feishu" ;; esac

if [[ "${SELECT_CONFIGURE_ARGS}" -eq 1 ]]; then
  select_configure_args
  exit 0
fi
if [[ "${PRINT_DISTRIBUTION}" -eq 1 ]]; then
  distribution_scope
  exit 0
fi

mkdir -p "${OUTPUT_ROOT}" "${WORK_DIR}" "${LOG_DIR}"

# Everything below also goes to the persistent log.
exec > >(tee -a "${LOG_DIR}/check-and-build.log") 2>&1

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
    jq -r --arg major "${NODE_MAJOR}" '
      first(.[] | select((.version | test("^v" + $major + "\\.[0-9]+\\.[0-9]+$"))
                         and ((.files // []) | index("src") != null)) | .version) // empty'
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

default_jobs() {
  local cpus mem_kb by_mem
  cpus="$(nproc 2>/dev/null || echo 2)"
  mem_kb="$(awk '/^MemTotal:/ { print $2 }' /proc/meminfo 2>/dev/null || echo 0)"
  by_mem=$(( mem_kb / 2097152 ))
  (( by_mem >= 1 )) || by_mem=1
  (( cpus < by_mem )) && echo "${cpus}" || echo "${by_mem}"
}

# --- Build steps --------------------------------------------------------------
# These use the globals set before the build: version, archive, ossl,
# source_dir, staging, build_log, JOBS, WITH_NPM, OPENSSL_VERSION and
# OPENSSL_CONFIG_ARCH. verify_static sets runtime_openssl and npm_version.

# The image provides every tool; fail early with a clear message if not.
check_build_tools() {
  local tool missing=()
  for tool in make gcc g++ python3 tar readelf file; do
    command -v "${tool}" >/dev/null 2>&1 || missing+=("${tool}")
  done
  if [[ -n "${OPENSSL_VERSION}" ]]; then
    for tool in perl nasm; do
      command -v "${tool}" >/dev/null 2>&1 || missing+=("${tool}")
    done
  fi
  (( ${#missing[@]} == 0 )) ||
    die "missing build tools: ${missing[*]} (rebuild the image from the Dockerfile)"
}

# Extract a fresh source tree; the archive was SHA256-checked after download.
prepare_source() {
  log "[1/5] extracting a fresh node-${version} source tree"
  rm -rf "${source_dir}"
  tar --no-same-owner -xzf "${archive}" -C "${WORK_DIR}" || die "failed to extract ${archive}"
  [[ -d "${source_dir}" ]] || die "node archive did not create ${source_dir}"
}

replace_openssl() {
  if [[ -z "${OPENSSL_VERSION}" ]]; then
    log "[2/5] OPENSSL_VERSION is unset; keeping the OpenSSL shipped with Node.js"
    return 0
  fi
  log "[2/5] replacing bundled OpenSSL with ${OPENSSL_VERSION}"
  local actual
  cd "${source_dir}"
  rm -rf deps/openssl/openssl
  tar --no-same-owner -xzf "${ossl}" -C deps/openssl || die "failed to extract ${ossl}"
  [[ -d "deps/openssl/openssl-${OPENSSL_VERSION}" ]] ||
    die "OpenSSL archive did not contain openssl-${OPENSSL_VERSION}"
  mv "deps/openssl/openssl-${OPENSSL_VERSION}" deps/openssl/openssl

  # Node release archives are not Git repositories; neutralize the `git clean`
  # call so header regeneration can finish successfully.
  # shellcheck disable=SC2016  # $src_dir is literal Perl text
  sed -i 's/"git clean -f $src_dir"/"true"/' deps/openssl/config/generate_gypi.pl

  # OpenSSL's NASM preprocessor expects percent-prefixed conditionals.
  sed -i 's/#ifdef/%ifdef/g; s/#endif/%endif/g' \
    deps/openssl/openssl/crypto/perlasm/x86asm.pl

  # Do not run `make clean` here: it removes Node's pre-generated OpenSSL
  # configs for other architectures and breaks GYP.
  make -C deps/openssl/config "${OPENSSL_CONFIG_ARCH}" generate_headers

  actual="$(awk -F= '/^(MAJOR|MINOR|PATCH)=/{printf "%s%s", separator, $2; separator="."}' \
    deps/openssl/openssl/VERSION.dat)"
  [[ "${actual}" == "${OPENSSL_VERSION}" ]] ||
    die "bundled OpenSSL is ${actual}, expected ${OPENSSL_VERSION}"
}

compile_node() {
  local help="" arg
  local -a args=(--prefix="${staging}")
  cd "${source_dir}"
  help="$(./configure --help 2>&1)" || die "could not read ./configure --help"
  while IFS= read -r arg; do
    [[ -n "${arg}" ]] && args+=("${arg}")
  done < <(printf '%s\n' "${help}" | select_configure_args)
  if [[ "${WITH_NPM}" == "1" ]]; then
    log "[3/5] configuring (npm: installing the copy bundled with Node.js)"
  else
    log "[3/5] configuring (npm: skipped)"
  fi
  log "configure arguments: ${args[*]}"
  ./configure "${args[@]}"

  log "[4/5] compiling with JOBS=${JOBS}; compiler output goes to ${build_log}"
  if ! make -j"${JOBS}" install >"${build_log}" 2>&1; then
    tail -n 200 "${build_log}" >&2
    die "Node.js build failed; full log: ${build_log}"
  fi
}

# npm and npx are symlinks into the bundled npm tree. Their scripts use
# #!/usr/bin/env node, so the packaged bin directory has to be first on PATH.
require_npm_layout() {
  local root="$1" launcher target shebang resolved
  [[ -f "${root}/lib/node_modules/npm/bin/npm-cli.js" ]] ||
    die "npm CLI not found: ${root}/lib/node_modules/npm/bin/npm-cli.js"
  [[ -f "${root}/lib/node_modules/npm/bin/npx-cli.js" ]] ||
    die "npx CLI not found: ${root}/lib/node_modules/npm/bin/npx-cli.js"
  [[ -f "${root}/lib/node_modules/npm/package.json" ]] ||
    die "npm package.json not found"
  [[ -f "${root}/lib/node_modules/npm/LICENSE" ]] ||
    die "npm LICENSE not found under lib/node_modules/npm"
  for launcher in npm npx; do
    [[ -L "${root}/bin/${launcher}" ]] || die "bin/${launcher} is not a symlink"
    target="$(readlink "${root}/bin/${launcher}")"
    [[ "${target}" == "../lib/node_modules/npm/bin/${launcher}-cli.js" ]] ||
      die "bin/${launcher} points at ${target}"
  done
  for launcher in npm-cli.js npx-cli.js; do
    shebang="$(head -n 1 "${root}/lib/node_modules/npm/bin/${launcher}")"
    [[ "${shebang}" == "#!/usr/bin/env node" ]] ||
      die "${launcher} shebang is '${shebang}', expected #!/usr/bin/env node"
  done
  resolved="$(PATH="${root}/bin:/usr/bin:/bin" command -v node)" ||
    die "packaged node is not executable"
  [[ "${resolved}" == "${root}/bin/node" ]] ||
    die "PATH would run ${resolved} instead of ${root}/bin/node"
}

assert_package_complete() {
  local root="$1"
  [[ -x "${root}/bin/node" ]] ||
    die "incomplete package at ${root}: missing bin/node. Remove this directory and rebuild. It will not be reused or published over an existing release asset."
  [[ -s "${root}/LICENSE" && -s "${root}/NOTICE" ]] ||
    die "incomplete package at ${root}: missing LICENSE or NOTICE. Remove this directory and rebuild. It will not be reused or published over an existing release asset."
  if [[ "${WITH_NPM}" == "1" ]]; then
    require_npm_layout "${root}"
    [[ -s "${root}/LICENSE.npm" ]] ||
      die "incomplete package at ${root}: missing LICENSE.npm. Remove this directory and rebuild. It will not be reused or published over an existing release asset."
  fi
}

verify_static() {
  log "[5/5] verifying versions and static linkage"
  local node_bin="${staging}/bin/node" expected_npm
  [[ -x "${node_bin}" ]] || die "build finished without ${node_bin}"
  [[ "$("${node_bin}" --version)" == "${version}" ]] ||
    die "unexpected Node.js version: $("${node_bin}" --version), expected ${version}"
  runtime_openssl="$("${node_bin}" -p 'process.versions.openssl')"
  if [[ -n "${OPENSSL_VERSION}" ]]; then
    [[ "${runtime_openssl}" == "${OPENSSL_VERSION}" ]] ||
      die "unexpected runtime OpenSSL ${runtime_openssl}, expected ${OPENSSL_VERSION}"
  fi
  if [[ "${WITH_NPM}" == "1" ]]; then
    require_npm_layout "${staging}"
    expected_npm="$("${node_bin}" -p "require('${source_dir}/deps/npm/package.json').version")"
    # npm and npx start with #!/usr/bin/env node. This PATH puts the packaged
    # node first, ahead of any node installed on the host.
    npm_version="$(PATH="${staging}/bin:/usr/bin:/bin" "${staging}/bin/npm" --version)" ||
      die "npm --version failed"
    [[ "${npm_version}" == "${expected_npm}" ]] ||
      die "unexpected npm version: ${npm_version}, expected ${expected_npm}"
    PATH="${staging}/bin:/usr/bin:/bin" "${staging}/bin/npx" --version >/dev/null ||
      die "npx --version failed"
  fi
  if readelf -l "${node_bin}" | grep -q 'Requesting program interpreter'; then
    die "binary contains a dynamic program interpreter"
  fi
  if readelf -d "${node_bin}" | grep -q '(NEEDED)'; then
    die "binary contains a dynamic library dependency"
  fi
  file "${node_bin}"
}

# Keep bin/ only (plus lib/, where npm lives, with WITH_NPM=1).
# LICENSE and NOTICE are added after the staging directory is renamed into place.
prune_output() {
  local entry base
  for entry in "${staging}"/*; do
    [[ -e "${entry}" || -L "${entry}" ]] || continue
    base="$(basename "${entry}")"
    [[ "${base}" == bin ]] && continue
    [[ "${WITH_NPM}" == "1" && "${base}" == lib ]] && continue
    rm -rf "${entry}"
  done
}

if [[ "${CHECK_PACKAGE_LAYOUT}" -eq 1 ]]; then
  assert_package_complete "${PACKAGE_LAYOUT_DIR}"
  exit 0
fi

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
if [[ "${distribution_scope}" == "canonical" ]]; then
  name="node-${version}-linux-${ARCH}"
else
  name="node-${version}-linux-${ARCH}-local"
fi
final_dir="${OUTPUT_ROOT}/${name}"
package="${OUTPUT_ROOT}/${name}.tar.xz"

pack_output() {
  local tmp="${OUTPUT_ROOT}/.${name}.tar.xz.tmp"
  rm -f "${tmp}"
  tar -C "${OUTPUT_ROOT}" -cJf "${tmp}" "${name}"
  mv -f "${tmp}" "${package}"
  (cd "${OUTPUT_ROOT}" && sha256sum "${name}.tar.xz" > "${name}.tar.xz.sha256.tmp" &&
     mv -f "${name}.tar.xz.sha256.tmp" "${name}.tar.xz.sha256")
  if [[ "${distribution_scope}" == "canonical" ]]; then
    jq -n \
      --arg archive "$(basename "${package}")" \
      --arg sha "$(awk 'NR==1 { print tolower($1) }' "${package}.sha256")" \
      '{distribution:"full", archive:$archive, sha256:$sha, npm:true, npx:true,
        licenses:["LICENSE","LICENSE.npm","NOTICE"]}' \
      > "${package}.manifest.json"
  fi
  log "packed: ${package} ($(cut -d' ' -f1 "${package}.sha256"))"
}

# Copy redistribution notices into $1 (the artifact directory).
# Pass 1 as $2 on a fresh build: Node's LICENSE is required, and npm's LICENSE
# is required when WITH_NPM=1. On a re-pack of an existing tree, missing
# licenses are only warned about.
add_distribution_files() {
  local dest="$1" require="${2:-0}" npm_lic

  if [[ -n "${source_dir:-}" && -f "${source_dir}/LICENSE" ]]; then
    cp -f "${source_dir}/LICENSE" "${dest}/LICENSE"
  fi
  if [[ "${require}" == "1" ]]; then
    [[ -f "${dest}/LICENSE" ]] || die "Node.js LICENSE not found at ${source_dir:-?}/LICENSE"
  elif [[ ! -f "${dest}/LICENSE" ]]; then
    log "WARNING: Node.js LICENSE is missing from ${dest}; packing without it"
  fi

  if [[ "${WITH_NPM}" == "1" ]]; then
    npm_lic="${dest}/lib/node_modules/npm/LICENSE"
    if [[ -f "${npm_lic}" ]]; then
      cp -f "${npm_lic}" "${dest}/LICENSE.npm"
    elif [[ "${require}" == "1" ]]; then
      die "npm LICENSE not found at ${npm_lic}"
    else
      log "WARNING: npm LICENSE not found at ${npm_lic}"
    fi
  fi

  cat > "${dest}/NOTICE" <<'NOTICE'
This archive is an unofficial community build of Node.js, produced by
node-static-build-service:

  https://github.com/zackzergzeng/node-static-build-service

It is not affiliated with, endorsed by, or sponsored by the OpenJS
Foundation or the Node.js project.

This node binary is fully statically linked (--enable-static
--fully-static). It cannot load native addons.

License texts for Node.js and its bundled components are in the LICENSE
file in this directory. A full archive also includes npm's license in
LICENSE.npm (and at lib/node_modules/npm/LICENSE). npm and npx are
JavaScript scripts run by bin/node through #!/usr/bin/env node; they are
not static executables. Put this archive's bin directory first on PATH.
Corepack follows this Node.js version's default install. This build does
not pass --with-corepack and does not download yarn or pnpm.
WITHOUT_COREPACK=1 is a local exclusion only, and only where configure
still accepts --without-corepack. This build does not include the TC39
Temporal JavaScript API.
NOTICE
}

sign_package() {
  [[ -n "${SIGN_KEY_ID}" ]] || return 0
  if [[ -s "${package}.asc" ]]; then
    log "signature already exists: ${package}.asc"
    return 0
  fi
  if ! command -v gpg >/dev/null 2>&1; then
    log "WARNING: SIGN_KEY_ID is set but gpg is not installed"
    return 1
  fi
  if ! gpg --batch --list-secret-keys --with-colons "${SIGN_KEY_ID}" >/dev/null 2>&1; then
    log "WARNING: SIGN_KEY_ID ${SIGN_KEY_ID} not found in ${GNUPGHOME:-~/.gnupg}"
    return 1
  fi
  local tmp="${package}.asc.tmp"
  rm -f "${tmp}"
  if ! gpg --batch --yes --pinentry-mode loopback --detach-sign --armor \
        -u "${SIGN_KEY_ID}" --output "${tmp}" "${package}"; then
    rm -f "${tmp}"
    log "WARNING: GPG signing of ${package} failed"
    return 1
  fi
  mv -f "${tmp}" "${package}.asc"
  log "signed: ${package}.asc"
}

# Run gh against PUBLISH_GITHUB_REPO. Prompts and update nags are disabled.
# The token is taken from GH_TOKEN or GITHUB_TOKEN; it is never logged.
gh_cmd() {
  GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 \
    gh --repo "${PUBLISH_GITHUB_REPO}" "$@"
}

gh_has_auth() {
  if [[ -n "${GH_TOKEN:-}" || -n "${GITHUB_TOKEN:-}" ]]; then
    return 0
  fi
  GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 gh auth status >/dev/null 2>&1
}

write_release_notes() {
  local dest="$1" alpine_ver ossl
  alpine_ver="$(cat /etc/alpine-release 2>/dev/null || echo unknown)"
  ossl="${runtime_openssl:-}"
  if [[ -z "${ossl}" && -x "${final_dir}/bin/node" ]]; then
    ossl="$("${final_dir}/bin/node" -p 'process.versions.openssl' 2>/dev/null || true)"
  fi
  if [[ -z "${ossl}" && -n "${OPENSSL_VERSION}" ]]; then
    ossl="${OPENSSL_VERSION}"
  fi
  [[ -n "${ossl}" ]] || ossl="the OpenSSL bundled with this Node.js release"

  cat > "${dest}" <<NOTES
This is an unofficial community build of Node.js ${version}, produced by
[node-static-build-service](https://github.com/${PUBLISH_GITHUB_REPO}).

It is **not affiliated with, endorsed by, or sponsored by** the OpenJS
Foundation or the Node.js project.

The \`node\` binary is fully statically linked (\`--enable-static --fully-static\`)
and **cannot load native addons**. This canonical archive also contains the
npm and npx bundled with this Node.js release. Those are JavaScript
scripts, not static executables. Put the archive's \`bin\` directory first
on \`PATH\` so \`#!/usr/bin/env node\` runs this \`node\`. Corepack follows
that Node.js version's own default. This build does not pass
\`--with-corepack\` and does not download yarn or pnpm. The TC39 Temporal
JavaScript API is not included.

Official Node.js release notes: https://github.com/nodejs/node/releases/tag/${version}

## Verify a download

\`\`\`sh
sha256sum -c node-${version}-linux-x64.tar.xz.sha256   # macOS: shasum -a 256 -c
# If a .asc asset is present, import the project's public key, then:
gpg --verify node-${version}-linux-x64.tar.xz.asc node-${version}-linux-x64.tar.xz
\`\`\`

Replace \`x64\` with \`arm64\` as needed. A \`.manifest.json\` asset records
that this archive is a full distribution and repeats its sha256. An older
asset with the same tar name but no manifest is not treated as this package
and is not overwritten. \`WITH_NPM=0\` and \`WITHOUT_COREPACK=1\` stay on
the build machine under a \`-local\` name and are not uploaded here.

## Build

- Alpine: ${alpine_ver}
- OpenSSL: ${ossl}
- Architecture is in the asset filename (\`linux-x64\` or \`linux-arm64\`)

x64 and arm64 builders append their assets to this same release.
NOTES
}

# Create the node-v<version> release if it does not exist yet. Never mark it
# as the repository "Latest" release (that name is reserved for project tags
# such as 0.1.0). A concurrent create from the other architecture is fine.
ensure_github_release() {
  local tag="$1" notes
  if gh_cmd release view "${tag}" --json tagName >/dev/null 2>&1; then
    log "GitHub release ${tag} already exists"
    return 0
  fi
  notes="$(mktemp "${WORK_DIR}/release-notes.XXXXXX")"
  write_release_notes "${notes}"
  if gh_cmd release create "${tag}" \
        --title "Node.js ${version} static (unofficial build)" \
        --notes-file "${notes}" \
        --latest=false; then
    rm -f "${notes}"
    log "created GitHub release ${tag} (not marked Latest)"
    return 0
  fi
  rm -f "${notes}"
  if gh_cmd release view "${tag}" --json tagName >/dev/null 2>&1; then
    log "GitHub release ${tag} already exists (created concurrently)"
    return 0
  fi
  log "WARNING: failed to create GitHub release ${tag}"
  return 1
}

release_has_asset() {
  local tag="$1" name="$2"
  gh_cmd release view "${tag}" --json assets --jq '.assets[].name' 2>/dev/null |
    grep -Fxq "${name}"
}

# Upload $2 to release $1. Never use --clobber; skip if the name is already there.
upload_release_asset() {
  local tag="$1" file="$2" base
  base="$(basename "${file}")"
  if release_has_asset "${tag}" "${base}"; then
    log "GitHub release ${tag} already has ${base}; not overwriting"
    return 0
  fi
  if gh_cmd release upload "${tag}" "${file}"; then
    log "uploaded ${base} to ${tag}"
    LAST_PUBLISH_UPLOADED=1
    return 0
  fi
  if release_has_asset "${tag}" "${base}"; then
    log "GitHub release ${tag} already has ${base}; not overwriting"
    return 0
  fi
  log "WARNING: failed to upload ${base} to release ${tag}"
  return 1
}

publish_artifacts() {
  local rc=0 file tag
  LAST_PUBLISH_UPLOADED=0
  tag="node-${version}"
  if [[ "${distribution_scope}" != "canonical" ]]; then
    log "not publishing ${package}: exclusions produce a -local archive, not the canonical full asset"
    return 0
  fi
  if [[ ! -s "${package}.manifest.json" ]]; then
    log "WARNING: refusing to publish ${package} without a full-distribution manifest"
    return 1
  fi

  if [[ ! "${PUBLISH_GITHUB_REPO}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
    log "WARNING: PUBLISH_GITHUB_REPO must look like owner/repo"
    return 1
  fi
  if ! command -v gh >/dev/null 2>&1; then
    log "WARNING: PUBLISH_GITHUB_REPO is set but gh is not installed"
    return 1
  fi
  if ! gh_has_auth; then
    log "WARNING: PUBLISH_GITHUB_REPO is set but neither GH_TOKEN nor GITHUB_TOKEN is available, and gh is not logged in"
    return 1
  fi
  if ! ensure_github_release "${tag}"; then
    return 1
  fi

  for file in "${package}" "${package}.sha256" "${package}.manifest.json"; do
    if [[ ! -s "${file}" ]]; then
      log "WARNING: missing ${file}"
      rc=1
      continue
    fi
    upload_release_asset "${tag}" "${file}" || rc=1
  done
  if [[ -s "${package}.asc" ]]; then
    upload_release_asset "${tag}" "${package}.asc" || rc=1
  fi
  return "${rc}"
}

# Sign and/or publish after a successful pack. Failures are logged and
# notified; local artifacts are never deleted. Also chowns finished output
# when OUTPUT_UID is set.
maybe_sign_and_publish() {
  local files release_url
  LAST_PUBLISH_RC=0
  LAST_PUBLISH_UPLOADED=0

  if [[ -n "${SIGN_KEY_ID}" ]]; then
    if ! sign_package; then
      notify "signing failed: ${name}; local artifact kept: ${package}"
    fi
  fi

  if [[ -n "${OUTPUT_UID:-}" ]]; then
    files=("${final_dir}" "${package}" "${package}.sha256")
    [[ -e "${package}.asc" ]] && files+=("${package}.asc")
    chown -R "${OUTPUT_UID}:${OUTPUT_GID:-${OUTPUT_UID}}" "${files[@]}" ||
      log "WARNING: chown failed"
  fi

  if [[ -n "${PUBLISH_GITHUB_REPO}" ]]; then
    release_url="https://github.com/${PUBLISH_GITHUB_REPO}/releases/tag/node-${version}"
    if publish_artifacts; then
      LAST_PUBLISH_RC=0
      log "publish complete: ${release_url}"
    else
      LAST_PUBLISH_RC=1
      log "WARNING: publish failed; local artifacts kept: ${package}"
      notify "publish failed: ${name}; local artifact kept: ${package}"
    fi
  fi
}

# --- Check only -------------------------------------------------------------
if [[ "${CHECK_ONLY}" -eq 1 ]]; then
  if [[ -x "${final_dir}/bin/node" ]]; then
    log "STATUS: up to date, already built: ${final_dir}/bin/node"
  else
    log "STATUS: new release, not built yet: ${final_dir}"
  fi
  check_dir="$(mktemp -d "${WORK_DIR}/check.XXXXXX")"
  trap 'rm -rf "${check_dir}"' EXIT
  fetch_verified_shasums "${check_dir}/SHASUMS256.txt"
  sha="$(expected_sha "${check_dir}/SHASUMS256.txt" "node-${version}.tar.gz")"
  [[ "${sha}" =~ ^[0-9a-f]{64}$ ]] || die "SHASUMS256.txt has no entry for node-${version}.tar.gz"
  log "node-${version}.tar.gz sha256 ${sha}"
  exit 0
fi

# --- Single instance --------------------------------------------------------
exec 9>"${WORK_DIR}/.lock"
if ! flock -n 9; then
  log "another check-and-build is running; exiting"
  exit 0
fi

if [[ -x "${final_dir}/bin/node" ]]; then
  log "already built: ${final_dir}/bin/node"
  add_distribution_files "${final_dir}" 1
  assert_package_complete "${final_dir}"
  if [[ ! -s "${package}" || ! -s "${package}.sha256" ]]; then
    pack_output
  fi
  maybe_sign_and_publish
  if [[ -n "${PUBLISH_GITHUB_REPO}" && "${LAST_PUBLISH_RC}" -eq 0 && "${LAST_PUBLISH_UPLOADED}" -eq 1 ]]; then
    notify "published: ${name} to https://github.com/${PUBLISH_GITHUB_REPO}/releases/tag/node-${version} (sha256 $(cut -d' ' -f1 "${package}.sha256"))"
  fi
  exit 0
fi

[[ -f /etc/alpine-release ]] || die "the build must run inside Alpine Linux (the service image)"
check_build_tools
command -v gpg >/dev/null 2>&1 || [[ "${SKIP_GPG_VERIFY}" == "1" ]] || die "gpg is required"
if [[ -n "${PUBLISH_GITHUB_REPO}" ]]; then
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
sums="${WORK_DIR}/SHASUMS256-${version}.txt"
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
trap on_exit EXIT

notify "starting build ${name} (JOBS=${JOBS})"
log "building ${name} with JOBS=${JOBS}"

# --- Download and verify ----------------------------------------------------
fetch_verified_shasums "${sums}"
sha="$(expected_sha "${sums}" "node-${version}.tar.gz")"
[[ "${sha}" =~ ^[0-9a-f]{64}$ ]] || die "SHASUMS256.txt has no entry for node-${version}.tar.gz"
if [[ -f "${archive}" ]] && echo "${sha}  ${archive}" | sha256sum -c - >/dev/null 2>&1; then
  log "reusing verified ${archive}"
else
  log "downloading node-${version}.tar.gz"
  download "${archive}" "${DIST_URL}/${version}/node-${version}.tar.gz" ||
    die "failed to download node-${version}.tar.gz"
  echo "${sha}  ${archive}" | sha256sum -c - || { rm -f "${archive}"; die "checksum mismatch for ${archive}"; }
fi

ossl=""
if [[ -n "${OPENSSL_VERSION}" ]]; then
  ossl="${WORK_DIR}/openssl-${OPENSSL_VERSION}.tar.gz"
  ossl_url="https://github.com/openssl/openssl/releases/download/openssl-${OPENSSL_VERSION}/openssl-${OPENSSL_VERSION}.tar.gz"
  download "${ossl}" "${ossl_url}" || die "failed to download ${ossl_url}"
  download "${ossl}.sha256" "${ossl_url}.sha256" || die "failed to download ${ossl_url}.sha256"
  ossl_sha="$(grep -oE '[0-9a-fA-F]{64}' "${ossl}.sha256" | head -n 1 | tr 'A-F' 'a-f')"
  [[ -n "${ossl_sha}" ]] || die "no checksum in ${ossl}.sha256"
  echo "${ossl_sha}  ${ossl}" | sha256sum -c - || die "checksum mismatch for ${ossl}"
fi

# --- Build into a staging directory, then rename ----------------------------
rm -rf "${staging}"
runtime_openssl=""
npm_version=""
prepare_source
replace_openssl
compile_node
verify_static
prune_output
cd "${WORK_DIR}"

rm -rf "${final_dir}"
mv "${staging}" "${final_dir}"
log "built: ${final_dir}/bin/node (${version}, OpenSSL ${runtime_openssl}${npm_version:+, npm ${npm_version}}, ${ARCH})"

add_distribution_files "${final_dir}" 1
assert_package_complete "${final_dir}"
pack_output
maybe_sign_and_publish

# --- Clean up ---------------------------------------------------------------
rm -rf "${source_dir}" "${sums}" "${sums}.asc"
[[ "${KEEP_SOURCE}" == "1" ]] || rm -f "${archive}" "${WORK_DIR}"/openssl-*.tar.gz*

elapsed=$(( $(date +%s) - start_epoch ))
log "SUCCESS: ${name} in $(( elapsed / 60 )) min"
success_msg="build succeeded: ${name} in $(( elapsed / 60 )) min. artifact: ${package} (sha256 $(cut -d' ' -f1 "${package}.sha256"))"
if [[ -n "${PUBLISH_GITHUB_REPO}" ]]; then
  if [[ "${LAST_PUBLISH_RC}" -eq 0 ]]; then
    success_msg="${success_msg}; published to https://github.com/${PUBLISH_GITHUB_REPO}/releases/tag/node-${version}"
  else
    success_msg="${success_msg}; publish failed, local artifact kept"
  fi
fi
notify "${success_msg}"
