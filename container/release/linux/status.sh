#!/usr/bin/env bash
set -euo pipefail

for cmd in podman timeout curl jq; do
    command -v "$cmd" >/dev/null || { printf 'Required command not found: %s\n' "$cmd" >&2; exit 1; }
done
name=om2m-demo-v5
url=http://127.0.0.1:1880/
p() { timeout -k 2s 8s podman --remote=false "$@"; }
state=unverified
if p container exists "$name"; then
    state=$(p container inspect --format '{{.State.Status}}' "$name") || state=unverified
elif [[ $? == 1 ]]; then
    state=absent
fi
printf 'Container %s: %s\n' "$name" "$state"

ready=1
if [[ $state == running ]]; then
    if body=$(curl --noproxy '*' -fsS --max-time 3 "${url}api/status") &&
        summary=$(jq -er 'select((.run_id | type) == "string" and (.active_path == "A" or .active_path == "B")
          and (.latest_telemetry | type) == "object" and .latest_telemetry.run_id == .run_id) |
          "run=\(.run_id) active_path=\(.active_path) control=\(.control_status)"' <<<"$body"); then
        printf 'Application: READY (%s)\n' "$summary"
        p exec "$name" demo status || :
        ready=0
    else
        printf 'Application: not ready or could not be verified\n'
    fi
else
    printf 'Application: not checked (demo container is not running)\n'
fi

http=$(curl --noproxy '*' -sS --max-time 3 -o /dev/null -w '%{http_code}' "$url") || http=unreachable
if [[ $http == 200 && $state == running ]]; then
    printf 'Dashboard: %s (HTTP 200)\n' "$url"
else
    printf 'Dashboard: %s (%s; demo availability not verified)\n' "$url" "$http"
    ready=1
fi
exit "$ready"
