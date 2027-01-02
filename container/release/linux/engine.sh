#!/usr/bin/env bash
# Shared by the other scripts, which source it; it does nothing on its own.
# The scripts use Podman unless OM2M_DEMO_ENGINE=docker is set. They never switch by themselves.
# shellcheck disable=SC2034 # the variables are used by the scripts that source this file
name=om2m-demo-v5
tag=localhost/om2m-failover-demo:5
image=bef7f9c3b3dbf088cd3c14523dc7b5b86314f06dc2d5f4d91d46c7334b31df20

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
case ${OM2M_DEMO_ENGINE-podman} in
    podman) engine=(podman --remote=false) ;;
    docker) engine=(docker) ;;
    *) printf 'Error: OM2M_DEMO_ENGINE must be podman or docker.\n' >&2; exit 2 ;;
esac
command -v "${engine[0]}" >/dev/null || fail "Required command not found: ${engine[0]}"
if [[ ${engine[0]} == docker ]]; then
    # The Dashboard is published on this machine's loopback, so the daemon must be local. A Docker
    # client can also be connected to Podman, which has to be selected as Podman.
    host=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')} || exit 1
    [[ $host == unix://* ]] || fail "The Docker endpoint $host is not a local socket."
    server=$(timeout -k 2s 8s docker version --format '{{range .Server.Components}}{{.Name}};{{end}}') ||
        fail 'Docker Engine is not usable. Start it, and check that you may use it without sudo.'
    [[ $server == Engine\;* ]] || fail "The Docker endpoint is not Docker Engine (${server%%;*})."
fi

# has_container NAME-OR-ID, has_image REFERENCE: 0 yes, 1 no, anything else means unknown.
# Like every engine call of start.sh, they finish before a Ctrl+C is handled.
has_container() (
    trap '' INT
    if [[ ${engine[0]} == podman ]]; then timeout -k 2s 8s "${engine[@]}" container exists "$1"; exit; fi
    found=$(timeout -k 2s 8s docker container ls -a --no-trunc --format '{{.ID}} {{.Names}}') || exit 2
    grep -Eq "(^| )$1( |\$)" <<<"$found"
)
has_image() (
    trap '' INT
    if [[ ${engine[0]} == podman ]]; then timeout -k 2s 8s "${engine[@]}" image exists "$1"; exit; fi
    found=$(timeout -k 2s 8s docker image ls -q "$1") || exit 2
    [[ -n $found ]]
)
