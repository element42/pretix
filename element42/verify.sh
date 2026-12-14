#!/usr/bin/env bash
# The whole check, which CI's "verify" job runs on build01: flake8 and isort
# over src (src/setup.cfg configures both), then pretix's whole test suite
# from this checkout against this source's built pretix, on SQLite.
# VERIFY_WORKERS (default 4) sets pytest-xdist's workers; extra arguments go
# to pytest. On eos, never run it bare: it takes two e42 heavy slots,
#   sg e42 -c "e42 heavy --mem 8G --timeout 6h -- element42/verify.sh"
# and element42/test.sh runs a part of the suite in one.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$here"
nix build --out-link "$here/result-testenv" .#testenv
env=$(readlink -f "$here/result-testenv")
lint=$(nix build --no-link --print-out-paths --inputs-from . \
  'nixpkgs#python3Packages.flake8' 'nixpkgs#python3Packages.isort' | sed 's|$|/bin|' | paste -sd:)

(cd "$here/../src" && PATH="$lint:$PATH" flake8 . && PATH="$lint:$PATH" isort -c .)

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# As test.sh: only the tests package on the path, and a writable static root.
ln -s "$here/../src/tests" "$work/tests"
ln -s "$here/static_root.py" "$work/static_root.py"
cat > "$work/element42_test_settings.py" <<'PY'
import os
from static_root import writable_static_root
from tests.settings import *  # noqa: F401,F403
from tests.settings import DATA_DIR, STATIC_ROOT
COMPRESS_ROOT = writable_static_root(STATIC_ROOT, os.path.join(DATA_DIR, 'static'))
PY
cd "$work"
# tests/e2e drives pretix's widget in Playwright's browsers, which pretix's
# own CI runs in a job of their own; the widget is pretix's, unchanged here,
# and the shop's pages have element42/browser-check.sh.
env PYTHONPATH="$work" DJANGO_SETTINGS_MODULE=element42_test_settings \
  "$env/bin/python" -m pytest -p no:cacheprovider -q -p no:warnings -n "${VERIFY_WORKERS:-4}" tests --ignore=tests/e2e "$@"
