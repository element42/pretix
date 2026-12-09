#!/usr/bin/env bash
# Runs pretix tests from this checkout against this source's built pretix,
# under eos's memory cap (e42 heavy): nachtschaft/test.sh [pytest arguments],
# by default the resale tests and pretix's cart and checkout tests.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
(cd "$here" && sg e42 -c "e42 heavy --mem 3G --timeout 40m -- nix build --out-link $here/result-testenv .#testenv")
env=$(readlink -f "$here/result-testenv")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
# Only the tests package on the path: src/pretix would shadow the built one.
ln -s "$here/../src/tests" "$work/tests"
cd "$work"
args=("$@")
((${#args[@]})) || args=(tests/plugins/resale tests/presale/test_cart.py tests/presale/test_checkout.py)
exec env PYTHONPATH="$work" DJANGO_SETTINGS_MODULE=tests.settings \
  sg e42 -c "e42 heavy --mem 3G --timeout 30m -- $env/bin/python -m pytest -p no:cacheprovider -q -n 2 $(printf '%q ' "${args[@]}")"
