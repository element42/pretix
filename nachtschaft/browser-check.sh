#!/usr/bin/env bash
# Checks the shop's frame in a browser against a running preview:
# nachtschaft/browser-check.sh [base URL] [screenshot directory]. The base URL
# defaults to http://10.1.2.10:${PREVIEW_PORT:-8095}/nachtschaft/open/. CHECK
# names the check in browser/ (default frame; basket checks the basket's in-place
# changes). The check runs under eos's memory cap and never submits a form or
# leaves the page.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
base=${1:-http://10.1.2.10:${PREVIEW_PORT:-8095}/nachtschaft/open/}
shots=${2:-}
check=$here/browser/${CHECK:-frame}.cjs
exec systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 \
  timeout 300 nix-shell -p nodejs playwright-test --run "$(cat <<SH
wrapper=\$(command -v playwright)
export NODE_PATH="\$(dirname "\$(readlink -f "\$wrapper")")/../lib/node_modules"
export PLAYWRIGHT_BROWSERS_PATH=\$(grep -o "/nix/store/[a-z0-9]*-playwright-browsers" "\$wrapper" | head -n 1)
node $(printf '%q' "$check") $(printf '%q' "$base") $(printf '%q' "$shots")
SH
)"
