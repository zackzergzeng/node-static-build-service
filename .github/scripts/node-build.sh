#!/usr/bin/env bash
# Sourced by check-and-build.sh and the offline build tests.
# shellcheck disable=SC2034,SC2154  # Inputs and results belong to the sourcing script.

# Flags other than --prefix. The default passes no Corepack flag, so Node
# keeps its own default. --with-corepack is never passed. WITHOUT_COREPACK=1
# is accepted only when --without-corepack is still a real option.
select_configure_args() {
  local help="$1"
  [[ -n "${help}" ]] || die "configure --help produced no output"
  # Node 22 advertises --enable-static. Recent versions always build
  # libnode.a and hide the deprecated flag. --fully-static links the executable.
  configure_args=()
  if [[ "$help" == *"--enable-static"* ]]; then
    configure_args+=(--enable-static)
  fi
  configure_args+=(--fully-static)
  if [[ "${WITHOUT_COREPACK}" == "1" ]]; then
    if [[ "${help}" == *"--without-corepack"* ]]; then
      configure_args+=(--without-corepack)
    else
      die "WITHOUT_COREPACK=1 is not supported by this Node configure (no --without-corepack). Node 26 leaves Corepack off unless --with-corepack is passed, and this build does not pass --with-corepack."
    fi
  fi
  if [[ "${WITHOUT_NPM}" == "1" ]]; then
    if [[ "${help}" == *"--without-npm"* ]]; then
      configure_args+=(--without-npm)
    else
      die "WITHOUT_NPM=1 is not supported by this Node configure (no --without-npm)"
    fi
  fi
}

# canonical: default full distribution, archive node-<version>-linux-<arch>.
# local: dependency overrides and explicit exclusions use separate names.
distribution_scope() {
  if [[ -z "${deps_plan:-}" && "${WITHOUT_NPM}" == "0" && "${WITHOUT_COREPACK}" == "0" ]]; then
    printf '%s\n' canonical
  else
    printf '%s\n' local
  fi
}

# Hosts can report more RAM in /proc/meminfo than the container can use.
default_jobs() {
  local cgroup="${1:-/sys/fs/cgroup}" cpus mem_kb by_mem file limit
  cpus="$(nproc 2>/dev/null || echo 2)"
  mem_kb="$(awk '/^MemTotal:/ { print $2 }' /proc/meminfo 2>/dev/null || echo 0)"
  for file in "$cgroup/memory.max" "$cgroup/memory/memory.limit_in_bytes"; do
    [[ -r "$file" ]] || continue
    read -r limit < "$file" || continue
    if [[ "$limit" =~ ^[0-9]+$ ]] && (( limit / 1024 < mem_kb )); then
      mem_kb=$(( limit / 1024 ))
    fi
  done
  by_mem=$(( mem_kb / 2097152 ))
  (( by_mem >= 1 )) || by_mem=1
  (( cpus < by_mem )) && echo "$cpus" || echo "$by_mem"
}

# --- Build steps --------------------------------------------------------------
# These use the globals set before the build: version, archive, ossl,
# source_dir, staging, build_log, JOBS, WITHOUT_NPM, openssl_version and
# OPENSSL_CONFIG_ARCH. prepare_source selects node_changelog.
# verify_static sets runtime_openssl and npm_version.

