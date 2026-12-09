#!/usr/bin/env bash
# The resale preview on eos: the fork's pretix built from this checkout
# (flake.nix, .#preview) with the shop's plugin, running a sold-out
# DAGSCHAFT '27 (resale_demo) at http://10.1.2.10:8095/.
#
#   nachtschaft/preview.sh start     build, migrate, make the demo, serve
#   nachtschaft/preview.sh restart   build the checkout's current code, serve it, same data
#   nachtschaft/preview.sh stop      stop the server by its PID
#   nachtschaft/preview.sh manage …  pretix-manage in the preview's settings
#
# Email goes to files in the state directory, never out. Debug is on, so the
# environment is reduced to what pretix needs.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
port=${PREVIEW_PORT:-8095}
if ! [[ $port =~ ^[1-9][0-9]*$ ]] || ((port < 8080 || port > 8100 || port == 8090)); then
  echo "PREVIEW_PORT must be 8080 to 8100, not 8090 (OPS-19)" >&2
  exit 2
fi
state=${XDG_STATE_HOME:-$HOME/.local/state}/pretix-resale-preview-$port
data=$state/data
listen=10.1.2.10:$port
pid_file=$state/server.pid
cap=(systemd-run --user --scope -q -p MemorySwapMax=0 -p MemoryMax=2G)

env_=(PATH="$PATH" HOME="$HOME")
while IFS= read -r name; do env_+=("$name=${!name}"); done < <(compgen -e | grep '^XDG_')
env_+=(PRETIX_CONFIG_FILE="$state/pretix.cfg" PYTHONPATH="$state/python" DJANGO_SETTINGS_MODULE=preview_settings)

manage() { (cd "$state" && env -i "${env_[@]}" "${cap[@]}" "$state/pretix/bin/pretix-manage" "$@"); }

alive() {
  local pid
  pid=$(cat "$pid_file" 2>/dev/null) || return 1
  kill -0 "$pid" 2>/dev/null && grep -qaF runserver "/proc/$pid/cmdline" && grep -qaF "$listen" "/proc/$pid/cmdline"
}

# Nix sees the files git tracks: `git add -N` a new one first.
build() {
  (cd "$here" && sg e42 -c "e42 heavy --mem 3G --timeout 40m -- nix build --out-link $state/pretix .#preview && nix build --out-link $state/plugin .#plugin")
}

configure() {
  mkdir -p "$data" "$state/python"
  local overrides
  overrides=$(echo "$state"/plugin/lib/python3*/site-packages/pretix_nachtschaft/overrides)
  [[ -d $overrides ]] && ln -sfn "$overrides" "$data/templates"
  cat >"$state/pretix.cfg" <<EOF
[pretix]
instance_name=Nachtschaft resale preview
url=http://$listen
datadir=$data
currency=EUR

[database]
backend=sqlite3
name=$data/db.sqlite3

[mail]
from=preview@nachtschaft.test

[django]
debug=true
EOF
  cat >"$state/python/preview_settings.py" <<'EOF'
# The preview's settings: email to files, the frontend as built.
import os

from pretix.settings import *  # noqa: F401,F403
from pretix.settings import DATA_DIR

EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'
EMAIL_FILE_PATH = os.path.join(DATA_DIR, 'mail')
VITE_DEV_MODE = False
COMPRESS_ROOT = os.path.join(DATA_DIR, 'compress')
EOF
}

serve() {
  setsid env -i "${env_[@]}" "${cap[@]}" "$state/pretix/bin/pretix-manage" runserver --noreload "$listen" \
    </dev/null >>"$state/server.log" 2>&1 &
  echo $! >"$pid_file"
  for _ in $(seq 120); do
    curl -fs -o /dev/null "http://$listen/" && { echo "preview: http://$listen/nachtschaft/dagschaft-2027/"; return 0; }
    alive || break
    sleep 0.5
  done
  echo "the server did not start; see $state/server.log" >&2
  return 1
}

stop() {
  if alive; then
    local pid
    pid=$(cat "$pid_file")
    kill "$pid"
    for _ in $(seq 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
  fi
  rm -f "$pid_file"
}

case ${1:-} in
start)
  alive && { echo "already running" >&2; exit 1; }
  mkdir -p "$state"
  build
  configure
  rm -f "$data/db.sqlite3"
  manage migrate --noinput >>"$state/server.log" 2>&1
  manage resale_demo
  serve
  ;;
restart)
  build
  stop
  configure
  manage migrate --noinput >>"$state/server.log" 2>&1
  serve
  ;;
stop) stop ;;
manage) shift; configure; manage "$@" ;;
*) echo "usage: $0 start|restart|stop|manage …" >&2; exit 2 ;;
esac
