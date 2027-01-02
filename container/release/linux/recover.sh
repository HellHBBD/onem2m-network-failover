#!/usr/bin/env bash
target=${1-}
case ${target^^} in
    A|B|ALL) if [[ $# == 1 ]]; then
        here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
        # shellcheck source=container/release/linux/engine.sh
        . "$here/engine.sh"
        exec "${engine[@]}" exec "$name" demo recover "${target^^}"
    fi ;;
esac
printf 'Usage: %s A|B|ALL\n' "$0" >&2
exit 2
