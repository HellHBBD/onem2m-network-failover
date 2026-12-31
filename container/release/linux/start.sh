#!/usr/bin/env bash
set -euo pipefail

name=om2m-demo-v4
tag=localhost/om2m-failover-demo:4
image=b470a53c187d33640641ad75edbcd06121d0c8f31e6618051a8d9637b4621d67
archive=om2m-failover-demo-v4-amd64.tar.gz
digest=190bc94dbe69baa249ee9ee49352d8d079d3deca0cbd3c253191ec5c93b2ef72
here=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=${OM2M_DEMO_RELEASE_ROOT:-"$here/.."}

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
for cmd in podman curl jq flock timeout sha256sum; do
    command -v "$cmd" >/dev/null || die "Required command not found: $cmd"
done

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

# Ctrl+C is handled by this shell; let short Podman operations finish and report
# whether startup succeeded before deciding whether we own a running container.
p() ( trap '' INT; exec timeout -k 5s 25s podman --remote=false "$@" 9>&- )
batch() (
    trap '' INT
    exec 9>&-
    if command -v guard-run >/dev/null; then
        exec guard-run -- timeout -k 10s 120s "$@"
    fi
    exec timeout -k 10s 120s "$@"
)

p info >/dev/null || die 'Local Podman is not usable.'
id=
if p container exists "$name"; then
    saved=$(p container inspect "$name") || die "Cannot inspect $name."
    jq -e --arg image "$image" '.[0] |
      (.Image | sub("^sha256:"; "")) == $image and
      .Config.Entrypoint == ["demo"] and .Config.Cmd == ["serve"] and
      .Config.User == "demo" and .Config.StopTimeout == 60 and .Config.StopSignal == "SIGTERM" and
      .HostConfig.PortBindings == {"8000/tcp":[{"HostIp":"127.0.0.1","HostPort":"1880"}]} and
      (.Mounts | length) == 0 and (.Pod // "") == "" and
      (.HostConfig | (.NetworkMode == "pasta" or .NetworkMode == "slirp4netns" or
         .NetworkMode == "bridge") and .PidMode == "private" and .Privileged == false and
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

inspect_image() { p image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$1"; }
if p image exists "$image"; then
    printf 'Reusing verified local image %s.\n' "$image"
else
    [[ $? == 1 ]] || die 'Could not check the local image store.'
    if p image exists "$tag"; then
        die "$tag refers to another image; refusing to overwrite the local tag."
    else
        [[ $? == 1 ]] || die 'Could not check the release tag.'
    fi
    printf 'Loading the verified release archive into local Podman.\n'
    batch podman --remote=false load -i "$root/$archive" || die 'Image load failed.'
fi
identity=$(inspect_image "$image") || die 'Expected image ID is missing after preparation.'
[[ ${identity#sha256:} == "$image linux/amd64" ]] || die "Unexpected image identity/platform: $identity"
check_signal

if [[ -z $id ]]; then
    id=$(p create --name "$name" --pull=never --stop-timeout 60 \
        -p 127.0.0.1:1880:8000 "$image") || die "Could not create $name."
fi
check_signal
# Podman performs the authoritative port bind; preserve its error if unavailable.
p start "$id" >/dev/null || die "Could not start $name. Check the Podman error above (including conflicts on 127.0.0.1:1880)."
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
    same_run || die "$name terminated or changed during startup. See: podman logs $name"
    if report=$("$here/status.sh" 9>&- 2>/dev/null); then break; fi
    (( SECONDS < deadline )) || die "Readiness timed out. Run status.sh and inspect: podman logs $name"
    sleep 1 9>&- || check_signal
done
check_signal
printf '%s\n' "$report"
printf 'Dashboard: http://127.0.0.1:1880/\n'
printf 'In another terminal: status.sh, fault.sh, recover.sh, evidence.sh, resources.sh, reset.sh.\n'
printf 'Press Ctrl+C here to stop.\n'
printf 'Demo ready.\n'
while :; do
    check_signal
    same_run || die "$name terminated or changed unexpectedly. See: podman logs $name"
    sleep 1 9>&- || check_signal
done
