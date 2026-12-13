#!/usr/bin/env bash
# Runs pretix tests from this checkout against this source's built pretix,
# under eos's memory cap (e42 heavy): element42/test.sh [pytest arguments],
# by default pretix's shop tests (tests/presale). TEST_MEM (default 3G) and
# TEST_TIMEOUT (default 30m) set the test run's slot: the whole suite
# (element42/test.sh tests) takes TEST_MEM=8G and a longer timeout.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
(cd "$here" && sg e42 -c "e42 heavy --mem 3G --timeout 40m -- nix build --out-link $here/result-testenv .#testenv")
env=$(readlink -f "$here/result-testenv")
work=$(mktemp -d)
# No exec below: the EXIT trap has to run to remove $work.
trap 'rm -rf "$work"' EXIT
# Only the tests package on the path: src/pretix would shadow the built one.
ln -s "$here/../src/tests" "$work/tests"
# pretix's test settings with a writable root for django-compressor
# (element42/static_root.py), in the run's data directory.
ln -s "$here/static_root.py" "$work/static_root.py"
cat > "$work/element42_test_settings.py" <<'EOF'
import os

from static_root import writable_static_root
from tests.settings import *  # noqa: F401,F403
from tests.settings import DATA_DIR, STATIC_ROOT

COMPRESS_ROOT = writable_static_root(STATIC_ROOT, os.path.join(DATA_DIR, 'static'))
EOF
cd "$work"
args=("$@")
((${#args[@]})) || args=(tests/presale)
env PYTHONPATH="$work" DJANGO_SETTINGS_MODULE=element42_test_settings \
  sg e42 -c "e42 heavy --mem ${TEST_MEM:-3G} --timeout ${TEST_TIMEOUT:-30m} -- $env/bin/python -m pytest -p no:cacheprovider -q -n 2 $(printf '%q ' "${args[@]}")"
