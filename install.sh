#!/usr/bin/env bash
# Convenience entry point for script/v4.sh; MIT.
set -Eeuo pipefail
export OPENLIST_LITE_REPO="${OPENLIST_LITE_REPO:-bingbinghj/OpenList}"
export OPENLIST_LITE_REF="${OPENLIST_LITE_REF:-main}"
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ -f "$script_dir/script/v4.sh" ]]; then
    exec bash "$script_dir/script/v4.sh" "$@"
fi
work=$(mktemp /tmp/openlist-lite-entry.XXXXXX.sh)
trap 'rm -f -- "$work"' EXIT
curl --fail --silent --show-error --location \
    "https://raw.githubusercontent.com/$OPENLIST_LITE_REPO/$OPENLIST_LITE_REF/script/v4.sh" -o "$work"
bash "$work" "$@"
