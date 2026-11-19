# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security reports.

Report vulnerabilities privately through GitHub's private vulnerability
reporting:
<https://github.com/zackzergzeng/node-static-build-service/security/advisories/new>

## What this project does and does not do

This repository ships build *scripts* and a Dockerfile. It does not ship
Node.js binaries, OpenSSL sources, or webhook endpoints.

## Recommendations

- Leave `SKIP_GPG_VERIFY` at `0`. Skipping signature checks means a
  compromised `nodejs.org` (or a machine-in-the-middle) can feed the builder
  a trojaned tarball.
- Treat `NOTIFY_WEBHOOK` as a secret. Do not commit a real URL. The cron job
  environment is written to `/run/node-static-build-service.env` with mode
  `0600` inside the container; still avoid sharing the data volume or image
  layers that might contain the hook.
- Keep the cached keyring (`KEYRING_MAX_AGE_DAYS`, default 7) fresh enough
  that rotated Node.js release keys are picked up.
- Do not run the container with `--privileged` or a mounted `docker.sock`.
  This service is designed to compile inside the image, without
  docker-in-docker.
- If you publish a pre-built *service image*, you are redistributing Alpine
  packages (including GPL-licensed tools such as GCC and Bash) and must meet
  those licenses' source-availability terms. Publishing only this source tree
  avoids that obligation for the project itself.
- If you distribute the static `node` binary this tool produces, you must
  comply with the Node.js license and the licenses of its bundled
  dependencies. A `canonical` archive also includes the bundled npm tree and
  `LICENSE.npm`. npm and npx are JavaScript scripts; they are not static
  ELF programs, and this `node` still cannot load native addons. See the
  License section in the README.
- `.github/workflows/build-node.yml` publishes with the per-run
  `GITHUB_TOKEN` from the release job only (`contents: write`). The compile
  container is not given that token. Do not add a personal access token or a
  signing secret to make the workflow run.
