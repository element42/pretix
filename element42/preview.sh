#!/usr/bin/env bash
# The shop's preview on eos: the fork's pretix built from this checkout
# (flake.nix, .#preview) with the shop's plugin, running the plugin's demo
# (nachtschaft_demo: the events before, headstart and open) at
# http://10.1.2.10:$PREVIEW_PORT/ (default 8095).
#
# PLUGIN_REF=<branch> builds the plugin from that branch instead of the
# flake's pinned input.
#
#   element42/preview.sh start     build, migrate, make the demo, serve
#   element42/preview.sh restart   build the checkout's current code, serve it, same data
#   element42/preview.sh stop      stop the server by its PID
#   element42/preview.sh manage …  pretix-manage in the preview's settings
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
state=${XDG_STATE_HOME:-$HOME/.local/state}/pretix-preview-$port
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
  local override=""
  if [[ -n ${PLUGIN_REF:-} ]]; then
    [[ $PLUGIN_REF =~ ^[A-Za-z0-9._/-]+$ ]] || { echo "PLUGIN_REF: a branch name" >&2; exit 2; }
    override="--override-input plugin 'git+ssh://git@code.e42.nl:2222/nachtschaft/pretix-plugin.git?ref=$PLUGIN_REF'"
  fi
  mkdir -p "$state"
  # Each build in its own capped slot: after `&&` a build would run outside it.
  (cd "$here" && sg e42 -c "e42 heavy --mem 3G --timeout 40m -- nix build $override --out-link $state/pretix .#preview && e42 heavy --mem 3G --timeout 20m -- nix build $override --out-link $state/plugin .#plugin")
}

configure() {
  mkdir -p "$data" "$state/python"
  cat >"$state/pretix.cfg" <<EOF
[pretix]
instance_name=Shop preview
url=http://$listen
datadir=$data
currency=EUR

[database]
backend=sqlite3
name=$data/db.sqlite3

[mail]
from=preview@example.test

[django]
debug=true
EOF
  cp "$here/static_root.py" "$state/python/static_root.py"
  cat >"$state/python/preview_settings.py" <<'EOF'
# The preview's settings: email to files, the frontend as built, and a writable
# root for django-compressor (element42/static_root.py).
import os

from pretix.settings import *  # noqa: F401,F403
from pretix.settings import DATA_DIR, STATIC_ROOT
from static_root import writable_static_root

EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'
EMAIL_FILE_PATH = os.path.join(DATA_DIR, 'mail')
VITE_DEV_MODE = False
COMPRESS_ROOT = writable_static_root(STATIC_ROOT, os.path.join(DATA_DIR, 'compress'))
EOF
}

serve() {
  setsid env -i "${env_[@]}" "${cap[@]}" "$state/pretix/bin/pretix-manage" runserver --noreload "$listen" \
    </dev/null >>"$state/server.log" 2>&1 &
  local pid=$!
  echo "$pid" >"$pid_file"
  for _ in $(seq 120); do
    curl -fs -o /dev/null "http://$listen/" && { echo "preview: http://$listen/nachtschaft/ (events before, headstart, open)"; return 0; }
    # Not alive(): until the child has exec'd, its cmdline is still this
    # script's, without "runserver". The PID was just started, so it is ours.
    kill -0 "$pid" 2>/dev/null || break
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
  build
  configure
  rm -f "$data/db.sqlite3"
  manage migrate --noinput >>"$state/server.log" 2>&1
  manage nachtschaft_demo --preview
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
