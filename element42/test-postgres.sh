#!/usr/bin/env bash
# Runs the tests that need PostgreSQL against a throwaway PostgreSQL 15 from
# the flake's nixpkgs: pretix's tests/concurrency_tests (the preregistration
# lock among them, which SQLite skips) and the tests of the preregistration
# and resale plugins, whose locks SQLite skips too.
# Extra arguments go to pytest. CI's "postgresql tests" job runs it on build01.
# On eos, run it under the memory cap:
#   sg e42 -c "e42 heavy --mem 3G --timeout 30m -- element42/test-postgres.sh"
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$here"
nix build --out-link "$here/result-testenv" .#testenv
env=$(readlink -f "$here/result-testenv")
pg=$(nix build --no-link --print-out-paths --inputs-from . 'nixpkgs#postgresql_15^out')/bin

work=$(mktemp -d)
started=
cleanup() {
  # Stopped by its own data directory, never by name.
  [ -z "$started" ] || "$pg/pg_ctl" -D "$work/data" -m fast -w stop >/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT

port=$("$env/bin/python" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
"$pg/initdb" -D "$work/data" -U postgres --auth=trust >/dev/null
# The socket in $work: the default directory may not be writable, and a long
# path is refused (107 bytes at most).
"$pg/pg_ctl" -D "$work/data" -l "$work/postgres.log" -o "-h 127.0.0.1 -p $port -k $work" -w start >/dev/null
started=1
"$pg/createdb" -h 127.0.0.1 -p "$port" -U postgres pretix

cat > "$work/postgres.cfg" <<EOF
[database]
backend=postgresql_psycopg2
name=pretix
user=postgres
host=127.0.0.1
port=$port
EOF

# As test.sh: only the tests package on the path, and a writable static root.
ln -s "$here/../src/tests" "$work/tests"
ln -s "$here/static_root.py" "$work/static_root.py"
cat > "$work/element42_test_settings.py" <<'EOF'
import os
from static_root import writable_static_root
from tests.settings import *  # noqa: F401,F403
from tests.settings import DATA_DIR, STATIC_ROOT
COMPRESS_ROOT = writable_static_root(STATIC_ROOT, os.path.join(DATA_DIR, 'static'))
EOF
cd "$work"
# --reuse-db: pretix's concurrency tests skip without it. -rs lists the skips:
# a skipped test that needs PostgreSQL means it was not used, and fails the run.
set +e
env PYTHONPATH="$work" DJANGO_SETTINGS_MODULE=element42_test_settings PRETIX_CONFIG_FILE="$work/postgres.cfg" \
  "$env/bin/python" -m pytest -p no:cacheprovider -q -rs --reuse-db -p no:warnings \
  tests/concurrency_tests tests/plugins/preregistration tests/plugins/resale "$@" 2>&1 | tee "$work/pytest.log"
status=${PIPESTATUS[0]}
set -e
if grep -Eq '^SKIPPED .*(concurrency_tests|needs PostgreSQL)' "$work/pytest.log"; then
  echo "test-postgres: tests that need PostgreSQL were skipped, so it was not used" >&2
  exit 1
fi
exit "$status"
