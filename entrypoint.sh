#!/usr/bin/env bash
# Container entrypoint (runs under tini).
#   no arguments  -> install the crontab and run busybox crond in the foreground
#   any arguments -> run them instead, e.g. `check-and-build.sh --check`
set -eu

DATA_DIR="${DATA_DIR:-/data}"
CRON_SCHEDULE="${CRON_SCHEDULE:-15 4 * * *}"
RUN_ON_START="${RUN_ON_START:-0}"
CRON_LOG_LEVEL="${CRON_LOG_LEVEL:-8}"
ENV_FILE=/run/node-static-build-service.env
JOB=/usr/local/bin/check-and-build.sh

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

if [ -n "${OPENSSL_VERSION:-}" ]; then
  echo 'OPENSSL_VERSION was removed. Set dependencies.openssl in NODE_DEPS_FILE.' >&2
  exit 2
fi
if [ -n "${GH_TOKEN:-}${GITHUB_TOKEN:-}${SIGN_KEY_ID:-}${GNUPGHOME:-}${PUBLISH_GITHUB_REPO:-}${NOTIFY_WEBHOOK:-}" ]; then
  echo 'Keep release credentials and notifications out of the builder. Run release.sh on the host.' >&2
  exit 2
fi
mkdir -p "${DATA_DIR}/output" "${DATA_DIR}/work" "${DATA_DIR}/logs"

# Persist only build settings for busybox crond.
mkdir -p /run
(
  umask 077
  for key in DATA_DIR OUTPUT_ROOT WORK_DIR LOG_DIR NODE_MAJOR NODE_VERSION NODE_DEPS_FILE \
      MIN_WORK_MIB MIN_OUTPUT_MIB CHECK_LOG_MAX_MIB CHECK_LOG_BACKUPS BUILD_LOG_RETENTION_DAYS \
      NODE_INDEX_URL NODE_DIST_URL NODE_RELEASE_KEYRING_URL NODE_KEYRING KEYRING_MAX_AGE_DAYS \
      SKIP_GPG_VERIFY KEEP_SOURCE WITHOUT_NPM WITHOUT_COREPACK JOBS TZ OUTPUT_UID OUTPUT_GID; do
    if [[ -v $key ]]; then printf "export %s=%q\n" "$key" "${!key}"; fi
  done > "$ENV_FILE"
)

# The job writes to the container log (PID 1's stdout) and, through the
# script itself, to ${DATA_DIR}/logs/check-and-build.log.
mkdir -p /etc/crontabs
printf '%s bash -c ". %s && exec %s" > /proc/1/fd/1 2>&1\n' "${CRON_SCHEDULE}" "${ENV_FILE}" "${JOB}" > /etc/crontabs/root
echo "$(date '+%Y-%m-%d %H:%M:%S %Z') node-static-build-service: NODE_MAJOR=${NODE_MAJOR:-24} arch=$(uname -m) schedule='${CRON_SCHEDULE}' TZ=${TZ:-UTC}"

case "${RUN_ON_START}" in
  1|true|yes)
    echo "RUN_ON_START=${RUN_ON_START}: running one check now"
    "${JOB}" &
    ;;
esac

exec crond -f -d "${CRON_LOG_LEVEL}"