# The image provides every tool; fail early with a clear message if not.
check_build_tools() {
  local tool missing=()
  for tool in make gcc g++ python3 tar readelf file; do
    command -v "${tool}" >/dev/null 2>&1 || missing+=("${tool}")
  done
  if [[ -n "${openssl_version}" ]]; then
    for tool in perl nasm; do
      command -v "${tool}" >/dev/null 2>&1 || missing+=("${tool}")
    done
  fi
  (( ${#missing[@]} == 0 )) ||
    die "missing build tools: ${missing[*]} (rebuild the image from the Dockerfile)"
}

# Donor archives follow the exact same trust path as the base Node release.
fetch_node_source() {
  local version="$1" sha sums="$WORK_DIR/SHASUMS256-$1.txt" archive="$WORK_DIR/node-$1.tar.gz"
  fetch_verified_shasums "$sums"
  sha="$(expected_sha "$sums" "node-$version.tar.gz")"
  [[ "$sha" =~ ^[0-9a-f]{64}$ ]] || die "SHASUMS256.txt has no entry for node-$version.tar.gz"
  if [[ -f "$archive" && "$(file_sha "$archive")" == "$sha" ]]; then
    log "reusing verified $archive"
  else
    log "downloading node-$version.tar.gz"
    download "$archive" "$DIST_URL/$version/node-$version.tar.gz" ||
      die "failed to download node-$version.tar.gz"
    [[ "$(file_sha "$archive")" == "$sha" ]] || { rm -f "$archive"; die "checksum mismatch for $archive"; }
  fi
}

cleanup_sources() {
  local v
  rm -rf "$source_dir"
  for v in "$version" "${donors[@]}"; do
    rm -f "$WORK_DIR/SHASUMS256-$v.txt" "$WORK_DIR/SHASUMS256-$v.txt.asc"
    [[ "$KEEP_SOURCE" == 1 ]] || rm -f "$WORK_DIR/node-$v.tar.gz"
  done
  if [[ "$KEEP_SOURCE" != 1 && -n "${ossl:-}" ]]; then rm -f "$ossl" "$ossl.sha256"; fi
}

# Extract a fresh source tree; the archive was SHA256-checked after download.
prepare_source() {
  local major="${version#v}" file
  log "[1/5] extracting a fresh node-${version} source tree"
  rm -rf "${source_dir}"
  tar --no-same-owner -xzf "${archive}" -C "${WORK_DIR}" || die "failed to extract ${archive}"
  [[ -d "${source_dir}" ]] || die "node archive did not create ${source_dir}"

  # Match Node's binary tarball rule. A pinned version can override NODE_MAJOR.
  node_changelog="${source_dir}/doc/changelogs/CHANGELOG_V${major%%.*}.md"
  [[ -f "${node_changelog}" ]] || node_changelog="${source_dir}/CHANGELOG.md"
  for file in "${source_dir}/README.md" "${node_changelog}" "${source_dir}/LICENSE"; do
    [[ -f "${file}" && -s "${file}" ]] || die "missing or empty source file: ${file}"
  done
}

openssl_source_version() {
  awk -F= '/^(MAJOR|MINOR|PATCH)=/{printf "%s%s", separator, $2; separator="."}
           /^BUILD_METADATA=./{printf "+%s", $2}' "$1/VERSION.dat"
}

replace_openssl() {
  if [[ -z "${openssl_version}" ]]; then
    log "[2/5] keeping the OpenSSL shipped with Node.js"
    return 0
  fi
  local actual url expected=""
  cd "${source_dir}" || die "cannot enter ${source_dir}"
  expected="$(jq -r '.dependencies.openssl.sha256 // empty' <<< "$deps_plan")"
  if [[ -z "$expected" && "$(openssl_source_version deps/openssl/openssl)" == "$openssl_version" ]]; then
    log "[2/5] OpenSSL $openssl_version is already bundled"
    return
  fi
  [[ "$openssl_version" != *+quic ]] || die "OpenSSL $openssl_version requires from_node"
  log "[2/5] replacing bundled OpenSSL with ${openssl_version}"
  ossl="$WORK_DIR/openssl-$openssl_version.tar.gz"
  url="https://github.com/openssl/openssl/releases/download/openssl-$openssl_version/openssl-$openssl_version.tar.gz"
  download "$ossl" "$url" || die "failed to download $url"
  download "$ossl.sha256" "$url.sha256" || die "failed to download $url.sha256"
  ossl_sha="$(grep -oE '[0-9a-fA-F]{64}' "$ossl.sha256" | head -n 1 | tr 'A-F' 'a-f')"
  [[ -n "$ossl_sha" && "$(file_sha "$ossl")" == "$ossl_sha" ]] || die "checksum mismatch for $ossl"
  [[ -z "$expected" || "$expected" == "$ossl_sha" ]] || die "OpenSSL does not match configured sha256"
  rm -rf deps/openssl/openssl
  tar --no-same-owner -xzf "${ossl}" -C deps/openssl || die "failed to extract ${ossl}"
  [[ -d "deps/openssl/openssl-${openssl_version}" ]] ||
    die "OpenSSL archive did not contain openssl-${openssl_version}"
  mv "deps/openssl/openssl-${openssl_version}" deps/openssl/openssl
  actual="$(openssl_source_version deps/openssl/openssl)"
  [[ "${actual}" == "${openssl_version}" ]] ||
    die "bundled OpenSSL is ${actual}, expected ${openssl_version}"
  [[ "${CHECK_ONLY:-0}" == 0 ]] || return 0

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
}

compile_node() {
  local help
  cd "${source_dir}" || die "cannot enter ${source_dir}"
  help="$(./configure --help 2>&1)" || die "could not read ./configure --help"
  select_configure_args "${help}"
  configure_args+=(--prefix="${staging}")
  if [[ "${WITHOUT_NPM}" == "0" ]]; then
    log "[3/5] configuring with npm and npx"
  else
    log "[3/5] configuring (npm: skipped)"
  fi
  log "configure arguments: ${configure_args[*]}"
  ./configure "${configure_args[@]}"
  python3 -B "$script_dir/node_icu.py"

  log "[4/5] compiling with JOBS=${JOBS}; compiler output goes to ${build_log}"
  if ! make -j"${JOBS}" install >"${build_log}" 2>&1; then
    tail -n 200 "${build_log}" >&2
    die "Node.js build failed; full log: ${build_log}"
  fi
}

# npm and npx are symlinks into the bundled npm tree. Their scripts use
# #!/usr/bin/env node, so the packaged bin directory has to be first on PATH.
require_npm_layout() {
  local root="$1" launcher target cli shebang resolved
  [[ -f "${root}/lib/node_modules/npm/package.json" ]] ||
    die "npm package.json not found"
  [[ -f "${root}/lib/node_modules/npm/LICENSE" ]] ||
    die "npm LICENSE not found under lib/node_modules/npm"
  for launcher in npm npx; do
    [[ -L "${root}/bin/${launcher}" ]] || die "bin/${launcher} is not a symlink"
    target="$(readlink "${root}/bin/${launcher}")"
    [[ "${target}" == "../lib/node_modules/npm/bin/${launcher}-cli.js" ]] ||
      die "bin/${launcher} points at ${target}"
    cli="${root}/lib/node_modules/npm/bin/${launcher}-cli.js"
    [[ -f "${cli}" && -x "${cli}" ]] || die "missing or non-executable CLI: ${cli}"
    shebang="$(head -n 1 "${cli}")"
    [[ "${shebang}" == "#!/usr/bin/env node" ]] ||
      die "${cli} shebang is '${shebang}', expected #!/usr/bin/env node"
  done
  resolved="$(PATH="${root}/bin:/usr/bin:/bin" command -v node)" ||
    die "packaged node is not executable"
  [[ "${resolved}" == "${root}/bin/node" ]] ||
    die "PATH would run ${resolved} instead of ${root}/bin/node"
}

assert_package_complete() {
  local root="$1" file
  [[ -x "${root}/bin/node" ]] ||
    die "incomplete package at ${root}: missing bin/node. Remove this directory and rebuild. It will not be reused or published over an existing release asset."
  [[ -s "${root}/LICENSE" && -s "${root}/NOTICE" ]] ||
    die "incomplete package at ${root}: missing LICENSE or NOTICE. Remove this directory and rebuild. It will not be reused or published over an existing release asset."
  # Older caches predate the two upstream docs. New builds and extracted
  # workflow artifacts must always contain both.
  if [[ "${2:-}" != cached || -e "${root}/README.md" || -e "${root}/CHANGELOG.md" ]]; then
    for file in README.md CHANGELOG.md; do
      [[ -f "${root}/${file}" && -s "${root}/${file}" && ! -L "${root}/${file}" ]] ||
        die "incomplete package at ${root}: missing or invalid ${file}"
    done
  fi
  if [[ -d "${root}/lib/node_modules/corepack" || -L "${root}/bin/corepack" || -e "${root}/bin/corepack" ]]; then
    [[ -x "${root}/bin/corepack" && "$(readlink "${root}/bin/corepack")" == ../lib/node_modules/corepack/dist/corepack.js ]] ||
      die "incomplete package at ${root}: missing or broken bin/corepack launcher"
  fi
  if [[ "${WITHOUT_NPM}" == "0" ]]; then
    require_npm_layout "${root}"
    [[ -s "${root}/LICENSE.npm" ]] ||
      die "incomplete package at ${root}: missing LICENSE.npm. Remove this directory and rebuild. It will not be reused or published over an existing release asset."
  fi
}

verify_static() {
  log "[5/5] verifying versions and static linkage"
  local node_bin="${staging}/bin/node" expected_npm corepack cli actual
  actual="$("${node_bin}" --version)" || die "node --version failed"
  [[ "${actual}" == "${version}" ]] ||
    die "unexpected Node.js version: ${actual}, expected ${version}"
  runtime_openssl="$("${node_bin}" -p 'process.versions.openssl')"
  if [[ -n "${openssl_version}" ]]; then
    [[ "${runtime_openssl}" == "${openssl_version}" ]] ||
      die "unexpected runtime OpenSSL ${runtime_openssl}, expected ${openssl_version}"
  fi
  corepack="$("${node_bin}" -p 'process.config.variables.node_install_corepack')"
  if [[ "${corepack}" == true && ! -x "${staging}/bin/corepack" ]]; then
    die "configured to install Corepack but bin/corepack is missing"
  fi
  if [[ "${WITHOUT_NPM}" == "0" ]]; then
    expected_npm="$(jq -er .version "${source_dir}/deps/npm/package.json")"
    # npm and npx start with #!/usr/bin/env node. This PATH puts the packaged
    # node first, ahead of any node installed on the host.
    for cli in npm npx; do
      actual="$(PATH="${staging}/bin:/usr/bin:/bin" "${staging}/bin/${cli}" --version)" ||
        die "${cli} --version failed"
      [[ "${actual}" == "${expected_npm}" ]] ||
        die "unexpected ${cli} version: ${actual}, expected ${expected_npm}"
    done
    npm_version="${expected_npm}"
  fi
  local program_headers dynamic_section
  program_headers="$(readelf -lW "${node_bin}")"
  dynamic_section="$(readelf -dW "${node_bin}")"
  if grep -qw INTERP <<< "${program_headers}"; then
    die "binary contains a dynamic program interpreter"
  fi
  if grep -q '(NEEDED)' <<< "${dynamic_section}"; then
    die "binary contains a dynamic library dependency"
  fi
  file "${node_bin}"
}

# Corepack is installed under lib/ independently of npm on Node 22 and 24.
prune_output() {
  local entry base
  for entry in "${staging}"/*; do
    [[ -e "${entry}" || -L "${entry}" ]] || continue
    base="$(basename "${entry}")"
    [[ "${base}" == bin ]] && continue
    [[ "${base}" == lib && ( "${WITHOUT_NPM}" == "0" || -d "${entry}/node_modules/corepack" ) ]] && continue
    rm -rf "${entry}"
  done
}

# Use the verified Node source tree, including for local builds without npm.
add_distribution_files() {
  local dest="$1"
  cp "${source_dir}/LICENSE" "${source_dir}/README.md" "${dest}/"
  cp "${node_changelog}" "${dest}/CHANGELOG.md"
  if [[ "${WITHOUT_NPM}" == "0" ]]; then
    cp "${dest}/lib/node_modules/npm/LICENSE" "${dest}/LICENSE.npm"
  fi

  cat > "${dest}/NOTICE" <<'NOTICE'
This archive is an unofficial community build of the Node.js® runtime, produced by
node-static-build-service:

  https://github.com/zackzergzeng/node-static-build-service

It is not affiliated with, endorsed by, or sponsored by the OpenJS
Foundation or the Node.js project.

This node binary is fully statically linked (--fully-static). It cannot load native addons.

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

See platform.json for the build image and APK revisions. The licenses/
directory includes the musl copyright notice and the GCC runtime library
license and exception. Keep these notices when redistributing bin/node.
The npm-*.txt files in that directory supplement selected dependencies
of the bundled npm CLI. Retain the licenses in the package tree as well.
Node.js® is a registered trademark of the OpenJS Foundation.
npm is a registered trademark of npm, Inc.
NOTICE
}
