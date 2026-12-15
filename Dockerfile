# Node.js static build service: one long-running Alpine container that checks
# nodejs.org on a schedule and builds a fully static node when a new release
# of NODE_MAJOR appears. No docker-in-docker and no docker.sock.
#
# Self-contained: the build context is this directory and check-and-build.sh
# does the whole job (check, verify, compile, pack). Run from this directory:
#   docker build -t node-static-build-service .
ARG ALPINE_VERSION=3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
FROM alpine:${ALPINE_VERSION}
ARG ALPINE_VERSION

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
# Use the official multi-architecture index. Record the installed apk versions.
# hadolint ignore=DL3018
RUN sed -i "s#dl-cdn.alpinelinux.org#${APK_MIRROR}#g" /etc/apk/repositories \
 && apk add --no-cache \
      bash \
      build-base \
      ca-certificates \
      curl \
      file \
      gnupg \
      github-cli \
      jq \
      linux-headers \
      nasm \
      perl \
      perl-text-template \
      python3 \
      tar \
      tini \
      tzdata \
      xz \
 && printf 'alpine:%s\n' "$ALPINE_VERSION" > /etc/node-static-base

ENV TZ=UTC \
    DATA_DIR=/data \
    NODE_MAJOR=24 \
    WITHOUT_NPM=0 \
    CRON_SCHEDULE="15 4 * * *" \
    RUN_ON_START=0

COPY check-and-build.sh entrypoint.sh .github/scripts/node-*.sh .github/scripts/node_*.py .github/scripts/node-smoke.js /usr/local/bin/
COPY --chmod=0644 .github/scripts/release-policy.json /usr/local/bin/
RUN chmod 0755 /usr/local/bin/check-and-build.sh /usr/local/bin/entrypoint.sh \
      /usr/local/bin/node-release.sh /usr/local/bin/node-deliver.sh \
 && chmod 0644 /usr/local/bin/node-common.sh /usr/local/bin/node-build.sh /usr/local/bin/node_*.py /usr/local/bin/node-smoke.js

VOLUME ["/data"]
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/entrypoint.sh"]
