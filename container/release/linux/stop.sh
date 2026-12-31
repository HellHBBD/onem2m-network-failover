#!/usr/bin/env bash
set -euo pipefail

name=om2m-demo-v3
image=7fe5a279206d1a9d155bb18aaa9ac530985833521bdde38a5f8e313cc7eb5717
# The foreground manager passes the exact ID and start generation it owns.
target=${1:-$name}
generation=${2:-}
p() { timeout -k 5s 70s podman --remote=false "$@"; }
if p container exists "$target"; then
    inspect=$(p container inspect --format '{{.Id}}|{{.Name}}|{{.Image}}|{{.State.Status}}|{{.State.StartedAt}}' "$target")
else
    rc=$?
    if [[ $rc != 1 ]]; then exit "$rc"; fi
    printf '%s is absent; nothing to stop.\n' "$name"
    exit 0
fi
IFS='|' read -r id actual_name actual_image state started <<<"$inspect"
if [[ ${actual_name#/} != "$name" || ${actual_image#sha256:} != "$image" ]]; then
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
        p stop --ignore --time 60 "$id" >/dev/null
        printf 'Stopped %s; container and image retained.\n' "$name" ;;
esac
