#!/usr/bin/env bash
here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=container/release/linux/engine.sh
. "$here/engine.sh"
if "${engine[@]}" exec "$name" demo reset; then
    printf 'Application reset completed.\n'
else
    rc=$?
    printf 'Application reset failed (exit %s).\n' "$rc" >&2
    exit "$rc"
fi
