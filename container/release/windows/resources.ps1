podman exec om2m-demo-v5 demo resources
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host "Resource inspection failed." -ForegroundColor Yellow
}
exit $ExitCode
