#!/usr/bin/env bash
set -euo pipefail

here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=container/release/linux/engine.sh
. "$here/engine.sh"
url=http://127.0.0.1:1880/api
for cmd in jq curl timeout; do
    command -v "$cmd" >/dev/null || { printf 'Required command not found: %s\n' "$cmd" >&2; exit 1; }
done
report=$(mktemp -d "${TMPDIR:-/tmp}/om2m-demo-verify.XXXXXXXX")
printf 'Engine: %s\nEvidence directory: %s\n' "$("${engine[@]}" --version)" "$report"
checks=(initial usage fault-all recover-b evidence-a-to-b recover-a fault-b evidence-b-to-a recover-b-again
        history repeat resources reset restart shutdown)
declare -A results
manager=

record() {
    results[$1]=$2
    printf '%-18s %-10s %s\n' "$1" "$2" "$3" | tee -a "$report/summary.txt"
}
stop_manager() {
    [[ -n $manager ]] || return 0
    local pid=$manager rc=0
    manager=
    kill -TERM "$pid" 2>/dev/null || :
    wait "$pid" || rc=$?
    return "$rc"
}
finish() {
    local rc=$? key passed=0
    trap - EXIT
    trap '' INT TERM
    stop_manager || rc=1
    for key in "${checks[@]}"; do
        case ${results[$key]:-} in
            PASS) passed=$((passed + 1));;
            '') record "$key" UNVERIFIED 'No completed check (prerequisite or interruption).'; rc=1 ;;
            *) rc=1 ;;
        esac
    done
    printf '%s/%s checks passed. Evidence: %s\n' "$passed" "${#checks[@]}" "$report" | tee -a "$report/summary.txt"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

start_manager() {
    local log=$report/$1.log deadline=$((SECONDS + 360))
    "$here/start.sh" >"$log" 2>&1 &
    manager=$!
    while kill -0 "$manager" 2>/dev/null && (( SECONDS < deadline )); do
        if grep -Fxq 'Demo ready.' "$log"; then return 0; fi
        sleep 1
    done
    printf 'Foreground manager did not reach readiness. See %s\n' "$log" >&2
    return 1
}
snapshot() { curl --noproxy '*' -fsS --max-time 5 "$url/$1" >"$2" 2>>"$report/http-errors.log"; }
normal() {
    jq -er 'select(.active_path == "A" and .control_status == "IDLE" and
      .pending_command_id == null and .last_command_id == null and
      .latest_telemetry.active_path == "A" and .latest_telemetry.run_id == .run_id) |
      .run_id | select(type == "string" and length > 0)' "$1"
}
container_run() {
    timeout -k 2s 10s "${engine[@]}" container inspect --format '{{.Id}}|{{.State.StartedAt}}' "$name"
}

# step KEY PATH CONTROL COMMAND-COUNT SCRIPT ARGUMENT
# Run one presenter command, then require the same result for $hold seconds. This catches a
# late or unwanted switch, such as a failback after a recovery.
hold=5
step() {
    local key=$1 path=$2 control=$3 commands=$4 rc=0 end seen=0
    timeout -k 5s 60s "$here/$5" "$6" >"$report/$key.log" 2>&1 || rc=$?
    if [[ $rc != 0 ]]; then record "$key" FAIL "$5 $6 exited with $rc; see $key.log."; return; fi
    end=$((SECONDS + hold))
    while (( SECONDS <= end )); do
        if ! snapshot status "$report/$key.status.json" || ! snapshot 'events?limit=200' "$report/$key.events.json"; then
            record "$key" UNVERIFIED 'HTTP evidence missing.'; return
        fi
        if ! jq -e --arg run "$run" --arg path "$path" --arg control "$control" \
                '.run_id == $run and .active_path == $path and .control_status == $control and .pending_command_id == null' \
                "$report/$key.status.json" >/dev/null ||
            ! jq -e --argjson n "$commands" '[.items[] | select(.type == "COMMAND") | .command_id] |
                length == $n and (unique | length) == $n' "$report/$key.events.json" >/dev/null; then
            record "$key" FAIL "Expected path $path, $control and $commands command(s) in run $run."; return
        fi
        seen=$((seen + 1)); sleep 1
    done
    record "$key" PASS "Path $path, $control, $commands command(s); unchanged for $hold s ($seen reads)."
}
# evidence KEY FROM TO: Command, State and ACK in the CSE match the applied command.
evidence() {
    local key=$1 rc=0 id
    timeout -k 5s 30s "$here/evidence.sh" >"$report/$key.log" 2>&1 || rc=$?
    if [[ $rc == 0 ]] && snapshot status "$report/$key.status.json" &&
        id=$(jq -er --arg run "$run" 'select(.run_id == $run) | .last_command_id' "$report/$key.status.json") &&
        grep -Fxq "Run ID     : $run" "$report/$key.log" && grep -Fxq "Command ID : $id" "$report/$key.log" &&
        grep -Fxq "Direction  : $2 -> $3" "$report/$key.log" && grep -Fxq 'Evidence: CONSISTENT' "$report/$key.log"; then
        record "$key" PASS "Matching Command, State and ACK for $id."
    else
        record "$key" FAIL "CSE evidence for $2 -> $3 did not match (exit $rc)."
    fi
}
usage() {
    local script argument rc
    for script in fault.sh recover.sh; do
        for argument in '' C 'A B'; do
            rc=0
            # shellcheck disable=SC2086 # the empty and the two-word case are intended
            "$here/$script" $argument >>"$report/usage.log" 2>&1 || rc=$?
            if [[ $rc != 2 ]]; then record usage FAIL "$script '$argument' exited with $rc, not 2."; return; fi
        done
    done
    record usage PASS 'Missing and invalid arguments are rejected with exit code 2.'
}
applied_operations() { jq '[.items[] | select(.message | startswith("SCENARIO_APPLIED"))] | length' "$1"; }

