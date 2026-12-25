# Node.js static build service: one long-running Alpine container that checks
# nodejs.org on a schedule and builds a fully static node when a new release
# of NODE_MAJOR appears. No docker-in-docker and no docker.sock.
#
# Self-contained: the build context is this directory and check-and-build.sh
# does the whole job (check, verify, compile, pack). Run from this directory:
#   docker build -t node-static-build-service .
ARG ALPINE_VERSION=3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
FROM alpine:${ALPINE_VERSION}
ARG ALPINE_VERSION
# Keep the entire APK revision. Both packages must exist on this Alpine branch.
ARG MUSL_VERSION=1.2.6-r7

# apk mirror for this image build only; nothing is installed at run time.
# Default is the official Alpine CDN. In mainland China you may prefer a
# closer mirror, for example:
#   docker build --build-arg APK_MIRROR=mirrors.tuna.tsinghua.edu.cn -t node-static-build-service .
ARG APK_MIRROR=dl-cdn.alpinelinux.org

# This is the only place dependencies are installed:
#   compile:         build-base (gcc, g++, make, binutils/readelf), linux-headers,
#                    python3, tar, file
#   OpenSSL pin: nasm, perl, perl-text-template
#   service:         bash, ca-certificates, curl, gnupg, github-cli, jq, tini, tzdata, xz
# Also refresh BusyBox and its installed subpackages inherited from the base
# image. The exact musl constraints still apply to this transaction.
# hadolint ignore=DL3018
RUN case "$MUSL_VERSION" in ''|*[!0-9.r-]*) echo 'Expected a full musl APK revision' >&2; exit 1 ;; esac \
 && sed -i "s#dl-cdn.alpinelinux.org#${APK_MIRROR}#g" /etc/apk/repositories \
 && apk add --no-cache --upgrade \
      bash \
      build-base \
      busybox \
      busybox-binsh \
      ca-certificates \
      curl \
      file \
      gnupg \
      github-cli \
      jq \
      linux-headers \
      "musl=$MUSL_VERSION" \
      "musl-dev=$MUSL_VERSION" \
      nasm \
      perl \
      perl-text-template \
      python3 \
      ssl_client \
      tar \
      tini \
      tzdata \
      xz

ENV TZ=UTC \
    DATA_DIR=/data \
    NODE_MAJOR=24 \
    WITHOUT_NPM=0 \
    CRON_SCHEDULE="15 4 * * *" \
    RUN_ON_START=0

COPY check-and-build.sh entrypoint.sh .github/scripts/node-*.sh .github/scripts/node_*.py .github/scripts/node-smoke.js /usr/local/bin/
COPY --chmod=0644 .github/scripts/release-policy.json .github/scripts/release-retirements.json \
    .github/scripts/release-inventory.json /usr/local/bin/
COPY --chmod=0644 .github/scripts/licenses/*.txt /usr/local/bin/licenses/
RUN python3 -B /usr/local/bin/node_platform.py image "$ALPINE_VERSION" "$MUSL_VERSION" \
 && chmod 0755 /usr/local/bin/licenses /usr/local/bin/check-and-build.sh /usr/local/bin/entrypoint.sh \
      /usr/local/bin/node-release.sh /usr/local/bin/node-deliver.sh \
 && chmod 0644 /usr/local/bin/node-common.sh /usr/local/bin/node-build.sh /usr/local/bin/node_*.py /usr/local/bin/node-smoke.js

VOLUME ["/data"]
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/entrypoint.sh"]
