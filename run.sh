#!/bin/bash
# Envoltorio que lanza launchd: fija PATH, elige Python y ejecuta el script.
set -u
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="${LANG:-es_ES.UTF-8}"
export LC_ALL="${LC_ALL:-es_ES.UTF-8}"
export PYTHONIOENCODING=utf-8

DIR="$(cd "$(dirname "$0")" && pwd)"
PY=""
for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$cand" ]; then PY="$cand"; break; fi
done
if [ -z "$PY" ]; then
  echo "[$(date '+%F %T')] ERROR: no encuentro python3 (brew install python)" >&2
  exit 1
fi
exec "$PY" "$DIR/ecomonews_podcast.py" "$@"
