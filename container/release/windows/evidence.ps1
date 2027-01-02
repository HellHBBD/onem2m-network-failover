podman exec om2m-demo-v5 demo evidence
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host "Evidence inspection did not pass." -ForegroundColor Yellow
}
exit $ExitCode
