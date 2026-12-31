podman stop --time 60 om2m-demo-v4

if ($LASTEXITCODE -ne 0) {
    throw "Container shutdown failed."
}
