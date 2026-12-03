#!/usr/bin/env bash
# Linux counterpart of run.cmd: runs the pipeline with the server configs (Chromium, Linux fonts).
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"
PY="$DIR/.venv/bin/python"
[ -x "$PY" ] || PY="$DIR/.venv-layout/bin/python"
[ -x "$PY" ] || PY="python3"
exec "$PY" -m ccsu_pipeline "$@" --config config.server.json --collage-config collage-config.server.json
