$Container = "om2m-demo-v5"
$Image = "localhost/om2m-failover-demo:5"
$ImageId = "bef7f9c3b3dbf088cd3c14523dc7b5b86314f06dc2d5f4d91d46c7334b31df20"
$Archive = Join-Path (Split-Path -Parent $PSScriptRoot) "om2m-failover-demo-v5-amd64.tar.gz"
$ArchiveSha256 = "4b13aa347822f19f24934724b9ff3ef253e2567352422800ece434b6b98dd8ba"
$Dashboard = "http://127.0.0.1:1880/"
$Failed = $false
$Owned = $false
$Locked = $false
$Generation = $null
$Client = $null
$Lock = $null
$ErrorActionPreference = "Stop"
# Check native exit codes explicitly, even if a PowerShell 7 caller enables this option.
$PSNativeCommandUseErrorActionPreference = $false

function Assert-DashboardPortFree {
    $Probe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 1880)
    try {
        $Probe.ExclusiveAddressUse = $true
        $Probe.Start()
    } catch [Net.Sockets.SocketException] {
        throw "Windows TCP 127.0.0.1:1880 cannot be bound. Check for another listener; no listener was stopped."
    } finally {
        $Probe.Stop()
    }
}

try {
    $Lock = [Threading.Mutex]::new($false, "Local\om2m-demo-v5-launcher")
    try {
        $Locked = $Lock.WaitOne(0)
    } catch [Threading.AbandonedMutexException] {
        $Locked = $true
    }
    if (-not $Locked) {
        throw "Demo is already running or another launcher is starting it."
    }

    Write-Host "Checking Podman Machine..."
    & { $ErrorActionPreference = "Continue"; podman info --format '{{.Host.OS}}/{{.Host.Arch}}' 2>$null }
    if ($LASTEXITCODE -ne 0) {
        podman machine start
        if ($LASTEXITCODE -ne 0) {
            throw "Unable to start Podman Machine."
        }
    }

    $Running = podman ps --format '{{.Names}}'
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to inspect containers."
    }
    if ($Running -contains $Container) {
        throw "Demo is already running. Stop it before starting a new session."
    }
    Assert-DashboardPortFree

    podman image exists $ImageId
    if ($LASTEXITCODE -eq 1) {
        try {
            $Hash = Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $Archive -Algorithm SHA256
        } catch {
            throw "Could not checksum the demo image archive: $($_.Exception.Message)"
        }
        if ($Hash.Hash -ne $ArchiveSha256) {
            throw "The image archive is damaged (SHA-256 mismatch)."
        }

        Write-Host "Loading demo image $Image. This happens only once..."
        podman load -i $Archive
        if ($LASTEXITCODE -ne 0) {
            throw "Image load failed."
        }
        podman image exists $ImageId
        if ($LASTEXITCODE -ne 0) {
            throw "The archive did not contain the expected image."
        }
    } elseif ($LASTEXITCODE -ne 0) {
        throw "Unable to inspect image store."
    }

    Add-Type -AssemblyName System.Net.Http
    $Handler = [Net.Http.HttpClientHandler]::new()
    $Handler.AllowAutoRedirect = $false
    $Handler.UseProxy = $false
    $Handler.UseCookies = $false
    $Client = [Net.Http.HttpClient]::new($Handler)
    $Client.Timeout = [TimeSpan]::FromSeconds(2)
    $Client.MaxResponseContentBufferSize = 65536

    podman container exists $Container
    $Exists = $LASTEXITCODE
    if ($Exists -eq 0) {
        $Actual = podman container inspect --format '{{.Image}}' $Container
        if ($LASTEXITCODE -ne 0 -or ($Actual -replace '^sha256:', '') -ne $ImageId) {
            throw "Could not verify the image of $Container. It was left untouched."
        }
        $Id = podman container inspect --format '{{.Id}}' $Container
        if ($LASTEXITCODE -ne 0 -or $Id -cnotmatch '\A[0-9a-f]{64}\z') {
            throw "Could not identify the existing demo container."
        }
        Assert-DashboardPortFree
        podman start $Id | Out-Host
    } elseif ($Exists -eq 1) {
        Assert-DashboardPortFree
        $Id = podman run -d --name $Container --pull=never --stop-timeout 60 `
            -p 127.0.0.1:1880:8000 $ImageId
    } else {
        throw "Unable to inspect demo container."
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Container startup failed. Check the Podman error above."
    }
    $Owned = $true
    $Generation = podman container inspect --format '{{.State.StartedAt}}' $Id
    if ($LASTEXITCODE -ne 0 -or -not $Generation) {
        throw "Could not verify the demo startup generation."
    }

    Write-Host "Waiting for demo services..."
    # The bundled command already waits up to 180 seconds.
    $Report = podman exec $Id demo ready
    $ReadyExit = $LASTEXITCODE
    $Report | Out-Host
    $Runs = @($Report | Select-String -CaseSensitive -Pattern '^Run\s*:\s*(run-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\s*$')
    if ($ReadyExit -ne 0 -or $Report -cnotcontains "READY" -or $Runs.Count -ne 1) {
        throw "Container-side demo readiness or Run ID verification failed."
    }
    $RunId = $Runs[0].Matches[0].Groups[1].Value

    $Deadline = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $Response = $null
        try {
            $Response = $Client.GetAsync("${Dashboard}api/status").GetAwaiter().GetResult()
        } catch [Net.Http.HttpRequestException], [Threading.Tasks.TaskCanceledException] {
            # The Windows forwarder can take a moment to start listening.
        }
        if ($null -ne $Response) {
            try {
                $Code = [int]$Response.StatusCode
                if ($Code -eq 200) {
                    if ($Response.Content.Headers.ContentType.MediaType -ne "application/json") {
                        throw "Windows Dashboard returned an unexpected content type."
                    }
                    try {
                        $Body = $Response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                        if (-not $Body.TrimStart().StartsWith("{")) { throw "Expected a JSON object." }
                        $Status = ConvertFrom-Json -InputObject $Body
                    } catch {
                        throw "Windows Dashboard returned invalid JSON."
                    }
                    if ($Status.run_id -isnot [string] -or $Status.latest_telemetry.run_id -isnot [string] -or
                        $Status.run_id -cne $RunId -or $Status.latest_telemetry.run_id -cne $RunId -or
                        $Status.active_path -cnotin @("A", "B")) {
                        throw "Windows Dashboard did not return the ready container's Run ID and active path."
                    }
                    break
                }
                if ($Code -ne 503) {
                    throw "Windows Dashboard returned unexpected HTTP $Code."
                }
            } finally {
                $Response.Dispose()
            }
        }
        if ($Deadline.Elapsed.TotalSeconds -ge 15) {
            throw "Timed out waiting for the Windows Dashboard at ${Dashboard}api/status."
        }
        Start-Sleep -Milliseconds 500
    }

    Write-Host "`nDemo ready." -ForegroundColor Green
    Write-Host "Dashboard: $Dashboard (verified Run ID: $RunId)"
    Write-Host "Press Ctrl+C to stop the demo."
    Start-Process $Dashboard -ErrorAction Continue

    $Stopping = $null
    while ($true) {
        Start-Sleep -Seconds 2
        $State = podman container inspect --format '{{.State.Status}}|{{.State.StartedAt}}|{{.State.ExitCode}}|{{.State.OOMKilled}}' $Id
        if ($LASTEXITCODE -ne 0) {
            throw "Cannot inspect the demo container."
        }
        if ($State -clike "running|$Generation|*") { continue }
        if ($State -ceq "exited|$Generation|0|false" -or $State -ceq "stopped|$Generation|0|false") { break }
        if ($State -clike "stopping|$Generation|*") {
            if ($null -eq $Stopping) { $Stopping = [Diagnostics.Stopwatch]::StartNew() }
            if ($Stopping.Elapsed.TotalSeconds -lt 65) { continue }
        }
        throw "Demo container stopped unexpectedly or was restarted ($State). See: podman logs $Container"
    }
} catch {
    $Failed = $true
    [Console]::Error.WriteLine("Demo startup or lifecycle failed: $($_.Exception.Message)")
} finally {
    try {
        if ($Owned) {
            $Current = podman container inspect --format '{{.State.Status}}|{{.State.StartedAt}}' $Id
            if ($LASTEXITCODE -ne 0) {
                throw "Cannot verify the owned demo container for cleanup."
            }
            if ($Current -ceq "running|$Generation" -or (-not $Generation -and $Current -clike "running|*")) {
                podman stop --time 60 $Id | Out-Host
                if ($LASTEXITCODE -ne 0) {
                    throw "Container shutdown failed."
                }
            }
        }
    } catch {
        $Failed = $true
        [Console]::Error.WriteLine($_.Exception.Message)
    } finally {
        if ($null -ne $Client) { $Client.Dispose() }
        if ($Locked) { $Lock.ReleaseMutex() }
        if ($null -ne $Lock) { $Lock.Dispose() }
    }
}
if ($Failed) { exit 1 }
exit 0
