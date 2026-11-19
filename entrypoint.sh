#!/bin/sh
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

mkdir -p "${DATA_DIR}/output" "${DATA_DIR}/work" "${DATA_DIR}/logs"

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

# busybox crond starts jobs with an empty environment, so save the container
# environment (NODE_MAJOR, JOBS, TZ, NOTIFY_WEBHOOK, ...) for the job to load.
mkdir -p /run
export -p | grep -v -E '^export (HOME|HOSTNAME|OLDPWD|PWD|SHLVL|TERM|_)=' > "${ENV_FILE}" || true
chmod 600 "${ENV_FILE}"

# The job writes to the container log (PID 1's stdout) and, through the
# script itself, to ${DATA_DIR}/logs/check-and-build.log.
mkdir -p /etc/crontabs
printf '%s . %s && %s > /proc/1/fd/1 2>&1\n' "${CRON_SCHEDULE}" "${ENV_FILE}" "${JOB}" > /etc/crontabs/root
echo "$(date '+%Y-%m-%d %H:%M:%S %Z') node-static-build-service: NODE_MAJOR=${NODE_MAJOR:-24} arch=$(uname -m) schedule='${CRON_SCHEDULE}' TZ=${TZ:-UTC}"

case "${RUN_ON_START}" in
  1|true|yes)
    echo "RUN_ON_START=${RUN_ON_START}: running one check now"
    "${JOB}" &
    ;;
esac

exec crond -f -d "${CRON_LOG_LEVEL}"
