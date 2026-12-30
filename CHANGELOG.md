# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- New Alpine 3.25 builders pin `musl` and `musl-dev` to `1.2.6-r9` for
  [OVE-20261229-0001](https://www.openwall.com/lists/musl/2026/12/30/1).
  Rebuild self-hosted images without cache and replace running containers.
  Existing static Node.js packages still contain their original musl.
- Platform preflight, release health and the daily dependency report now
  recognize OVE identifiers. A fix without a recognized ID still triggers
  a warning when the installed revision is older.

## [0.5.0] - 2026-12-29

This build service release updates hosted planning and reporting. Existing
Node.js downloads, signatures, platform pins and bundled dependencies are unchanged.

### Added

- The daily [Linux assessment](README.md#record-a-linux-assessment)
  highlights decisions due within seven UTC days and those already expired.
  The report includes the time remaining and Actions emits one warning.
  Deadlines alone do not trigger incidents or block publication.
- [Release health](README.md#release-health-alerts) shows Node.js support
  dates and warns 30 days before a tracked line reaches end of life.
  Retirement still requires a reviewed policy change.

### Changed

- Hosted release planning compares the registered platform, Dockerfile pins
  and Alpine candidates before compilation. Changes, expired support or
  incomplete checks defer new builds for review. Unrelated metadata repairs
  and download verification continue. Existing pins and archives are unchanged.
- [Dependency review](README.md#reading-the-maintenance-categories) separates
  upstream findings, platform changes and historical tools. Confirmed Linux
  impact and reviewed exclusions take precedence. The summary compares
  bundled npm, tar and pacote versions by architecture.

### Fixed

- Alpine and musl checks now follow the same maintenance policy as dependency
  review. Historical packages retain integrity checks and appear separately.
  A shared platform still raises alerts for maintained versions.
- Component inventories keep the exact replacement package when a retired
  source points to a later revision such as `-r2`.

## [0.4.1] - 2026-12-25

### Fixed

- Fresh Alpine 3.25 builders update BusyBox, busybox-binsh and ssl_client
  and check a minimum of 1.38.0-r13 on both architectures. Rebuild self-hosted
  images without cache and replace existing containers to apply the update.
  The Alpine index digest and exact musl revision are unchanged.

### Changed

- [Dependency review](README.md#record-a-linux-assessment) separates Linux
  decisions by scope and exact evidence. Expired or changed assessments
  return to review. The report prioritizes tar inside the bundled npm tree.
- [Release health](README.md#release-health-alerts) reports confirmed impacts
  through the existing optional issue. Incomplete checks and stale reports
  prevent automatic closure. Advisory availability does not gate publication.

This build service update leaves existing Node archives and their bundled
npm dependencies unchanged. Continue to follow upstream fixes.

## [0.4.0] - 2026-12-24

This release adds read-only dependency reports to the build service.
Existing Node.js archives, checksums and signatures are unchanged.

### Added

- [Dependency review](README.md#dependency-review) exports per-architecture
  component evidence from verified downloads. Legacy packages retain their
  evidence gaps and retired packages keep their migration targets.
- Alpine checks distinguish static libraries, historical build tools and
  fresh native x64 and ARM64 builders. Node security checks highlight notices
  missing from structured data and show embedded library versions for review.
- Installed npm dependencies are matched against reviewed GitHub advisories
  by package, version and path. Actions retains the JSON reports for seven days.
  Missing feeds and advisory matches leave signing and release gates unchanged.

### Changed

- [Recovery guidance](README.md#signing-and-recovery) now explains when
  saving notes on an older release may lock its tag and assets.

## [0.3.1] - 2026-12-23

This patch updates the build service. Rebuild your local builder image
and update the host scripts together. Existing Node.js packages, signatures
and checksums are unchanged.

### Fixed

- [Self-hosted publication](README.md#distributing-builds) stages files in a
  draft and verifies the uploaded digests before publication. Single-host
  builds keep the existing default. For one x64 and ARM64 release, set
  `PUBLISH_ARCHES=all` on both hosts and upload in sequence.
- [Release planning](README.md#signing-and-recovery) identifies failed runs
  with retained build artifacts before recompiling. It links to the original
  run and leaves unrelated versions and metadata repairs in the plan.
- [Docker guidance](README.md#docker-requirements) now covers BuildKit and
  the default seccomp profile. Compose uses the current specification.

### Added

- [Release health](README.md#release-health-alerts) reminds maintainers
  after 24 hours and alerts after 48 hours if a locked release still needs
  registration. The verified inventory patch remains available.
- Both download guides flag the end of platform maintenance for this project's
  `v26.15.0` packages. Verify and deploy
  [v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1).

## [0.3.0] - 2026-12-23

This release updates the build service and download verifier. Upgrade from
`0.2.0` with the full source archive so the verifier can load its policy,
inventory and retirement records. Existing Node.js archives and signatures
are unchanged.

### Added

- [Release health](https://github.com/zackzergzeng/node-static-build-service/pull/17)
  checks build failures, missed schedules, release delays and incomplete
  packages. An optional GitHub issue stays open until all checks recover.
- [Release inventory and lock checks](https://github.com/zackzergzeng/node-static-build-service/pull/18)
  detect missing or replaced releases, moved tags and missing historical
  assets. After publication the finalizer reads back the same release by
  ID to confirm GitHub has locked it.
- [Platform checks](https://github.com/zackzergzeng/node-static-build-service/pull/20)
  report expired Alpine support and missing musl security fixes for the
  builder and maintained Node packages. Release health prepares an
  append-only inventory update for newly locked releases and can open a PR.
- [Reviewed retirements](https://github.com/zackzergzeng/node-static-build-service/pull/21)
  keep historical packages verifiable and direct users to a registered
  replacement. Users of `v26.15.0` should verify and deploy
  [v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1).

### Changed

- CI verifies the ShellCheck 0.12.0 archive by SHA-256 and runs Hadolint
  2.15.1 from a digest-pinned image.
- The [English and Chinese download examples](https://github.com/zackzergzeng/node-static-build-service/pull/19) now use
  [Node.js v26.15.1](https://github.com/zackzergzeng/node-static-build-service/releases/tag/node-v26.15.1).
  Both Linux architectures have archive and signature attestations.

### Fixed

- [Draft discovery](https://github.com/zackzergzeng/node-static-build-service/pull/16)
  retries read-only lookups when GitHub takes time to list a newly created
  draft. The publisher creates the draft only once.
- When a package revision exceeds the local policy, `verify` and `verify-all`
  check the locked release's tag and the policy at that commit. Each required
  attestation must identify the same commit. The local signing policy stays
  unchanged.

## [0.2.0] - 2026-12-17

This release updates the build service and its download verifier. The six
existing Linux archives keep their original signatures and checksums.

### Added

- New hosted releases stage both architectures in a draft. The final job
  checks all twelve files and verifies signatures and build provenance
  before publication. Reviewed rebuilds can use a new revision tag.
- The daily platform check compares both architectures with Alpine indexes,
  support dates and musl security fixes. Platform overrides can be tested
  without publishing.
- New packages include static library and npm notices. The
  [supplemental notices](THIRD_PARTY_NOTICES.md) identify the original
  six archives by SHA-256.
- The hosted release policy defines tracked majors, historical verification
  lines and the exact PR regression version. CI checks the dispatch menu.
- Standard builds include `dependencies.json`, `build-info.json` and a
  package-level SPDX 2.3 SBOM in the archive.
- Daily read-only release checks and `verify-all` authenticate the signature
  and archive attestations. The three original x64 digests predate archive
  attestations and still require a valid attested signature.
- Native x64 and ARM64 integration runs build the custom example and test
  its packaged runtime, including an offline npm install and npx invocation.
- The main branch ruleset template includes `Native build verification`.
  Administrators with an existing ruleset can [add the check](SECURITY.md#main-branch-policy).
- Self-hosted builds check available space before downloading sources.
  `--preview-logs` shows the next check log rotation and compiler log expiration.
- Custom builds can export bundled versions with `--list-deps`, read JSON
  pins with `--config` or `NODE_DEPS_FILE`, and verify sources with `--check`.
  Each configuration has a separate local archive with `DEPENDENCIES.json`.
- New runtime packages carry the upstream Node.js README and the changelog
  for the selected major. Previously published archives remain unchanged.
- Build checks verify the documentation, npm and npx launchers and versions,
  and the Corepack launcher when the build enables it.
- Native GitHub runners build and smoke-test Linux x64 and ARM64 packages
  independently. Each version shares one release tag across architectures.
- Hosted builds get archive provenance, detached OpenPGP signatures, public
  keys and GitHub attestations of the signatures. Maintainers can sign a
  verified archive by version, architecture and SHA-256 without rebuilding.
- The download verifier checks workflow identity, OpenPGP signature,
  public key, checksum and full-distribution manifest in one command.

### Fixed

- Sort ICU object lists in generated build files to stabilize link order
  without modifying verified upstream source files.
- Exact-version verification has its own queue so a long regression build
  cannot hold up scheduled release checks. Actions reports queue and stage times.
- The builder waits for its log writer on exit so a caller can immediately
  read the complete status or failure message.
- Each Node version publishes and signs independently. A missing checksum
  or manifest can be restored without rebuilding or trusting a new digest
  for signing. A failed lookup, checksum conflict or missing signing file
  fails the run after other versions and architectures proceed.
- Cache hits check existing metadata. A trusted signature can recover
  missing sidecars without replacing a signed archive.

### Changed

- New builders use a pinned Alpine 3.25 image with musl and musl-dev
  `1.2.6-r7`. Rebuild the image before compiling new runtimes.
- Self-hosted signing, upload and notifications now run through `release.sh`
  on the host. Remove release credentials from the build service.
- Set `dependencies.openssl` in a local JSON configuration for custom builds.
  The old `OPENSSL_VERSION` variable is rejected. Standard packages use
  only the bundled OpenSSL.
- Build artifacts and failure logs are retained for seven days.
- The builder, publisher and verifier share the manifest rules. Both build
  paths select stable sources and generate release notes using shared code.
- Automatic parallelism accounts for cgroup memory limits. Configure keeps
  `--fully-static` and adds `--enable-static` only when upstream advertises it.

## [0.1.0] - 2026-12-12

This Alpine service checks for new Node.js releases on a schedule and
compiles a fully static `node` for the host architecture.

### Changed

- The default archive is the canonical `node-vX.Y.Z-linux-<arch>.tar.xz`:
  static `bin/node` plus the npm and npx bundled with that release, with
  `LICENSE`, `LICENSE.npm`, and `NOTICE`. A `.manifest.json` records
  `distribution=full` and the archive sha256.
- `WITHOUT_NPM=1` and `WITHOUT_COREPACK=1` are local exclusions. Their output
  is `...-local` and is not published as the canonical asset.
- `--without-corepack` is passed only when `WITHOUT_COREPACK=1` and the
  Node version still accepts it. Node.js 26 rejects that setting. The
  default passes neither Corepack flag. Yarn and pnpm are not downloaded.
  The image does not install Rust, so the TC39 Temporal JavaScript API
  stays disabled.
- A publish retry checks the GitHub archive digest and existing release metadata.
  It fills in missing metadata for a verified full archive and rejects conflicts.

### Added

- Long-running `alpine:3.22` image with tini and busybox crond
- GPG verification of `SHASUMS256.txt.asc` via [nodejs/release-keys](https://github.com/nodejs/release-keys)
- Optional OpenSSL replacement, bundled npm (default), webhook notifications
- Each `.tar.xz` includes the Node.js `LICENSE` and a `NOTICE` stating that
  the build is unofficial and that a fully static `node` cannot load native
  addons. The default archive also includes `LICENSE.npm`
- Optional publish to GitHub Releases (`PUBLISH_GITHUB_REPO`, `GH_TOKEN`)
  under artifact tags like `node-v24.22.3` (created with `--latest=false` so
  they do not replace the project's own "Latest" release), plus optional GPG
  detached signatures (`SIGN_KEY_ID`)
- PR CI runs ShellCheck, Hadolint, offline release tests, and a Docker image smoke test.
- Linux x64 builds check for new Node.js 22, 24, and 26 releases daily at
  04:15 UTC and when a change to the build workflow lands on `main`.
  Same-repository PRs that change the build run a read-only `v26.13.1`
  regression build. Manual runs can verify a branch or an exact version
  as an artifact. Only default-branch runs without a version pin can publish.
- Hosted builds extract the archive and check its Node.js, npm, npx, and static ELF before upload.

### Notes

- Test coverage is limited. See the Testing section in the README.
- The service defaults to the official Alpine apk CDN and `TZ=UTC`.
