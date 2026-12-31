podman exec om2m-demo-v3 demo ready
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host "Demo is not ready." -ForegroundColor Yellow
}
exit $ExitCode
