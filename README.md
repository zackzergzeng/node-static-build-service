# node-static-build-service

[简体中文](README.zh-CN.md) · [Verify a download](#verifying-a-download) · [Build your own](#quick-start) · [Security](SECURITY.md)

Unofficial builds of the Node.js® runtime for **Linux x64 and ARM64**.
The fully static `bin/node` runs pure JavaScript without a system dynamic loader.
**Native `.node` addons cannot load.** Check your application's dependencies,
CPU and kernel before deployment. The bundled npm and npx are scripts requiring
`/usr/bin/env` and a suitable `PATH`. This build omits the TC39 Temporal API.

| Download a runtime | Architecture | Before extracting |
| --- | --- | --- |
| [v24.24.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v24.24.0) · [v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1) · [v22.24.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v22.24.0) | `x86_64` → `linux-x64`, `aarch64` → `linux-arm64` | Get all six files for **one** target. Run [`verify-all`](#verifying-a-download) from trusted build service source. Stop if any file or proof is missing or verification fails. |

> [!IMPORTANT]
> Platform maintenance has ended for this project's `v26.15.0` builds on both architectures.
> [Verify](#verifying-a-download) and deploy [v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1).
> Integrity checks continue for the original files.

> [!WARNING]
> The original x64 and ARM64 archives of `v22.24.0`, `v24.24.0` and `v26.15.1`
> predate the musl fix for [OVE-20261229-0001](https://www.openwall.com/lists/musl/2026/12/30/1).
> Updating the host or builder leaves the statically linked code unchanged.
> [Track replacement packages](https://github.com/zackzergzeng/node-static-build-service/issues/42)
> or [build from source](#alpine-and-musl-security-updates) with a patched musl.

These are example tags. Check [all releases](https://github.com/zackzergzeng/node-static-build-service/releases)
for newer builds and security updates. GitHub's [Latest](https://github.com/zackzergzeng/node-static-build-service/releases/latest) identifies the build service.
For `-rN` packages, use the [download verifier](#verifying-a-download)
included in [build service 0.3.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/0.3.0) or later.
Both v26.15.1 architectures have GitHub attestations for the archive
and its OpenPGP signature. The
[three original x64 archives](#verifying-a-download) use pinned archive digests
and still require authenticated signatures.

For a self-hosted build, one Alpine container checks [nodejs.org](https://nodejs.org/)
on a schedule and compiles the selected version for its native architecture.
No Docker socket or Docker-in-Docker is required.

## How it works

1. Read `https://nodejs.org/dist/index.json` and pick the newest stable
   release of `NODE_MAJOR` (default `24`).
2. Check a matching installation and verify the archive against every
   available sidecar. Recover missing metadata when possible. Stop on
   conflicts and keep the files for inspection.
3. Otherwise download `SHASUMS256.txt.asc`, GPG-verify it with the official
   Node.js release keyring ([nodejs/release-keys](https://github.com/nodejs/release-keys)
   `pubring.kbx`, cached under `/data/work/keyring/` for 7 days), then download
   the source tarball and check its SHA256.
4. Extract a fresh source tree, apply any [dependency pins](#custom-dependency-versions),
   then run `./configure --fully-static`. Also pass `--enable-static` when
   upstream advertises it (Node 22). Corepack is left at
   that Node.js version's own default unless `WITHOUT_COREPACK=1`.
   On older releases the builder sorts generated ICU object lists to match
   [Node.js #67206](https://github.com/nodejs/node/pull/67206). This step
   leaves the source files untouched and removes one cause of different
   binary hashes. Other inputs can still vary between builds.
   `make install` goes into a staging directory. The script checks the version and confirms with `readelf` that
   `bin/node` has no dynamic interpreter and no `NEEDED` entries. The default
   package keeps `bin/` and `lib/` for the bundled package managers, plus
   upstream documentation, licenses and the community build notice.
5. Move the verified tree into place and pack a `.tar.xz` with a checksum
   and, for canonical builds, a manifest. Remove the extracted sources and
   drop downloaded archives unless `KEEP_SOURCE=1`.
6. For self-hosted distribution, run [release.sh](release.sh) on the host.
   It verifies a private copy of the archive and can sign and publish it.
   The scheduled build container receives no release credentials.

Architecture follows the machine the container runs on: an x86_64 host
produces `linux-x64`, an aarch64 host produces `linux-arm64`. Compilation
happens on musl; the result is fully static, so it can run on a glibc host.

`--fully-static` disables `dlopen`. The resulting `node` **cannot load native
addons**.

## Quick start

Use a supported Linux Docker Engine with BuildKit and the Buildx plugin.
See [Docker requirements](#docker-requirements) before using an older host.

```sh
docker build -t node-static-build-service .
mkdir -p data
docker run -d --name node-static-build --restart=always \
  -e NODE_MAJOR=24 -e TZ=UTC \
  -v "$PWD/data:/data" \
  node-static-build-service
```

With the Docker Compose plugin, run `docker compose up -d --build`.

The default schedule is `15 4 * * *` in the container time zone (`TZ`,
default `UTC`). Common environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `NODE_MAJOR` | `24` | Major line to follow |
| `NODE_VERSION` | empty | Pin an exact version such as `v24.22.3` instead of following the latest |
| `NODE_DEPS_FILE` | empty | JSON file inside the container for [custom dependency versions](#custom-dependency-versions). Custom packages stay local |
| `CRON_SCHEDULE` | `15 4 * * *` | crontab expression |
| `RUN_ON_START` | `0` | Set to `1` to run one job as soon as the container starts |
| `TZ` | `UTC` | Time zone for the schedule and log timestamps |
| `JOBS` | CPU count, capped at one job per 2 GiB of RAM | `make -j` parallelism |
| `WITHOUT_NPM` | `0` | `1` passes `--without-npm` and writes a local `...-local` tree, which is not published. npm and npx are JavaScript scripts, not static executables |
| `WITHOUT_COREPACK` | `0` | `1` passes `--without-corepack` only when this Node version still has that option. The result is also a `-local` archive and is not published. Node.js 26 rejects this setting |
| `SKIP_GPG_VERIFY` | `0` | Set to `1` to skip signature checks (prints a warning; not recommended) |
| `NODE_KEYRING` | empty | Local keyring for offline or air-gapped use, e.g. mounted at `/data/pubring.kbx` |
| `KEYRING_MAX_AGE_DAYS` | `7` | Refresh the cached keyring after this many days; keep the cache if a refresh fails |
| `KEEP_SOURCE` | `0` | Set to `1` to keep the source tarball after a successful build |
| `OUTPUT_UID` / `OUTPUT_GID` | empty | `chown` finished artifacts to this owner |

### Alpine and musl security updates

Image-build arguments

| Argument | Default | Meaning |
| --- | --- | --- |
| `ALPINE_VERSION` | See [Dockerfile](Dockerfile) | Alpine branch and multi-architecture index digest |
| `MUSL_VERSION` | See [Dockerfile](Dockerfile) | Exact Alpine package version for both `musl` and `musl-dev`, including `-rN` |
| `APK_MIRROR` | `dl-cdn.alpinelinux.org` | apk mirror used **only** during `docker build`. Example for mainland China: `--build-arg APK_MIRROR=mirrors.tuna.tsinghua.edu.cn` |

Image builds refresh the inherited `busybox`, `busybox-binsh` and `ssl_client`.
On Alpine 3.25 all three must have the same version, at least `1.38.0-r13`.
Check SecDB and both architecture indexes before raising this minimum. Rebuild
without cache and replace self-hosted containers to pick up the update. This
check only applies to fresh builders. Existing Node archives and their recorded
build environments stay unchanged.

Review a candidate without changing the build. These commands require Python 3
and Docker Buildx. Review the pinned branch, the current stable branch,
or a specific branch.

```sh
python3 -B .github/scripts/check-platform-updates.py --check
python3 -B .github/scripts/check-platform-updates.py --latest
python3 -B .github/scripts/check-platform-updates.py --alpine 3.25
```

The report checks the multi-architecture image index, both APK indexes and
the branch's musl fixes in [Alpine SecDB](https://secdb.alpinelinux.org/).
It also checks the [support dates](https://alpinelinux.org/releases/) of
both `main` and `community`. Builder tools such as `tini` and `github-cli`
come from `community`, which can reach end of support earlier. With `--check`,
exit code 1 means an incomplete check, 2 means different pins, and 3 means
support ended for at least one repository. No option automatically installs a new version.
APK signature verification still takes place in the image build. Review
other libraries separately and test the binaries before updating defaults.

**Before a hosted release**, open **Plan pinned versions** in the workflow
summary. For each Node line with a pending build, compare the last registered
release with the Dockerfile pins and candidates on the pinned Alpine branch.
The summary also shows the latest stable branch and selected tool versions
in both APK indexes. Those are candidates. The actual packages are recorded
at build time.

- Matching pins and supported repositories allow automatic builds. A pin
  difference, expired support or incomplete platform check holds new builds
  before compilation. The audit reports excluded targets as failures. Repairs
  for unrelated versions can still proceed.
- Review changes with the next upstream Node release. Test both architectures
  with an exact `node_version` and candidate overrides, then merge approved
  Dockerfile and license updates through a PR. Start a **new** run on `main`
  with `node_version` blank or wait for the daily run. A retry on an older
  commit still uses its old pins. For transient lookup failures, retry once
  the data is available.
- With no new build due, the scheduled check reports changes without
  holding repairs. PRs, non-default branches and exact-version tests stay
  build-only. `rebuild_after_review` cannot bypass the platform check.

For Compose, copy the variables you need from [`.env.example`](.env.example)
into a local `.env` file and uncomment them. Keep the two pins compatible.
The Node dependency JSON is read later, after the image has been built.

```sh
docker compose --env-file .env config
docker compose --env-file .env build --pull --no-cache
docker compose --env-file .env up -d --force-recreate
docker exec node-static-build cat /etc/node-static-platform.json
```

For plain Docker, pass both `--build-arg ALPINE_VERSION=...` and
`--build-arg MUSL_VERSION=...` to `docker build`. For hosted releases, change the
two `ARG` defaults in **Dockerfile** by PR. Get the index digest with
`docker buildx imagetools inspect alpine:3.25`. A package revision must exist
in the selected branch's main repository for **both** x86_64 and aarch64.
Alpine sometimes removes superseded revisions. A missing pin fails the build.
Add the reviewed [license text](.github/scripts/licenses) for a new upstream
musl version. Alpine backports security changes in its `-rN` package revisions.

In **Build static Node.js → Run workflow**, test a candidate with an exact
`node_version` and optional `alpine_version` and `musl_version`. Overrides only
produce test artifacts. Check the package's `platform.json` against the
[Alpine security database](https://secdb.alpinelinux.org/).
Updating a host library or rebuilding the image alone cannot patch a static
executable. Recompile Node and redeploy it. For the same Node version, choose
a fresh `BUILD_DATA_DIR` in Compose or use a new `/data` volume. A platform change
or missing record stops cache reuse and preserves signed downloads.

## Manual commands

```sh
# Check only: report the latest release and verify SHASUMS256.txt.asc, do not compile
docker exec node-static-build check-and-build.sh --check

# Check now, and compile if needed (same work as the cron job; exits if a job is already running)
docker exec node-static-build check-and-build.sh

# One-shot container, no long-running service
docker run --rm -v "$PWD/data:/data" node-static-build-service check-and-build.sh --check

# Logs
docker logs -f node-static-build
tail -F data/logs/check-and-build.log
tail -f data/logs/build-node-v24.22.3-linux-x64.log
```

## Self-hosted disk and log limits

Preview the next rotation and expiration before starting a new image with your
data. Use the same environment settings as the service.

```sh
docker run --rm --network none -v "$PWD/data:/data:ro" \
  node-static-build-service check-and-build.sh --preview-logs
```

| Variable | Default | What it controls |
| --- | ---: | --- |
| `MIN_WORK_MIB` | 5120 | Space for downloads, source extraction and compilation |
| `MIN_OUTPUT_MIB` | 512 | Space for the install tree and temporary archive |
| `CHECK_LOG_MAX_MIB` | 10 | Rotate `check-and-build.log` on the next invocation at or above this size |
| `CHECK_LOG_BACKUPS` | 5 | Number of timestamped backups kept, minimum 1 |
| `BUILD_LOG_RETENTION_DAYS` | 30 | Expire older per-build compiler logs by modification time |

The check estimates free space at startup. The builder combines both
budgets on one filesystem. Custom builds add 512 MiB for dependency staging
and 256 MiB per additional distinct Node source archive. Source-only operations
cap the base work estimate at 1536 MiB. Repacking checks only output space.
A complete cache hit and a plain `--check` skip both budgets. Set a space
limit to `0` to disable that check.

Normal checks and builds maintain only service logs, skipping locked files,
links and concurrent writers. Set `CHECK_LOG_MAX_MIB=0` to disable rotation and
backup pruning or `BUILD_LOG_RETENTION_DAYS=0` to keep compiler logs.
Maintenance leaves outputs, sources and configuration alone. Configure Docker's
own container log retention separately.

## Custom dependency versions

Build the image as above. The [example](dependencies.example.json) uses Node.js
v22.24.0 with libuv 1.52.1, Acorn 8.19.0 and npm/npx 11.21.3 from the signed
v24.24.0 sources. It pins OpenSSL to 3.5.10 and keeps other bundled dependencies.

```sh
mkdir -p data
cp dependencies.example.json data/custom.json
# Edit data/custom.json. Check sources without compiling.
docker run --rm -v "$PWD/data:/data" -e KEEP_SOURCE=1 node-static-build-service \
  check-and-build.sh --config /data/custom.json --check
# Compile and package the selected versions
docker run --rm -v "$PWD/data:/data" node-static-build-service \
  check-and-build.sh --config /data/custom.json
```

To start with every bundled version, export a config from verified Node
sources. Diagnostics go to stderr. You can pass the resulting file to `--config`.
Set `KEEP_SOURCE=1` on preflight to reuse verified Node tarballs in the next build.

```sh
docker run --rm -v "$PWD/data:/data" -e KEEP_SOURCE=1 -e NODE_VERSION=v24.24.0 \
  node-static-build-service check-and-build.sh --list-deps > data/defaults.json
```

```json
{
  "node": "v22.24.0",
  "dependencies": {
    "npm": "11.21.3",
    "uv": { "version": "1.52.1", "from_node": "v24.24.0" }
  }
}
```

- Omit `node` to use `NODE_VERSION` or follow `NODE_MAJOR`. An explicit `node`
  must agree with `NODE_VERSION` if both are set. For scheduled builds set
  `NODE_DEPS_FILE=/data/custom.json`. The command-line flag takes precedence.
- Put at least one exact version string in `dependencies`. A matching pin
  reuses the bundled source. Every exported dependency also accepts `from_node`,
  which checks the Node release signature, digest and vendored version and
  carries over Node-specific patches and generated files.
- For direct upstream downloads, `{"version":"1.52.1","sha256":"…"}` pins
  the original archive with 64 lowercase hex digits and forces a download.
  Choose either `sha256` or `from_node`. Missing checksums, version mismatches,
  duplicate entries and dependencies absent from the base release stop the build.

| Direct download verification | Dependencies |
| --- | --- |
| npm registry SHA-512 | `npm`, `corepack`, `acorn`, `acorn-walk`, `amaro`, `cjs_module_lexer`, `postject` |
| Published upstream checksum | `openssl`, `sqlite` (past SQLite versions require `sha256`) |
| GitHub release asset digest or explicit `sha256` if unavailable | `ada`, `ares`, `icu`, `libffi`, `merve`, `nghttp2`, `nghttp3`, `ngtcp2`, `perfetto`, `simdjson`, `simdutf`, `zstd` |
| Required `sha256` (the error includes the archive URL) | `uv`, `brotli`, `histogram`, `lief` (use `from_node` for LIEF 1 on Node 24), `llhttp`, `nbytes`, `uvwasi` |
| Use `from_node` for changes | `v8`, `undici`, `zlib`, `ncrypto`, `minimatch`, `inspector_protocol`, `crates`, `googletest` |

Availability depends on the selected source release. `uv` is libuv and `ares`
is c-ares. npm controls npx. ICU supplies `tz`, `cldr` and `unicode`. `crates`
selects the Rust bundle. `inspector_protocol` uses a commit and `googletest`
uses the exported source tree hash. Set `dependencies.openssl` in the JSON
file for custom OpenSSL builds. The standalone `OPENSSL_VERSION` setting
has been removed. A nonempty value stops the build. Omit tools disabled with
`WITHOUT_NPM` or `WITHOUT_COREPACK`.

Custom builds write `data/output/node-vX.Y.Z-linux-<arch>-custom-<config hash>.tar.xz`
and a `.sha256`. They are local only. The bundled
`DEPENDENCIES.json` records the configuration, source versions, replacement
origins, hashes and runtime versions. Run
`jq '{node, dependencies: .configuration.dependencies}' DEPENDENCIES.json > rebuild.json`
in the extracted directory to recover the dependency selection. Reapply any
package exclusions through the environment. `source_only` identifies inputs checked
only in the source tree. Pins leave disabled features disabled. Review the
licenses of changed components before redistribution, including any collected
in `LICENSE.dependencies`. Preflight checks sources only. Changes across Node
versions, especially V8, can still fail compilation or runtime checks.

## Artifacts

Under the host directory mounted at `/data` (for example `./data` or
`/opt/node-static-build`):

```
output/node-v24.22.3-linux-x64/bin/node
output/node-v24.22.3-linux-x64/bin/npm      # symlink into the bundled npm
output/node-v24.22.3-linux-x64/bin/npx
output/node-v24.22.3-linux-x64/bin/corepack  # when installed by Node.js
output/node-v24.22.3-linux-x64/lib/node_modules/npm/
output/node-v24.22.3-linux-x64/lib/node_modules/corepack/
output/node-v24.22.3-linux-x64/README.md
output/node-v24.22.3-linux-x64/CHANGELOG.md
output/node-v24.22.3-linux-x64/LICENSE
output/node-v24.22.3-linux-x64/LICENSE.npm
output/node-v24.22.3-linux-x64/NOTICE
output/node-v24.22.3-linux-x64/dependencies.json
output/node-v24.22.3-linux-x64/build-info.json
output/node-v24.22.3-linux-x64/sbom.spdx.json
output/node-v24.22.3-linux-x64.tar.xz
output/node-v24.22.3-linux-x64.tar.xz.sha256
output/node-v24.22.3-linux-x64.tar.xz.manifest.json
output/node-v24.22.3-linux-x64.tar.xz.asc   # only when SIGN_KEY_ID is set
logs/check-and-build.log
logs/build-node-v24.22.3-linux-x64.log
work/                                 # keyring cache and in-flight downloads
```

The canonical name is `node-vX.Y.Z-linux-x64.tar.xz` (or `linux-arm64`).
The manifest's `distribution=full` describes the static runtime with npm
and npx. The package omits development headers (`include/`), debugger helpers
and manual pages (`share/`).

New builds include Node.js's `README.md` and `CHANGELOG.md` from the verified
source archive. As in Node.js's binary releases, the changelog comes from
`doc/changelogs/CHANGELOG_V<major>.md` for the selected version, falling back
to the source root's `CHANGELOG.md` only when the major's file is absent.
Existing releases and caches without these two documents remain valid.

Without a JSON config, `WITHOUT_NPM=1` or `WITHOUT_COREPACK=1` adds a `-local` suffix to the
directory and archive names and keeps the artifacts on the build host.
If an older cache uses the canonical name but lacks npm, npx or a required
license, remove that directory and rebuild.

`bin/npm` and `bin/npx` are symlinks to JavaScript scripts whose shebang is
`#!/usr/bin/env node`. They are not statically linked ELF programs. Put this
`bin` directory first on `PATH`, before any other Node.js installation, or
`npm` will run whatever `node` `env` finds first:

```sh
export PATH="/opt/node-v24.22.3-linux-x64/bin:$PATH"
```

By default the script does not pass `--without-corepack` or `--with-corepack`.
Node.js 22 and 24 therefore keep Corepack if upstream still installs it.
Node.js 26 leaves Corepack off unless `--with-corepack` is passed, and this
build never passes that flag, so it does not download yarn or pnpm.
`WITHOUT_COREPACK=1` is accepted only when `--without-corepack` exists.

This image does not install Rust. Upstream Node.js 26 disables the TC39
Temporal JavaScript API when `cargo` or `rustc` is missing. That API is not
part of these archives. It is unrelated to a Temporal service.

Verify and unpack a package:

```sh
sha256sum -c node-v24.22.3-linux-x64.tar.xz.sha256   # macOS: shasum -a 256 -c
tar -xJf node-v24.22.3-linux-x64.tar.xz
file node-v24.22.3-linux-x64/bin/node   # should report statically linked
ls node-v24.22.3-linux-x64/bin/npm node-v24.22.3-linux-x64/LICENSE node-v24.22.3-linux-x64/NOTICE
```

### Standard package records

New standard builds include the following JSON files inside the archive, covered
by its checksum and signature. Existing downloads are unchanged.

- `platform.json` records the Alpine image and actual musl, development and
  GCC package revisions. Local and custom builds include it too, alongside
  the selected musl and GCC notices in `licenses/`.
- `dependencies.json` lists bundled versions, runtime values, and installed
  npm and Corepack packages. `source_only` identifies components seen only
  in the sources.
- `build-info.json` records the source and binary hashes, source signature
  check, target, base image, installed Alpine packages, toolchain, configure
  flags and builder commit when supplied by Actions.
- `sbom.spdx.json` is a package-level SPDX 2.3 inventory. It distinguishes
  runtime dependencies from source inputs. License fields marked
  `NOASSERTION` require independent review.

### Cache and retries

`--check` and normal builds reject conflicting metadata. One valid sidecar
allows recovery of the other after checking the full archive layout.
With no sidecars, the builder repacks an unsigned installation. For a signed
archive, use `release.sh --existing` with the original key to recover both
sidecars without repacking. For a clean rebuild, use a fresh `DATA_DIR`.
This is required when migrating an old cache that lacks the new records.
Keep older OpenSSL builds separate. Published files are never replaced.

## Distributing builds

Run the wrapper on a Linux Docker host after building the image. Use a
dedicated directory writable by your host account. The default command
builds and verifies locally. Set release options in the host environment
only. The build service rejects signing, publishing and webhook credentials.

```sh
export DATA_DIR="$PWD/release-data"
NODE_MAJOR=24 bash release.sh

# Retry verification of an exact version already present in DATA_DIR.
NODE_VERSION=v24.24.0 bash release.sh --existing
```

| Host variable | Use |
| --- | --- |
| `BUILDER_IMAGE` | Local image tag, default `node-static-build-service`. Each run pins its image ID. |
| `GNUPGHOME` / `SIGN_KEY_ID` | Dedicated keyring outside `DATA_DIR` and the signing key fingerprint. See [self-hosted signing](#optional-signing-on-a-self-hosted-builder). |
| `PUBLISH_GITHUB_REPO` | Set to your own `owner/repo` to enable publication. |
| `PUBLISH_ARCHES` | `current` (default) publishes the host architecture. Set `all` on both hosts for one x64 + arm64 release. |
| `GH_TOKEN` | Fine-grained token with **Contents: Read and write** on that repository. `GITHUB_TOKEN` is also accepted. |
| `NOTIFY_WEBHOOK` | Optional secret URL for start, completion and failure messages. |
| `NOTIFY_FORMAT` / `NOTIFY_HOST` | `plain` (default), `wecom`, `dingtalk` or `feishu` and a display name (default host name). |

For scheduled publication, call `bash release.sh` from the host scheduler.
Never mount the Docker socket, keyring or a file with secrets into the build
container. The wrapper verifies the snapshot offline. Only the offline
signer mounts the keyring. Only the uploader receives the token and, when
signing is enabled, the public key. A separate container sends notifications.
Custom packages and unverified sources are ineligible.

For a new `node-v<version>` the uploader pins the target repository's default
branch commit and stages a draft. It verifies the archive, SHA-256 file,
full-distribution manifest and optional detached signature against GitHub's
asset digests before publishing. This also works with immutable releases.

For **both architectures**, set the same repository, Node version, image
configuration and signing mode on both hosts. Run this first on one host
and then on the other, in either order, with credentials set as above.

```sh
NODE_VERSION=v24.24.0 PUBLISH_ARCHES=all bash release.sh
# Retry on the interrupted host using its original files.
NODE_VERSION=v24.24.0 PUBLISH_ARCHES=all bash release.sh --existing
```

The first host leaves a draft with its verified file digests in a hidden
comment. Keep the draft intact. The second checks those files and its own
before publishing. Each host verifies its own signature locally. The hosts
do not need to share a private key. Use only trusted writers for the target
repository. Run the two uploads in sequence to avoid competing draft creation.
Retries skip matching files. Conflicting files, unrelated drafts, occupied
tags or unexpected assets stop publication for inspection. A locked release
cannot receive another architecture later. Older mutable releases retain
their existing metadata repair path.

These tags are deliberately separate from the project's own semver tags such
as `0.5.0`. Node builds preserve the repository's "Latest" release.

Without `PUBLISH_GITHUB_REPO`, artifacts stay under `$DATA_DIR/output`. A failed publish sends a webhook notification when
`NOTIFY_WEBHOOK` is set and leaves local artifacts in place.

Each file on a GitHub Release must be under 2 GiB, and a single release may
have up to 1000 assets. There is no documented cap on total release size or
download bandwidth. A typical static `node` archive is well under those
limits.

### Unofficial-build labeling

These are unofficial community builds. They are not affiliated with, endorsed
by, or sponsored by the OpenJS Foundation or the Node.js project. Each
archive contains a `NOTICE` that says so, plus the Node.js `LICENSE` (and
`LICENSE.npm` when npm is included). The GitHub Release body repeats this
labeling, notes that a fully static `node` **cannot load native addons**,
and links to the official Node.js release notes. Self-hosted release notes
also record the Alpine and OpenSSL versions.

### Verifying a download

Choose `arm64` for Linux AArch64 or `x64` for Linux x86-64. Download **all six
files** for the same version and architecture. Extract the full source archive
from a trusted release such as [build service 0.5.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/0.5.0),
including the hidden `.github` directory. The
verifier uses the retirement records in that copy. For the latest migration
advice, use a reviewed checkout of `main`.
Run the following from the repository root with Python 3.11+,
GnuPG 2.4 and a current GitHub CLI with `gh attestation verify`.

```sh
version=v26.15.1
arch=arm64
archive="node-${version}-linux-${arch}.tar.xz"
gh release download "node-${version}" --repo zackzergzeng/node-static-build-service \
  --pattern "$archive*" --dir downloads
python3 .github/scripts/sign-node.py verify-all "downloads/$archive"
```

Wait for a successful exit before extracting or running the archive. Each
new signature uses a fresh Ed25519 key. The verifier first authenticates
the detached signature (`.asc`) against its GitHub attestation
(`.asc.sigstore.json`). It checks the repository, signing workflow on
`main`, GitHub-hosted runner and exact filename. GnuPG then checks the
archive against the embedded public key in an isolated keyring. The verifier
compares that key with `.pub.asc` and checks `.sha256` and `.manifest.json`.
It does not change your personal keyring.

GnuPG can report unknown owner trust for a new key. An attacker could
replace a package, key and signature together, so a GPG check alone cannot
authenticate the publisher. The [signing workflow](.github/workflows/sign-node.yml)
is the trust anchor. The attestation covers the signature produced by that
workflow. Node.js upstream authenticates its own source releases separately.
See the [first release fingerprints](SECURITY.md#first-release-fingerprints)
for the original three Linux x64 packages.

`verify-all` also authenticates the archive attestation from
[the publishing workflow](.github/workflows/publish-node.yml) on `main`.
Only the exact first x64 archives for v22.24.0, v24.24.0 and v26.15.0
predate these attestations. The verifier pins those names and SHA-256
digests and still checks their signatures and all six files.
The shorter `verify` command omits the archive attestation check.

For a revision such as `v24.24.0-r2`, keep the suffix in `version` and in all
six filenames. When a revision exceeds the local policy, both commands use
read-only GitHub API calls to check the locked public release and its tag.
The verifier reads only `release-policy.json` from the exact release commit
and requires that revision to be the approved target there. The signature
proof and, for `verify-all`, the archive proof must identify that same commit.
If GitHub is unavailable or any check fails, stop. The lookup cannot add a
major, authorize signing or change files in your checkout.

The `0.2.0` verifier can check the unsuffixed example above but cannot do
this lookup. Upgrade the full source tree to `0.3.0` or later. If you must
keep the old verifier, use a disposable copy of `0.2.0` and replace only
`.github/scripts/release-policy.json`
with the file from the independently reviewed release commit. Run `verify-all`
there. That older tool cannot check the proofs against a specific commit
or warn about retirements. Never use policy files supplied with a download.

## GitHub-hosted builds

Once this workflow is on the default branch of a public repository, GitHub
Actions checks Node.js 22, 24, and 26 every day at 04:15 UTC. For each major,
it selects the newest stable source release in the Node.js distribution
index. A push to `main` that changes `.github/workflows/build-node.yml`
also starts this check, including the merge that introduces the workflow.
Linux x64 and ARM64 are checked separately. Missing packages are published
under the same `node-vX.Y.Z` tag. The daily check follows the
latest version of each major and does not backfill every historical patch.

Edit [release-policy.json](.github/scripts/release-policy.json) to change
hosted versions. Only `tracked_majors` can be built, published or signed
by the hosted workflow. To retire a line, move it to `verify_only_majors`
so release audits and both download verification commands keep working.
Set `regression_version` to an exact stable release in a tracked line.
Keep the static `major` dropdown in [build-node.yml](.github/workflows/build-node.yml)
in the same order as `tracked_majors`. CI checks this list and rejects invalid
policies. Self-hosted `NODE_MAJOR` and custom dependency files remain independent.

[Release health](#release-health-alerts) checks the [Node.js support schedule](https://github.com/nodejs/Release/blob/main/schedule.json)
for each tracked major. Starting 30 UTC calendar days before the end date,
Actions warns on each check until a maintainer updates the policy by PR.
The date alone leaves builds, tracking and incident status unchanged.
An unavailable or invalid schedule leaves recovery unconfirmed.

To replace a statically linked library in an already published build, review
the new image and library pins first. For a source version still at the head
of its tracked line, change `"rebuilds": {}` to e.g. `"rebuilds": {"v24.24.0": 2}`
in the policy. Keep all previous entries. Increment a revision by one per PR.
Test the exact upstream version as an artifact, then run the default branch
with that major and an empty `node_version`, or wait for the daily run.
The release tag becomes `node-v24.24.0-r2`. Use `v24.24.0-r2` in download paths,
file names and signing recovery. The upstream source, `node --version` and
Node.js release notes still refer to `v24.24.0`. Verify both architectures and
redeploy the new binaries. Older revisions remain verifiable and cannot be
signed again. Once a new revision is registered, the updated verifier points
users of earlier revisions to it. A new upstream patch starts at its ordinary
unsuffixed tag.

**Retiring an older patch.** Users of `v26.15.0` should verify and deploy
[v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1).
Verification of a retired package still checks the original files and prints
the migration target on success. Authentic packages can still contain
outdated static libraries.

After registering and verifying both architectures of a replacement, submit
a separate PR adding the two source versions to
[release-retirements.json](.github/scripts/release-retirements.json).
For example, `"v26.15.0": "v26.15.1"` retires all revisions of `v26.15.0`.
CI requires both sources in the base inventory and a newer target in the
same major. Leave out revision suffixes. The migration target follows later
retirements and the highest **recorded** revision. Hosted builds and signing
reject retired sources. A newer patch alone never retires another version.

Pull requests from a branch of the same public repository compile
`v26.13.1` for both architectures when the PR changes the image, build scripts, or
hosted build workflow. This run uploads each tested package as an artifact.
The compile job has read-only repository access and the release job is skipped.

The stable `Native build verification` status checks that both architectures
completed successfully for the same version on a same-repository PR. A
documentation-only change skips compilation and reports success. Forks skip
the native workflow. Review external changes on a trusted branch for a native
run. The [main branch policy](SECURITY.md#main-branch-policy) lists this
status alongside the two CI checks. Existing rulesets need a manual update.

From **Actions → Build static Node.js → Run workflow**, choose a branch and
a `major` (one of `22`, `24`, `26`, or `all`).

| Run | Result |
| --- | --- |
| Default branch, empty `node_version` | Check for missing releases and publish completed packages. |
| Other branch or tag | Build for verification and upload an Actions artifact. |
| Any branch, exact `node_version` such as `v26.13.1` | Build that exact version, even if it was already published. Only an Actions artifact is produced. |

To repeat the Node 26 regression manually from a checked-out PR branch:

```sh
gh workflow run build-node.yml --ref "$(git branch --show-current)" \
  -f major=26 -f node_version=v26.13.1
```

The archive contains the static `node`, bundled npm and npx, and licensing
files. Each package compiles in Alpine on a native GitHub runner
(`ubuntu-24.04` for x64, `ubuntu-24.04-arm` for ARM64). The runner verifies the archive
checksum, extracts the package, checks `process.arch`, runs `node`, `npm` and `npx`, and checks
the ELF binary for a dynamic interpreter and shared libraries. The Actions
artifact contains the archive, its checksum and manifest, and is retained
for seven days. Failure logs use the same retention period.
Published files remain available under the versioned Release.

An exact-version verification on `main` can run alongside the scheduled
release check when runners are available. The Actions summary separates
initial queue time, runner wait, build, smoke test, artifact upload and
publication. The compile summary breaks down source preparation, compilation
and packaging. Retries omit the initial wait because GitHub keeps the
original run creation time. Timing data is optional.

Each version and architecture compiles in a separate read-only job with a
300-minute timeout. The [publication workflow](.github/workflows/publish-node.yml)
serializes uploads to the same tag. Each tested package has independent
signing and provenance jobs. Private repositories skip lookup, compilation
and publishing.

### Dependency review

Open **Actions → Build static Node.js** and choose a completed daily run
on `main`. Read **Review public dependency advisories** in the summary.
Download `dependency-review-<attempt>` within seven days. Use the latest
successful audit and refresh the data after `valid_until` (36 hours).
The report uses only public sources. Signing and publication do not depend
on it. [Release health](#release-health-alerts) reads the results separately.

- `components.json` identifies each verified package by release ID, tag,
  revision, architecture and SHA-256. Retired versions keep their migration
  target. Legacy packages can lack runtime versions or a full build inventory.
- `dependency-review.json` records the component file digest, per-source
  errors and suggested actions. Join results by tag and architecture.
  `review` means a match needs investigation. `unknown` includes incomplete
  evidence and missing ranges. A timeout, rate limit or missing report
  leaves the review open. A negative lookup covers only the available data.

| What to inspect | How to decide |
| --- | --- |
| Alpine | Compare the recorded APK revision, source package and repository with [SecDB](https://secdb.alpinelinux.org/) and each architecture's index. A `current-index` origin is inferred. Check subpackage scope, unversioned entries and whether the fix is available on both mirrors. |
| Build tools and static libraries | `builder` describes a fresh native image. `build-tool` describes a historical build. Refresh tools and assess the build process. For affected static libraries, review a package revision for an eligible source and redeploy the verified replacement. |
| Node and embedded dependencies | Compare the [security notices](https://nodejs.org/en/blog/vulnerability) with the [structured ranges](https://github.com/nodejs/security-wg/blob/main/vuln/core/index.json) and same-major security releases. Check OpenSSL, SQLite, libuv and V8 against runtime evidence. Host updates cannot replace embedded code. |
| Installed npm tree | Check the paths in `locations` for npm (including npx), Corepack and nested dependencies. The [GitHub Advisory Database](https://github.com/advisories) receives batches of package names. The runner uses its own npm semver library to check versions locally. Verify affected usage and prefer an upstream Node fix. |

#### Reading the maintenance categories

The summary assigns each finding to one category after checking its evidence
and expiry. The same advisory can match several APKs or installed versions.
The **Distinct IDs** column counts each ID once per category.

| Category | How to use it |
| --- | --- |
| `confirmed` | Address a confirmed Linux impact first, regardless of scope. Release health still uses the reviewed decision. |
| `upstream` | Follow official Node releases for Node and the installed npm tree. Verify the actual bundled versions before recording a fix. |
| `platform` | Review fresh builder and static library matches with the next Node release. |
| `historical` | Inspect tools from the original build. A different version in today's builder does not change that record. |
| `not-applicable` | Retain reviewed exclusions until evidence changes or the decision expires. |

In `dependency-review.json`, filter `triage.findings` by `category`.
`triage.categories` gives the total, decision counts and distinct IDs per
category when assessment succeeds. Expand the raw source details for package
versions and a per-architecture comparison of historical and current tools.
Incomplete sources and missing ranges remain visible above the details.
Categories never approve or dismiss findings.

When Node ships an update, use **Bundled npm tree** to compare the installed
`npm`, `tar` and `pacote` versions, including nested copies. Architectures
share a row only if these versions and their paths match. Check each advisory
against the new `locations`. Missing data cannot establish a fix.

While waiting for upstream fixes, run installs in isolated, low-privilege
jobs without publishing credentials. Runtime-only deployments can omit npm
and npx after verifying the full download. Keep the applicable license files.

#### Record a Linux assessment

`triage.findings` groups each advisory by scope, package and exact version.
Look at the targets and the original `sources` rows before recording a
decision. For example, check the `tar` that ships inside npm across all
maintained lines. Check each advisory's own fixed version. Keep the standard
build on upstream Node dependencies. A Windows-only advisory for one package
does not exempt its other advisories.

In a PR against [dependency-reviews.json](.github/scripts/dependency-reviews.json),
copy the exact `scope`, `package`, `version`, `advisory` and `evidence_sha256`
from the finding. Include a public `reason`, UTC `reviewed` and `expires`
dates (YYYY-MM-DD, at most 90 days apart) and one `decision`.

| Decision | Use |
| --- | --- |
| `tracking` | Check Linux usage or wait for a fixed upstream bundle. Keep the lead visible. |
| `not-applicable` | Explain the missing condition for these exact Linux targets. |
| `confirmed` | Record a verified impact that requires action. Use private reporting for undisclosed details. |

Decisions expire at the start of the expiry date in UTC. A changed advisory,
installed path, target set or archive digest returns the finding to `review`.
The original version match remains visible. Look at `triage.unmatched` before
removing obsolete records. Missing data cannot establish a fix.

The daily **Review deadlines** table and a single Actions warning flag
matched decisions starting seven UTC calendar days before expiry. This
includes exclusions. In `triage.findings`, `review_days_left` counts from
the report date. Zero means the decision expired today and negative values
count days overdue. Recheck the evidence before updating a decision by PR.
Changed or future decisions already require review. A deadline alone neither
opens a public issue nor blocks publication.

To repeat the review from a trusted checkout on Linux, use a current
authenticated GitHub CLI, Python 3.11+, GnuPG, Docker, Node.js and npm.
Place current `x64.json` and `arm64.json` from the same run's
`current-builder-<attempt>-<arch>` artifacts in `builders/`. Omitting either
file marks that builder unavailable. Run in a fresh directory for each
report and keep the original evidence.

```sh
export GITHUB_REPOSITORY=zackzergzeng/node-static-build-service
out="$(mktemp -d)"
python3 -B .github/scripts/sign-node.py audit --components "$out/components.json" &&
  python3 -B .github/scripts/dependency_review.py "$out/components.json" builders
```

### Release health alerts

[Release health](.github/workflows/release-health.yml) checks the public
repository after a build on `main` and independently at 02:37, 08:37, 14:37
and 20:37 UTC. To check now, choose **Actions → Release health → Run
workflow** on `main`. The run summary links to the relevant build and releases.

- A failed or cancelled release build raises an alert. PR builds and
  exact-version artifact tests do not count. A manual build cannot clear
  a failed daily check.
- A matching, unexpired `confirmed` [Linux assessment](#record-a-linux-assessment)
  raises a dependency alert through the same optional issue. Range matches,
  tracking entries and missing structured Node ranges stay in the report.
  Inspect **Review public dependency advisories** in the linked run.
- Missing sources, a failed report upload and stale evidence are reported
  separately as unknown. They fail the health check and prevent automatic
  closure without opening a public issue on that evidence alone. A confirmed
  match still raises an alert if a different source fails. Refresh expired or
  changed confirmations before assuming recovery. If the reviewed version
  is gone, a fresh complete check can establish recovery.
- Health checks the latest completed release run on `main` and the exact
  attempt's step results and report metadata. It never downloads the report.
  The 36-hour clock starts conservatively at the start of signature verification.
  A change to the review policy leaves recovery pending until a new audit.
  Wait for the daily audit or run **Build static Node.js** on `main` with
  no exact version. That operation can publish missing releases. Running
  **Release health** alone only reads existing results.
- A disabled build workflow or no completed daily run created in the past
  36 hours raises a schedule alert. Rerunning an old job keeps its original date.
- Each tracked major needs the latest stable source release, including its
  approved `-rN` revision. Allow one full UTC day after the later of the Node
  index date and the date the last policy change reached `main`. A draft or prerelease does
  not count. A public release with missing or invalid x64 or ARM64 assets
  fails immediately. The daily audit still verifies downloads and signatures.
- This repository checks recorded release IDs, tag commits and historical
  Node assets even after a newer patch ships. A missing release or moved tag
  requires investigation. The check raises an alert if a new stable release
  is still mutable at least two minutes after publication. An unreadable
  lock state keeps any open incident active.
- A locked Node or project release awaiting registration gets a reminder
  at the first check after 24 hours and an alert at 48 hours, measured
  from publication. The reminder keeps an open incident active. An alert
  fails the check and uses the existing optional issue. The inventory job
  still prepares the verified patch. Merge it through a reviewed PR.
- An expired Alpine repository or a missing musl security fix raises an
  alert. The builder needs both `main` and `community`. For shipped static
  runtimes the check uses `main` and the musl fixes for the recorded Alpine
  branch. It checks the highest recorded revision of each maintained source.
  A newer patch alone does not retire the previous source.
  Routine changes appear in the daily summary. A pending build held for
  [platform review](#alpine-and-musl-security-updates) also raises a build
  failure. An unavailable vendor feed leaves recovery unconfirmed.
- **Historical platforms** lists retired sources and verify-only majors
  separately. It reuses musl data only when the builder or a maintained
  package still uses that Alpine branch. An absent comparison gives no
  assurance of safety. Shared branches still alert for active targets.
  Historical releases keep their ID, tag, asset, signature and provenance checks.

By default only the read-only check runs. In [notification settings](https://github.com/settings/notifications),
choose **System → Actions → Email** and optionally **Only notify for failed
workflows**. GitHub routes scheduled notifications to the workflow creator,
the last person to edit its cron schedule or the person who re-enabled it.
See [GitHub's routing rules](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs).

For one public issue per incident, enable Issues and set the repository variable
`RELEASE_HEALTH_ISSUES` to `true` under **Settings → Secrets and variables →
Actions → Variables**. Only the separate issue job gets Issues write access.
It leaves the original alert in place until all checks pass. Pending builds,
grace periods and unavailable data cannot close it. Delete the variable to stop
issue updates. No webhook, personal token or release permission is needed.

If all Actions schedules stop, this workflow also stops. An independent host
can run the same read-only check from a full checkout of `main` with authenticated
GitHub CLI (`gh api --slurp`) and Python 3.11 or later.

```sh
GITHUB_REPOSITORY=zackzergzeng/node-static-build-service python3 -B .github/scripts/release_health.py
```

### Registering new releases

In this repository, Release health prepares an update to the
[release inventory](.github/scripts/release-inventory.json) when it finds
new locked releases. It checks the release IDs and tag commits against
`main`. For Node packages it also verifies all twelve files and both
architectures' signature and archive attestations at that commit.

By default, download the **release-inventory** artifact from the run within
seven days. Review `inventory.patch` against the original build and apply it
with `git apply /path/to/inventory.patch` on a branch from the latest `main`.
Submit the change through a PR. CI rejects changes to existing records.

To have Actions open the PR, allow **Settings → Actions → General → Workflow
permissions → Allow GitHub Actions to create and approve pull requests**.
Under **Settings → Secrets and variables → Actions → Variables**, set
`RELEASE_INVENTORY_PRS` to `true`. Only the separate proposal job gets
contents and pull request write access. It creates one review branch and
never approves or merges the PR. Review the diff and approve the CI run
if GitHub prompts you. If PR creation fails, use the compare link in the
summary or the artifact. Delete the variable to return to artifact-only mode.

### Fetching a build

Do **not** use the repository's "Latest" release or
`/repos/{owner}/{repo}/releases/latest` for these binaries. That pointer is
kept for project releases such as `0.5.0`.

Download a known Node version:

```sh
# Browser or curl:
# https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1
# https://github.com/zackzergzeng/node-static-build-service/releases/download/node-v26.15.1/node-v26.15.1-linux-x64.tar.xz

gh release download node-v26.15.1 \
  --repo zackzergzeng/node-static-build-service \
  --pattern 'node-v26.15.1-linux-x64.tar.xz*'
```

To discover published Node builds, open the repository's Releases page, or
list tags that start with `node-v`:

```sh
gh release list --repo zackzergzeng/node-static-build-service
curl -fsSL https://api.github.com/repos/zackzergzeng/node-static-build-service/releases \
  | jq -r '.[] | select(.tag_name | startswith("node-v")) | .tag_name'
```

### Signing and recovery

New hosted releases start as drafts pinned to the workflow commit.
If GitHub confirms creation but the list omits the draft, the publisher
rechecks after 1, 2, 4, 8, 15 and 30 seconds (60 seconds of waiting in total).
It creates the draft only once. API errors, duplicate matches and unrelated
drafts stop the upload immediately.

The compile job records each tested SHA-256 in its summary. The signing job
checks the uploaded bytes against that digest, signs them and deletes its
temporary private key. It verifies the signature and attestation before
attaching the three signing files. The final job downloads all twelve assets,
verifies both OpenPGP signatures and both sets of workflow attestations
against the build commit, then publishes the draft with `--latest=false`.
In this repository the final job reads the public release by ID, allowing
up to 60 seconds of waiting for GitHub to confirm the lock. If that check
fails, inspect the public release and its settings before retrying the
check. Do not publish again.

If a step fails, rerun failed jobs in the **original run** while its artifacts
are available. A fresh build can have a different digest. A draft for a different
commit, a pre-existing tag, extra assets or a changed file stops publication.
Inspect the draft and preserve the original evidence before any manual cleanup.
With release immutability enabled, publication locks the tag and assets.
Use a reviewed package revision (e.g. `-r2`) for corrections.

**Before editing an older release**, verify the tag and all expected files.
Enabling immutability can leave older releases unlocked at first. Saving a
change to the release notes can then lock the tag and assets, as happened
when this project updated the migration notice on
[node-v26.15.0](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.0).
Check the release's `immutable` field before and after editing. If it is
`true`, you can still update the notes, but you cannot add or replace files.

Before recompiling a missing package on `main`, the planner checks recent
failed release runs of this workflow, starting eight UTC days back. It reads
job and artifact metadata only. A failed publish, signing, provenance or
finalization step with retained builds defers that version. Other versions
and metadata repairs continue. If only some artifacts remain, inspect the
original records before retrying. The run reports excluded targets as failures.

1. Open **Plan pinned versions** in the run summary. Check the linked
   original run, build commit, SHA-256 values, draft and artifact expiry.
2. If the release is already public, verify its ID, lock and audit. Otherwise,
   use **Re-run failed jobs** on the original run while its artifacts remain
   available (normally seven days). The summary includes a CLI command.
3. If Actions metadata is unavailable, retry planning. If a fresh build
   is necessary after review, use **Build static Node.js → Run workflow**
   on `main`, select the affected major, leave `node_version` empty and
   enable `rebuild_after_review`. This skips only the recovery preflight.
   All checks on draft ownership, signatures and provenance still apply.

Every daily check audits the published packages for both tracked and verify-only majors.
An independent read-only job checks GitHub digests and runs the equivalent
of `verify-all`. It never signs, repairs or executes downloads. Lookup
errors and conflicts exclude only the affected version and architecture.
Failed checks are listed in the Actions summary and fail the run.

If a mutable release lacks only the checksum or manifest, the publisher
checks the remote archive and restores missing metadata without compiling. If signing is
incomplete and the original tested artifact is unavailable, the repair
reports that manual signing is required. A different rebuild cannot authorize
a signature for the remote original.

For an eligible published build, maintainers can run **Actions → Sign static Node.js**
on `main`. Supply the exact Node version, architecture and lowercase archive SHA-256
from a previously verified build. Never approve a hash based solely on the
download being signed. A retry verifies and reuses an existing signature,
recovers missing signing files and stops on conflicts. Manual signing and
metadata repairs cannot create build provenance for an earlier archive.

### Optional signing on a self-hosted builder

Set `GNUPGHOME` to a dedicated writable directory (mode 700) outside the checkout and `DATA_DIR`.
The GPG agent needs to create sockets and lock files there. Set `SIGN_KEY_ID`
to the full fingerprint of a key that can sign non-interactively. A primary fingerprint
allows its signing subkeys. Append `!` to a subkey fingerprint to require that
exact key. Each new or cached `*.tar.xz.asc` must verify against both the
configured key and the archive. A missing key or a bad signature stops
publication. A pre-existing `.asc` also requires `SIGN_KEY_ID` for publication.

## Docker requirements

The Dockerfile uses [`COPY --chmod`](https://docs.docker.com/reference/dockerfile/#copy---chmod),
which needs Dockerfile frontend 1.2 or later. Use [BuildKit](https://docs.docker.com/build/buildkit/)
for Linux containers. Check the engine with `docker version` and the builder
with `docker buildx inspect`. Docker 1.13 on CentOS 7 is unsupported.

Keep Docker's default seccomp profile enabled. If Alpine reports
`Operation not permitted` during `make` or `[ -x ]`, an old runtime or
libseccomp may be blocking `faccessat2`. Upgrade the host OS, Docker and
libseccomp together, or move the build to a supported host of the target
architecture. Verify the archive before deployment and test it on the
target kernel. Moving an image alone leaves the host syscall policy unchanged.

On an enforcing SELinux host, use a dedicated private data directory and
the `:Z` volume suffix, for example `-v /opt/node-static-build:/data:Z`.
The image provides Python, GnuPG and Bash. The optional `release.sh`
wrapper also needs Bash and standard Linux utilities on the host.
Use native x64 and ARM64 machines for compilation where possible.

## Resource needs

- **Disk.** About 5–8 GB per compile (the ~120 MB source tarball plus a much
  larger unpacked tree; cleaned up afterwards). The image is around 350 MB.
  Each finished version is about 120 MB (directory plus archive).
- **Memory.** The automatic job count allows one job per 2 GiB, bounded by
  CPU count and the smaller of host RAM and the cgroup v1 or v2 memory limit.
  On tight hosts, use `-e JOBS=1` to override it.
- **Time.** Roughly 40–60 minutes on an 8-core machine; two hours or more on
  a smaller ARM board. That is why the default schedule is in the small hours.
- **Network.** At run time the container needs `nodejs.org` and `github.com`
  (keyring download; a failed refresh falls back to the cache; fully offline
  use is possible with `NODE_KEYRING`). Pinning a separate OpenSSL release in JSON also
  downloads OpenSSL from GitHub releases. Custom versions may need the npm
  registry, GitHub API, release assets, libuv or SQLite download sites, and
  space to unpack an additional Node source tree. Setting `PUBLISH_GITHUB_REPO` also
  needs access to `api.github.com` (and `uploads.github.com` for assets). The
  apk mirror is used only during `docker build`.

## Testing and published builds

For a given commit, check the following results:

- **CI** runs ShellCheck, Hadolint, and offline tests for build options, signing and release recovery. Its image job builds the Dockerfile and starts the container to run `--help`. [CI runs](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/ci.yml)
- **Build static Node.js** lists jobs by Node version and architecture. Open a compile job for its smoke test and Actions artifact. [Build runs](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/build-node.yml)
- **Test custom Node dependencies** compiles the [example config](dependencies.example.json) on native x64 and ARM64 runners. It checks static linkage, runtime versions, crypto, TLS, internationalization, workers, compression and a local npm install with npx. It never publishes. [Integration runs](https://github.com/zackzergzeng/node-static-build-service/actions/workflows/custom-deps.yml)
- **Releases** lists the versioned packages actually published with their checksum and manifest. [Release assets](https://github.com/zackzergzeng/node-static-build-service/releases)

## License

For the first six signed Linux packages, keep the
[supplemental third-party notices](THIRD_PARTY_NOTICES.md) with the archive.
New builds include the applicable reviewed texts under `licenses/`.

The scripts, Dockerfile, and documentation in this repository are licensed
under the MIT License. See [LICENSE](LICENSE).

Project source archives contain the build service. The separate runtime
archives include Node.js and npm with their upstream license notices. If *you* redistribute artifacts that this tool produces, you must
follow their own licenses:

- A static `node` binary is a Node.js build. Node.js itself is MIT, but the
  official [LICENSE](https://github.com/nodejs/node/blob/main/LICENSE) also
  covers bundled libraries (including ICU under Unicode License v3, OpenSSL
  3.x under Apache License 2.0, V8 under a BSD-style license, and others).
  Each archive produced by this tool includes that file and a `NOTICE`.
- Pinning `dependencies.openssl` to a 3.x release pulls
  [OpenSSL](https://www.openssl.org/source/license.html) under Apache
  License 2.0. Releases before 3.0 remain under the older OpenSSL/SSLeay
  dual license.
- The default archive also ships the [npm CLI](https://github.com/npm/cli/blob/latest/LICENSE)
  bundled with that Node.js release, which is Artistic License 2.0, plus the
  licenses of npm's own dependencies. Those archives include `LICENSE.npm`.
  `WITHOUT_NPM=1` omits npm.
- The fully static binary links musl and libstdc++. musl is MIT. libstdc++
  is covered by the GCC Runtime Library Exception, which permits static
  linking into a non-GPL program when the compilation process is eligible.
- Publishing a pre-built *service image* redistributes the Alpine packages
  installed in the Dockerfile (including GPL-licensed tools such as GCC and
  Bash). The official Alpine image documentation leaves license compliance
  for contained software with the image publisher. Shipping this source tree
  and letting users build the image themselves is the simpler path for an
  initial release.

## Trademarks

This independent project is not affiliated with or endorsed by the OpenJS Foundation
or the Node.js project. Node.js® is a registered trademark of the OpenJS Foundation.
npm is a registered trademark of npm, Inc.
