#!/usr/bin/env bash
target=${1-}
case ${target^^} in
    A|B|ALL) [[ $# == 1 ]] && exec podman --remote=false exec om2m-demo-v4 demo fault "${target^^}" ;;
esac
printf 'Usage: %s A|B|ALL\n' "$0" >&2
exit 2
