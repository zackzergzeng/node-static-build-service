# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - Unreleased

Initial public draft: a self-contained Alpine service that checks for new
Node.js releases and compiles a fully static `node` on a schedule.

### Changed

- The default archive is a **full** static Node.js distribution: `bin/node`
  plus the npm and npx bundled with that release. Filenames end in `-full`.
  `WITH_NPM=0` builds a `-minimal` node-only archive. Those names do not
  match older unsuffixed `linux-x64` assets, so a new build is not skipped
  because a node-only package was already published.
- `./configure` passes `--without-corepack` only when that flag is still in
  `./configure --help`. Node.js 26 omits it and does not enable Corepack.
  Yarn and pnpm are not downloaded. The image does not install Rust, so the
  TC39 Temporal JavaScript API stays disabled.

### Added

- Long-running `alpine:3.22` image with tini and busybox crond
- GPG verification of `SHASUMS256.txt.asc` via [nodejs/release-keys](https://github.com/nodejs/release-keys)
- Optional OpenSSL replacement, bundled npm (default), webhook notifications
- Each `.tar.xz` includes the Node.js `LICENSE` and a `NOTICE` stating that
  the build is unofficial and that a fully static `node` cannot load native
  addons. A `-full` archive also includes `LICENSE.npm`
- Optional publish to GitHub Releases (`PUBLISH_GITHUB_REPO`, `GH_TOKEN`)
  under artifact tags like `node-v24.22.3` (created with `--latest=false` so
  they do not replace the project's own "Latest" release), plus optional GPG
  detached signatures (`SIGN_KEY_ID`)
- CI: ShellCheck, Hadolint, and a `docker build` smoke test (no full Node compile)
- Dormant manual workflow `.github/workflows/build-node.yml`
  (`workflow_dispatch` only) for public linux-x64 builds of Node.js 22, 24,
  and 26. Private runs skip. It has not been executed.

### Notes

- Test coverage is limited. See the Testing section in the README.
- Defaults in this public draft use the official Alpine apk CDN and `TZ=UTC`.
