#!/usr/bin/env bash
# gatekeep dev/serve helper.
#
#   ./dev.sh setup     install backend + frontend dependencies
#   ./dev.sh dev       backend on :8811 + Vite dev server on :5273 (hot reload)
#   ./dev.sh serve     build the frontend, then serve everything from :8811
#   ./dev.sh stop      stop whatever is listening on the gatekeep port
#   ./dev.sh update    git pull, rebuild, reinstall, restart the service
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${GATEKEEP_PORT:-8811}"
UV="${UV:-$HOME/.local/bin/uv}"
PY="$ROOT/backend/.venv/bin/python"

stop_backend() {
  local pids
  pids=$(ss -lptn "sport = :$PORT" 2>/dev/null | grep -oP 'pid=\K[0-9]+' | sort -u || true)
  [ -n "$pids" ] && { echo "stopping $pids on :$PORT"; kill $pids; sleep 1; } || true
}

case "${1:-dev}" in
  setup)
    "$UV" venv --python 3.13 "$ROOT/backend/.venv"
    (cd "$ROOT/backend" && "$UV" pip install -e '.[dev]')
    (cd "$ROOT/frontend" && npm install)
    echo "ready — run ./dev.sh dev"
    ;;

  dev)
    stop_backend
    (cd "$ROOT/backend" && GATEKEEP_RELOAD=1 "$PY" -m gatekeep) &
    BACK=$!
    trap 'kill $BACK 2>/dev/null || true' EXIT
    (cd "$ROOT/frontend" && npm run dev)
    ;;

  serve)
    (cd "$ROOT/frontend" && npm run build)
    stop_backend
    cd "$ROOT/backend" && exec "$PY" -m gatekeep
    ;;

  stop)
    stop_backend
    ;;

  update)
    # The three things a pull does not do by itself: the served UI is built
    # output, Python is loaded at start, and a new dependency needs installing.
    # --ff-only so a local edit is never silently merged over.
    (cd "$ROOT" && git pull --ff-only)
    (cd "$ROOT/frontend" && npm install --silent && npm run build)
    (cd "$ROOT/backend" && "$UV" pip install -q -e .)
    if systemctl --user is-enabled gatekeep >/dev/null 2>&1; then
      systemctl --user restart gatekeep
      echo "restarted the gatekeep service — migrations run on this boot"
    else
      echo "updated. gatekeep is not installed as a service; restart it yourself"
      echo "(or install it: see 'Running as a service' in docs/reference.md)"
    fi
    ;;

  *)
    sed -n '2,7p' "$0" | sed 's/^# \?//'
    exit 1
    ;;
esac
