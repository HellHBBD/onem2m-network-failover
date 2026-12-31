podman exec om2m-demo-v4 demo resources
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host "Resource inspection failed." -ForegroundColor Yellow
}
exit $ExitCode
