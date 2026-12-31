podman exec om2m-demo-v3 demo reset
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host "Demo reset failed." -ForegroundColor Yellow
}
exit $ExitCode
