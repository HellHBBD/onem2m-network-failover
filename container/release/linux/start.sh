#!/usr/bin/env bash
set -euo pipefail

archive=om2m-failover-demo-v5-amd64.tar.gz
digest=4b13aa347822f19f24934724b9ff3ef253e2567352422800ece434b6b98dd8ba
# SHA-256 of the image's layers, platform, user and command as printed by content().
fingerprint=8a98b7609cf67bdf9197265492af0d1329cf5ccca58e16ddd32c8eb1736cb671
here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=${OM2M_DEMO_RELEASE_ROOT:-"$here/.."}

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
for cmd in curl jq flock timeout sha256sum; do
    command -v "$cmd" >/dev/null || die "Required command not found: $cmd"
done
# shellcheck source=container/release/linux/engine.sh
. "$here/engine.sh"

# Keep the per-user lock outside the extraction so separate copies cannot compete.
lock_base=/run/user/$UID
[[ -d $lock_base ]] || lock_base=${XDG_RUNTIME_DIR:-"$HOME/.cache"}
lock_dir=$lock_base/om2m-failover-demo
(umask 077; mkdir -p -- "$lock_dir")
exec 9>"$lock_dir/lifecycle.lock"
flock -n 9 || die 'Another start.sh is already managing the demo.'

signal=
owned=
generation=
trap 'signal=${signal:-SIGINT}' INT
trap 'signal=${signal:-SIGTERM}' TERM
cleanup() {
    local rc=$?
    trap - EXIT
    trap '' INT TERM
    if [[ -n $owned ]]; then
        printf '%s: invoking stop.sh for graceful shutdown.\n' "${signal:-Lifecycle exit}"
        "$here/stop.sh" "$owned" "$generation" 9>&- || rc=1
    fi
    exit "$rc"
}
trap cleanup EXIT
check_signal() { if [[ -n $signal ]]; then exit 0; fi; }

# Ctrl+C is handled by this shell; let short engine operations finish and report
# whether startup succeeded before deciding whether we own a running container.
p() ( trap '' INT; exec timeout -k 5s 25s "${engine[@]}" "$@" 9>&- )
batch() (
    trap '' INT
    exec 9>&-
    if command -v guard-run >/dev/null; then
        exec guard-run -- timeout -k 10s 120s "$@"
    fi
    exec timeout -k 10s 120s "$@"
)

p info >/dev/null || die "Local ${engine[0]} is not usable."
# Podman identifies an image by its config digest. The ID in Docker depends on the image store, so
# there the release tag is checked by content instead.
reference=$image
[[ ${engine[0]} == podman ]] || reference=$tag
content() { p image inspect --format '{{json .RootFS.Layers}} {{.Os}}/{{.Architecture}} {{.Config.User}} {{json .Config.Entrypoint}} {{json .Config.Cmd}}' "$1"; }
verify_image() {
    local found
    found=$(content "$reference") && [[ $(sha256sum <<<"$found") == "$fingerprint  -" ]]
}
id=
if has_container "$name"; then
    saved=$(p container inspect "$name") || die "Cannot inspect $name."
    if ! expected=$(p image inspect --format '{{.Id}}' "$reference") || ! verify_image; then
        die "Cannot verify the image of the existing $name; it was left untouched."
    fi
    jq -e --arg image "${expected#sha256:}" '.[0] |
      (.Image | sub("^sha256:"; "")) == $image and
      .Config.Entrypoint == ["demo"] and .Config.Cmd == ["serve"] and
      .Config.User == "demo" and .Config.StopTimeout == 60 and (.Config.StopSignal // "SIGTERM") == "SIGTERM" and
      .HostConfig.PortBindings == {"8000/tcp":[{"HostIp":"127.0.0.1","HostPort":"1880"}]} and
      (.Mounts | length) == 0 and (.Pod // "") == "" and
      (.HostConfig | (.NetworkMode == "pasta" or .NetworkMode == "slirp4netns" or
         .NetworkMode == "bridge" or .NetworkMode == "default") and
         (.PidMode == "private" or .PidMode == "") and .Privileged == false and
         .PublishAllPorts == false and .AutoRemove == false and
         (.RestartPolicy.Name == "no" or .RestartPolicy.Name == ""))' <<<"$saved" >/dev/null ||
        die "Existing $name is incompatible; it was left untouched."
    state=$(jq -r '.[0].State.Status' <<<"$saved")
    case $state in
        configured|created|exited|stopped) ;;
        running) die "$name is already running independently. Use status.sh, or stop it explicitly before starting." ;;
        *) die "Existing $name is in state $state; it was left untouched." ;;
    esac
    id=$(jq -er '.[0].Id' <<<"$saved")
else
    [[ $? == 1 ]] || die 'Could not check for the existing container.'
fi
check_signal

root=$(CDPATH='' cd -- "$root" && pwd -P) || die 'Cannot resolve the release root.'
[[ -r $root/$archive ]] || die "Release archive is missing: $root/$archive"
actual=$(cd -- "$root" && batch sha256sum -- "$archive") || die 'Could not checksum the release archive.'
[[ $actual == "$digest  $archive" ]] || die 'Release archive SHA-256 mismatch.'
check_signal

if has_image "$reference"; then
    verify_image || die "$reference is not the release image; refusing to overwrite the local tag."
    printf 'Reusing verified local image %s.\n' "$reference"
else
    [[ $? == 1 ]] || die 'Could not check the local image store.'
    if has_image "$tag"; then
        die "$tag refers to another image; refusing to overwrite the local tag."
    else
        [[ $? == 1 ]] || die 'Could not check the release tag.'
    fi
    printf 'Loading the verified release archive into local %s.\n' "${engine[0]}"
    batch "${engine[@]}" load -i "$root/$archive" || die 'Image load failed.'
fi
verify_image || die 'The local image is missing or does not match the release after preparation.'
check_signal

if [[ -z $id ]]; then
    id=$(p create --name "$name" --pull=never --stop-timeout 60 \
        -p 127.0.0.1:1880:8000 "$reference") || die "Could not create $name."
fi
check_signal
# The engine performs the authoritative port bind; preserve its error if unavailable.
p start "$id" >/dev/null || die "Could not start $name. Check the ${engine[0]} error above (including conflicts on 127.0.0.1:1880)."
owned=$id
generation=$(p container inspect --format '{{.State.StartedAt}}' "$id")
check_signal

same_run() {
    local current
    current=$(p container inspect --format '{{.State.Status}}|{{.State.StartedAt}}' "$id") &&
        [[ $current == "running|$generation" ]]
}
deadline=$((SECONDS + 200))
while :; do
    check_signal
    same_run || die "$name terminated or changed during startup. See: ${engine[0]} logs $name"
    if report=$("$here/status.sh" 9>&- 2>/dev/null); then break; fi
    (( SECONDS < deadline )) || die "Readiness timed out. Run status.sh and inspect: ${engine[0]} logs $name"
    sleep 1 9>&- || check_signal
done
check_signal
printf '%s\n' "$report"
printf 'Dashboard: http://127.0.0.1:1880/\n'
printf 'In another terminal: status.sh, fault.sh, recover.sh, evidence.sh, resources.sh, reset.sh.\n'
[[ ${engine[0]} == podman ]] || printf 'Set OM2M_DEMO_ENGINE=%s there as well.\n' "${engine[0]}"
printf 'Press Ctrl+C here to stop.\n'
printf 'Demo ready.\n'
while :; do
    check_signal
    same_run || die "$name terminated or changed unexpectedly. See: ${engine[0]} logs $name"
    sleep 1 9>&- || check_signal
done
