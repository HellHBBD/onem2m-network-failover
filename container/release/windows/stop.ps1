podman stop --time 60 om2m-demo-v5

if ($LASTEXITCODE -ne 0) {
    throw "Container shutdown failed."
}