start_manager first-start || exit 1
first=$(container_run) || exit 1
if snapshot status "$report/initial.json" && run=$(normal "$report/initial.json"); then
    record initial PASS "Path A / IDLE ($run)."
else
    record initial FAIL 'Could not establish initial Path A / IDLE.'
    exit 1
fi
usage
step fault-all A BLOCKED 0 fault.sh ALL
step recover-b B SUCCESS 1 recover.sh b
evidence evidence-a-to-b A B
step recover-a B SUCCESS 1 recover.sh A
step fault-b A SUCCESS 2 fault.sh B
evidence evidence-b-to-a B A
step recover-b-again A SUCCESS 2 recover.sh B
if grep -Fxq 'Commands in this run: 2' "$report/evidence-b-to-a.log" &&
    grep -Eq '^  1\. A -> B  SUCCESS  ' "$report/evidence-b-to-a.log" &&
    grep -Eq '^  2\. B -> A  SUCCESS  ' "$report/evidence-b-to-a.log"; then
    record history PASS 'Both successful commands are retained in one run.'
else
    record history FAIL 'The CSE does not hold both successful commands; see evidence-b-to-a.log.'
fi
before=$(applied_operations "$report/recover-b-again.events.json" 2>/dev/null) || before=
if [[ -n $before ]] && "$here/recover.sh" all >"$report/repeat.log" 2>&1 && grep -q '^No change: ' "$report/repeat.log" &&
    snapshot 'events?limit=200' "$report/repeat.json" && [[ $(applied_operations "$report/repeat.json") == "$before" ]]; then
    record repeat PASS 'A repeated request changes and records nothing.'
else
    record repeat FAIL 'A repeated request had an effect; see repeat.log.'
fi
if "$here/resources.sh" >"$report/resources.log" 2>&1 && [[ $(grep -c '\[CNT\]' "$report/resources.log") == 6 ]]; then
    record resources PASS 'The CSE returned both AEs and all six containers.'
else
    record resources FAIL 'Unexpected Resource Tree; see resources.log.'
fi
if timeout -k 5s 220s "$here/reset.sh" >"$report/reset.log" 2>&1 && snapshot status "$report/reset.json" &&
    new=$(normal "$report/reset.json") && [[ $new != "$run" ]]; then
    record reset PASS "Path A / IDLE on a new run ($new)."
else
    record reset FAIL 'Expected Path A / IDLE on a new run.'
fi
if ! stop_manager; then
    record restart FAIL 'First manager did not shut down cleanly; see first-start.log.'
    exit 1
fi
start_manager restart || exit 1
second=$(container_run) || exit 1
if snapshot status "$report/restart.json" && restarted=$(normal "$report/restart.json") &&
    [[ ${first%%|*} == "${second%%|*}" && $first != "$second" && $restarted != "$run" && $restarted != "${new:-}" ]]; then
    record restart PASS "Same container, new start and new Path A / IDLE run ($restarted)."
else
    record restart FAIL 'Could not establish a new start and clean run on the same container.'
fi
if stop_manager &&
    state=$(timeout -k 2s 10s "${engine[@]}" container inspect --format '{{.State.Status}}' "${second%%|*}") &&
    [[ $state == exited || $state == stopped ]]; then
    record shutdown PASS 'Manager stopped the demo and retained the container.'
else
    record shutdown FAIL 'Could not establish graceful shutdown; see restart.log.'
fi
