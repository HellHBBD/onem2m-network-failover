param(
    [Parameter(Position = 0)]
    [string]$Path,

    [Parameter(ValueFromRemainingArguments = $true)]
    $Extra
)
if ($Extra -or ($Path -notin "A", "B", "ALL")) {
    [Console]::Error.WriteLine("Usage: .\fault.ps1 A|B|ALL")
    exit 2
}

$Target = $Path.ToUpperInvariant()
podman exec om2m-demo-v5 demo fault $Target
$ExitCode = $LASTEXITCODE
exit $ExitCode
