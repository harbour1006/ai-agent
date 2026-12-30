#!/bin/sh
# Foreground scheduler. No daemon install, privilege escalation or OS configuration.
set -eu
umask 077
base=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
: "${OPC_HOME:?}" "${OPC_RECOVERY_FILE:?}" "${OPC_SECOND:?}"
while :; do
    if ! OPC_CHANGE=local-timer "$base/deploy.sh" tick; then
        printf '%s\n' 'Monitor or daily backup failed; check local alerts and maintenance state.' >&2
    fi
    sleep 300
done
