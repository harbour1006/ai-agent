#!/bin/sh
set -eu
umask 077
exec python3 -I "$(dirname "$0")/deploy/manage.py" "$@"
