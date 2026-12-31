#!/usr/bin/env bash
if podman --remote=false exec om2m-demo-v3 demo reset; then
    printf 'Application reset completed.\n'
else
    rc=$?
    printf 'Application reset failed (exit %s).\n' "$rc" >&2
    exit "$rc"
fi
