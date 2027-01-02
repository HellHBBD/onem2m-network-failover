$BaseUrl = "http://127.0.0.1:1880"

function Get-Quality($P) {
    if ($P.latency_ms -ge 100 -or $P.packet_loss_pct -ge 10 -or $P.status -eq "DOWN") {
        "ABNORMAL"
    } else {
        "NORMAL"
    }
}

while ($true) {
    try {
        $Status = Invoke-RestMethod `
            -Uri "$BaseUrl/api/status" -TimeoutSec 5

        $Telemetry = Invoke-RestMethod `
            -Uri "$BaseUrl/api/telemetry?limit=10" -TimeoutSec 5

        $Events = Invoke-RestMethod `
            -Uri "$BaseUrl/api/events?limit=8" -TimeoutSec 5

        Clear-Host

        Write-Host "=== oneM2M Live Failover Monitor ===" -ForegroundColor Cyan
        Write-Host ""
        Write-Host "Run ID      : $($Status.run_id)"
        Write-Host "Active Path : $($Status.active_path)"
        Write-Host "Controller  : $($Status.control_status)"
        Write-Host "Last Command: $($Status.last_command_id)"

        if ($Telemetry.run_id -ne $Status.run_id -or
            $Events.run_id -ne $Status.run_id) {
            Write-Host "Run changed. Refreshing..." -ForegroundColor Yellow
            Start-Sleep -Seconds 1
            continue
        }

        Write-Host "`n=== Recent Telemetry ===" -ForegroundColor Cyan

        $Telemetry.items |
            ForEach-Object {
                $A = $_.paths.A
                $B = $_.paths.B

                [PSCustomObject]@{
                    Seq = $_.sequence
                    Active = $_.active_path
                    A_ms = $A.latency_ms
                    A_loss = $A.packet_loss_pct
                    PathA = Get-Quality $A
                    B_ms = $B.latency_ms
                    B_loss = $B.packet_loss_pct
                    PathB = Get-Quality $B
                }
            } | Format-Table -AutoSize

        Write-Host "=== Recent Control Events ===" -ForegroundColor Cyan

        $Events.items |
            Select-Object timestamp, type, message, command_id |
            Format-List

        Write-Host "Press Ctrl+C to close monitor."
    }
    catch {
        Write-Host "Dashboard API unavailable. Retrying..." `
            -ForegroundColor Yellow
    }

    Start-Sleep -Seconds 1
}
