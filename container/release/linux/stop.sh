#!/usr/bin/env bash
set -euo pipefail

here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=container/release/linux/engine.sh
. "$here/engine.sh"
# The foreground manager passes the exact ID and start generation it owns.
target=${1:-$name}
generation=${2:-}
p() { timeout -k 5s 70s "${engine[@]}" "$@"; }
if has_container "$target"; then
    inspect=$(p container inspect --format '{{.Id}}|{{.Name}}|{{.Image}}|{{.State.Status}}|{{.State.StartedAt}}' "$target")
else
    rc=$?
    if [[ $rc != 1 ]]; then exit "$rc"; fi
    printf '%s is absent; nothing to stop.\n' "$name"
    exit 0
fi
IFS='|' read -r id actual_name actual_image state started <<<"$inspect"
expected=$image
if [[ ${engine[0]} == docker ]]; then  # its image ID depends on the image store
    expected=$(p image inspect --format '{{.Id}}' "$tag") || expected='sha256:unknown'
fi
if [[ ${actual_name#/} != "$name" || ${actual_image#sha256:} != "${expected#sha256:}" ]]; then
    printf 'Refusing to stop an incompatible container: %s\n' "$target" >&2
    exit 1
fi
if [[ -n $generation && $generation != "$started" ]]; then
    printf '%s was restarted independently; leaving the new run alone.\n' "$name"
    exit 0
fi
case $state in
    configured|created|exited|stopped)
        printf '%s is already stopped; nothing to do.\n' "$name" ;;
    *)
        printf 'Stopping %s (60-second graceful timeout)...\n' "$name"
        p stop -t 60 "$id" >/dev/null
        printf 'Stopped %s; container and image retained.\n' "$name" ;;
esac
