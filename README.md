# node-static-build-service

A long-running [Alpine](https://alpinelinux.org/) 3.22 container that checks
[nodejs.org](https://nodejs.org/) on a schedule and, when a new release of
`NODE_MAJOR` appears, compiles a **fully static** `node` binary for the host
architecture (x64 or arm64).

The build runs inside the service container itself. There is no
docker-in-docker and no `docker.sock`. That means an older host (for example
CentOS 7, with a new enough Docker daemon) can produce a binary that does not
depend on the host libc.

中文说明见 [README.zh-CN.md](README.zh-CN.md)。

## How it works

1. Read `https://nodejs.org/dist/index.json` and pick the newest stable
   release of `NODE_MAJOR` (default `24`).
2. If `/data/output/node-<version>-linux-<arch>/bin/node` already exists, stop.
3. Otherwise download `SHASUMS256.txt.asc`, GPG-verify it with the official
   Node.js release keyring ([nodejs/release-keys](https://github.com/nodejs/release-keys)
   `pubring.kbx`, cached under `/data/work/keyring/` for 7 days), then download
   the source tarball and check its SHA256.
4. Extract a fresh source tree, optionally replace the bundled OpenSSL,
   then `./configure --enable-static --fully-static`. Corepack is left at
   that Node.js version's own default unless `WITHOUT_COREPACK=1`. `make install` goes into a staging
   directory. The script checks the version and confirms with `readelf` that
   `bin/node` has no dynamic interpreter and no `NEEDED` entries. The default
   package keeps `bin/` and `lib/` so the bundled npm and npx are usable,
   plus the Node.js `LICENSE`, npm's `LICENSE.npm`, and a `NOTICE` file.
5. Atomically rename the staging directory into place, pack a `.tar.xz` and a
   `.sha256` sidecar. If `SIGN_KEY_ID` is set, also write a detached
   `*.tar.xz.asc`. If `PUBLISH_GITHUB_REPO` is set, create (if needed) a
   GitHub Release tagged `node-v<version>` without marking it "Latest", then
   upload the artifacts; existing assets with the same name are skipped.
   A failed build deletes the half-finished tree and keeps the log. A failed
   publish leaves local artifacts in place and sends a webhook if configured.
6. Drop the extracted source and (unless `KEEP_SOURCE=1`) the downloaded
   tarball. If `NOTIFY_WEBHOOK` is set, the job POSTs a short message at
   start, success, and failure.

Architecture follows the machine the container runs on: an x86_64 host
produces `linux-x64`, an aarch64 host produces `linux-arm64`. Compilation
happens on musl; the result is fully static, so it can run on a glibc host.

`--fully-static` disables `dlopen`. The resulting `node` **cannot load native
addons**.

## Quick start

```sh
docker build -t node-static-build-service .
mkdir -p data
docker run -d --name node-static-build --restart=always \
  -e NODE_MAJOR=24 -e TZ=UTC \
  -v "$PWD/data:/data" \
  node-static-build-service
```

Or: `docker compose up -d --build`.

The default schedule is `15 4 * * *` in the container time zone (`TZ`,
default `UTC`). Common environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `NODE_MAJOR` | `24` | Major line to follow |
| `NODE_VERSION` | empty | Pin an exact version such as `v24.22.3` instead of following the latest |
| `CRON_SCHEDULE` | `15 4 * * *` | crontab expression |
| `RUN_ON_START` | `0` | Set to `1` to run one job as soon as the container starts |
| `TZ` | `UTC` | Time zone for the schedule and log timestamps |
| `JOBS` | CPU count, capped at one job per 2 GiB of RAM | `make -j` parallelism |
| `WITH_NPM` | `1` | Install the npm bundled with that Node.js release. `0` builds a local node-only tree named `...-local`, which is not published as the canonical asset. npm and npx are JavaScript scripts, not static executables |
| `WITHOUT_COREPACK` | `0` | `1` passes `--without-corepack` only when this Node version still has that option. The result is also a `-local` archive and is not published. Node.js 26 rejects this setting |
| `OPENSSL_VERSION` | empty | Replace the OpenSSL bundled with Node.js |
| `SKIP_GPG_VERIFY` | `0` | Set to `1` to skip signature checks (prints a warning; not recommended) |
| `NODE_KEYRING` | empty | Local keyring for offline or air-gapped use, e.g. mounted at `/data/pubring.kbx` |
| `KEYRING_MAX_AGE_DAYS` | `7` | Refresh the cached keyring after this many days; keep the cache if a refresh fails |
| `KEEP_SOURCE` | `0` | Set to `1` to keep the source tarball after a successful build |
| `OUTPUT_UID` / `OUTPUT_GID` | empty | `chown` finished artifacts to this owner |
| `NOTIFY_WEBHOOK` | empty | URL that receives a POST at start, success, and failure |
| `NOTIFY_FORMAT` | `plain` | `plain` sends `{"text":...}`; `wecom` / `dingtalk` use the WeCom/DingTalk bot shape; `feishu` uses the Feishu/Lark shape |
| `NOTIFY_HOST` | container hostname | Machine name included in notifications |
| `PUBLISH_GITHUB_REPO` | empty | `owner/repo` such as `zackzergzeng/node-static-build-service`. When set, upload the package, checksum, and optional signature to a GitHub Release tagged `node-v<version>`. Leave unset to keep artifacts local only |
| `GH_TOKEN` | empty | Fine-grained personal access token with **Contents: Read and write** on that repository. The `gh` CLI also accepts `GITHUB_TOKEN`. Never commit the token; pass it from the environment or a gitignored `.env` |
| `SIGN_KEY_ID` | empty | If set and the secret key is available in `GNUPGHOME`, write a detached armored signature (`*.tar.xz.asc`) |
| `GNUPGHOME` | gpg default | Directory of the signing keyring; mount it into the container (mode 700) |

Image-build argument:

| Argument | Default | Meaning |
| --- | --- | --- |
| `APK_MIRROR` | `dl-cdn.alpinelinux.org` | apk mirror used **only** during `docker build`. Example for mainland China: `--build-arg APK_MIRROR=mirrors.tuna.tsinghua.edu.cn` |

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
tail -f data/logs/check-and-build.log
tail -f data/logs/build-node-v24.22.3-linux-x64.log
```

## Artifacts

Under the host directory mounted at `/data` (for example `./data` or
`/opt/node-static-build`):

```
output/node-v24.22.3-linux-x64/bin/node
output/node-v24.22.3-linux-x64/bin/npm      # symlink into the bundled npm
output/node-v24.22.3-linux-x64/bin/npx
output/node-v24.22.3-linux-x64/lib/node_modules/npm/
output/node-v24.22.3-linux-x64/LICENSE
output/node-v24.22.3-linux-x64/LICENSE.npm
output/node-v24.22.3-linux-x64/NOTICE
output/node-v24.22.3-linux-x64.tar.xz
output/node-v24.22.3-linux-x64.tar.xz.sha256
output/node-v24.22.3-linux-x64.tar.xz.asc   # only when SIGN_KEY_ID is set
logs/check-and-build.log
logs/build-node-v24.22.3-linux-x64.log
work/                                 # keyring cache and in-flight downloads
```

The canonical name is `node-vX.Y.Z-linux-x64.tar.xz` (or `linux-arm64`).
`WITH_NPM=0` or `WITHOUT_COREPACK=1` writes `node-vX.Y.Z-linux-x64-local`
instead, and that file is not uploaded as the canonical release asset.
An old local directory with the canonical name but without npm, npx, and
the license files is rejected. Remove it and rebuild. It is not reused.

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

A given version is built only once. To rebuild, delete that output directory.
If a build fails, nothing half-finished is left in `output/`; inspect `logs/`
and trigger the job again.

## Distributing builds

Finished packages can be published to [GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)
on this repository. That avoids running your own object storage.

Set `PUBLISH_GITHUB_REPO` to `owner/repo` and put a token in `GH_TOKEN` (or
`GITHUB_TOKEN`). Use a [fine-grained personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token)
with **Contents: Read and write** on that repository. Never commit the token.

After a successful pack, the job creates a release tagged `node-v<version>`
(for example `node-v24.22.3`) if it does not already exist, then uploads the
`.tar.xz`, `.sha256`, and (if signed) `.asc`. An x64 builder and an arm64
builder append their assets to the same release. Assets that are already
present are skipped; they are never overwritten (`gh release upload` is
called without `--clobber`).

These tags are deliberately separate from the project's own semver tags such
as `0.1.0`. Releases are created with `--latest=false` so a Node build does
not become the repository's "Latest" release.

If `PUBLISH_GITHUB_REPO` is unset, behavior is unchanged: artifacts stay
under `/data/output`. A failed publish sends a webhook notification when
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
links to the official Node.js release notes, and records the Alpine and
OpenSSL versions used for the build.

### Verifying a download

```sh
sha256sum -c node-v24.22.3-linux-x64.tar.xz.sha256   # macOS: shasum -a 256 -c

# If you publish GPG detached signatures (SIGN_KEY_ID), import the public
# key you posted next to the files, then:
gpg --verify node-v24.22.3-linux-x64.tar.xz.asc node-v24.22.3-linux-x64.tar.xz
```

Post your public key on the same repository (for example in the README or a
release) so users can check signatures.

## GitHub-hosted build (manual, dormant)

`.github/workflows/build-node.yml` is a manual workflow for a future
**public** repository. It has not been run. There is no measured compile or
publish to report.

The only trigger is `workflow_dispatch`. Push, pull request, and schedule do
not start it. Making the repository public does not start it either. After
the repository is public, start it by hand: **Actions → Build static Node.js
→ Run workflow**.

While `repository.private` is true, that manual run skips version lookup,
compilation, and publishing. The plan job still starts, long enough to write
the skip into the log. Compile and publish jobs do not start. GitHub's
documentation says standard GitHub-hosted runners are free for public
repositories; private repositories draw from the account's Actions minutes.
This guard is what skips the build. It is not a separate billing switch.

The `major` input defaults to `all`. The run reads
<https://nodejs.org/dist/index.json> and selects the newest stable source
release of Node.js 22, 24, and 26, using the same rule as
`check-and-build.sh` (`vMAJOR.MINOR.PATCH` and a `src` file). Those exact
versions are pinned for the rest of the run through the existing
`NODE_VERSION` setting. Choose `22`, `24`, or `26` to build one line first.
A major with no stable source release yet is skipped. The workflow builds only that canonical full archive. It has no input for a
node-only package. A release that already has `node-vX.Y.Z-linux-x64.tar.xz`
together with a `.sha256` and a `.manifest.json` whose sha256 matches is not
rebuilt. A tar with the same name but no manifest is left in place and the
run fails until someone removes that asset. Nothing is overwritten.

The build uses `ubuntu-latest` (Linux x64) and this repository's Alpine
image. The compile job can read the repository and does not receive
`GH_TOKEN` or `GITHUB_TOKEN`. Upstream signature and SHA-256 checks, the
static-link check, and `LICENSE` / `NOTICE` packaging stay in
`check-and-build.sh`. The release job, with `contents: write`, publishes
with the per-run `GITHUB_TOKEN`. No personal access token is required, and
this workflow does not add a signing secret. A `.tar.xz.asc` is uploaded
only when the build already produced one.

Release tags look like `node-v24.11.1`. They stay separate from project tags
such as `0.1.0` and are created with `--latest=false`. `gh release upload`
is called without `--clobber`, so existing assets are left in place,
including a partial upload from an earlier run. Each compile job times out
after 300 minutes, under the six-hour limit of GitHub-hosted runners. The
majors are separate jobs, so they do not share one timeout. The `.tar.xz`
and `.sha256` move to the publish job as Actions artifacts kept for one day.
Download the GitHub Release, not the artifact.

`tests/offline-build-workflow.sh` checks the planning and publish decisions
with local fixtures. It does not compile Node.js, contact GitHub, or create
a release.

### Fetching a build

Do **not** use the repository's "Latest" release or
`/repos/{owner}/{repo}/releases/latest` for these binaries. That pointer is
kept for project releases such as `0.1.0`.

Download a known Node version:

```sh
# Browser or curl:
# https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v24.22.3
# https://github.com/zackzergzeng/node-static-build-service/releases/download/node-v24.22.3/node-v24.22.3-linux-x64.tar.xz

gh release download node-v24.22.3 \
  --repo zackzergzeng/node-static-build-service \
  --pattern 'node-v24.22.3-linux-x64.tar.xz*'
```

To discover published Node builds, open the repository's Releases page, or
list tags that start with `node-v`:

```sh
gh release list --repo zackzergzeng/node-static-build-service
curl -fsSL https://api.github.com/repos/zackzergzeng/node-static-build-service/releases \
  | jq -r '.[] | select(.tag_name | startswith("node-v")) | .tag_name'
```

### Optional signing

If `SIGN_KEY_ID` is set and the secret key is available in `GNUPGHOME` (mount
the keyring read-only, mode 700), the job writes a detached armored signature
`*.tar.xz.asc`. The key must be able to sign non-interactively (no passphrase,
or a pre-started gpg-agent). Signing or publish failures do not delete local
artifacts.

## Older Docker / CentOS 7 hosts

- **Docker version and seccomp.** Alpine 3.14 and later use the `faccessat2`
  syscall. Docker versions before 20.10 (including the docker 1.13 package
  that shipped with CentOS 7) have a default seccomp profile that blocks it,
  which shows up as `Operation not permitted` from `make` or `[ -x ]`. Either
  install docker-ce 20.10 or newer from Docker's official repository, or pass
  `--security-opt seccomp=unconfined` (and, if `docker build` itself fails,
  build the image on a newer daemon and `docker save` / `docker load` it).
- The Dockerfile avoids `--platform`, multi-stage builds, and BuildKit-only
  features so an older daemon can still build the image.
- **SELinux.** If `getenforce` reports `Enforcing`, mount the volume with
  `:Z`, for example `-v /opt/node-static-build:/data:Z`.
- The host does not need a recent python3, gpg, or bash; those live in the
  container.

Building a multi-arch *image* with `docker buildx --platform linux/amd64,linux/arm64`
is possible, but compiling Node itself is much faster on a real machine of
that architecture. QEMU emulation can be tens of times slower.

## Resource needs

- **Disk.** About 5–8 GB per compile (the ~120 MB source tarball plus a much
  larger unpacked tree; cleaned up afterwards). The image is around 350 MB.
  Each finished version is about 120 MB (directory plus archive).
- **Memory.** Budget about 2 GiB per parallel `make` job. The default `JOBS`
  already drops with memory; set `-e JOBS=2` on a tight host.
- **Time.** Roughly 40–60 minutes on an 8-core machine; two hours or more on
  a smaller ARM board. That is why the default schedule is in the small hours.
- **Network.** At run time the container needs `nodejs.org` and `github.com`
  (keyring download; a failed refresh falls back to the cache; fully offline
  use is possible with `NODE_KEYRING`). Setting `OPENSSL_VERSION` also
  downloads OpenSSL from GitHub releases. Setting `PUBLISH_GITHUB_REPO` also
  needs access to `api.github.com` (and `uploads.github.com` for assets). The
  apk mirror is used only during `docker build`.

## Testing status

This is an early public draft. Please treat it as such.

**Covered (in a bubblewrap Alpine rootfs, not a real Docker daemon):**

- `check-and-build.sh --check`
- GPG verification of `SHASUMS256.txt.asc`
- `./configure` and the start of compilation
- Cleanup after a failed build
- Rejection of a dynamically linked binary

**Covered offline (no Node.js compile):** `tests/offline-build-workflow.sh`
checks version pinning, the private-repository guard, missing-release
handling, canonical asset names, Corepack configure arguments, and the shape
of `build-node.yml`.

**Not yet tested:**

- A real run of `.github/workflows/build-node.yml` for the canonical full archive (no compile or publish has been measured)
- A real `docker build` and `docker run` of this image
- A complete compile to a finished `node` binary, including the default npm layout and a `WITH_NPM=0` local tree
- arm64
- `OPENSSL_VERSION`
- A live webhook (`plain`, WeCom, DingTalk, or Feishu)
- GitHub Release publish (`PUBLISH_GITHUB_REPO`) and `SIGN_KEY_ID` signing
- Packaging `LICENSE` / `NOTICE` in a tarball from a complete Node compile

CI in this repository runs ShellCheck, Hadolint, and a `docker build` smoke
test that only checks that the image builds and `--help` runs. It does **not**
compile Node.js.

## License

The scripts, Dockerfile, and documentation in this repository are licensed
under the MIT License. See [LICENSE](LICENSE).

This project does **not** distribute Node.js, OpenSSL, npm, or Alpine
packages. If *you* redistribute artifacts that this tool produces, you must
follow their own licenses:

- A static `node` binary is a Node.js build. Node.js itself is MIT, but the
  official [LICENSE](https://github.com/nodejs/node/blob/main/LICENSE) also
  covers bundled libraries (including ICU under Unicode License v3, OpenSSL
  3.x under Apache License 2.0, V8 under a BSD-style license, and others).
  Each archive produced by this tool includes that file and a `NOTICE`.
- Setting `OPENSSL_VERSION` to a 3.x release pulls
  [OpenSSL](https://www.openssl.org/source/license.html) under Apache
  License 2.0. Releases before 3.0 remain under the older OpenSSL/SSLeay
  dual license.
- The default archive also ships the [npm CLI](https://github.com/npm/cli/blob/latest/LICENSE)
  bundled with that Node.js release, which is Artistic License 2.0, plus the
  licenses of npm's own dependencies. Those archives include `LICENSE.npm`.
  `WITH_NPM=0` omits npm.
- The fully static binary links musl and libstdc++. musl is MIT. libstdc++
  is covered by the GCC Runtime Library Exception, which permits static
  linking into a non-GPL program when the compilation process is eligible.
- Publishing a pre-built *service image* redistributes the Alpine packages
  installed in the Dockerfile (including GPL-licensed tools such as GCC and
  Bash). The official Alpine image documentation leaves license compliance
  for contained software with the image publisher. Shipping this source tree
  and letting users build the image themselves is the simpler path for an
  initial release.
