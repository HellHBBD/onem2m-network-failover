#!/usr/bin/env bash
here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=container/release/linux/engine.sh
. "$here/engine.sh"
exec "${engine[@]}" exec "$name" demo resources
