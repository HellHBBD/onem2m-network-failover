podman exec om2m-demo-v5 demo status
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host "Demo is not ready." -ForegroundColor Yellow
}
exit $ExitCode
