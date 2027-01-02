#!/usr/bin/env bash
set -euo pipefail

for cmd in timeout curl jq; do
    command -v "$cmd" >/dev/null || { printf 'Required command not found: %s\n' "$cmd" >&2; exit 1; }
done
here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=container/release/linux/engine.sh
. "$here/engine.sh"
url=http://127.0.0.1:1880/
p() { timeout -k 2s 8s "${engine[@]}" "$@"; }
state=unverified
if has_container "$name"; then
    state=$(p container inspect --format '{{.State.Status}}' "$name") || state=unverified
elif [[ $? == 1 ]]; then
    state=absent
fi
printf 'Container %s: %s\n' "$name" "$state"

ready=1
if [[ $state == running ]]; then
    if report=$(p exec "$name" demo status) &&
        run=$(sed -n 's/^Run  *: \(run-[0-9a-f-]*\)$/\1/p' <<<"$report") && [[ -n $run ]] &&
        reply=$(curl --noproxy '*' -sS --max-time 3 -w $'\n%{http_code}' "${url}api/status") &&
        [[ ${reply##*$'\n'} == 200 ]] &&
        summary=$(jq -er --arg run "$run" 'select(.run_id == $run and (.active_path == "A" or .active_path == "B")
          and (.latest_telemetry | type) == "object" and .latest_telemetry.run_id == $run) |
          "run=\(.run_id) active_path=\(.active_path) control=\(.control_status)"' <<<"${reply%$'\n'*}"); then
        printf 'Application: READY (%s)\n' "$summary"
        printf '%s\n' "$report"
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
