$Container = "om2m-demo-v3"
$Image = "localhost/om2m-failover-demo:3"
$ImageId = "7fe5a279206d1a9d155bb18aaa9ac530985833521bdde38a5f8e313cc7eb5717"
$Archive = Join-Path (Split-Path -Parent $PSScriptRoot) "om2m-failover-demo-v3-amd64.tar.gz"
$ArchiveSha256 = "32a5cb86f385ced9f3ae22a002f8e13779ed0aca576ce9c1debb0c7c7cd89593"
$Started = $false

try {
    Write-Host "Checking Podman Machine..."

    podman info --format '{{.Host.OS}}/{{.Host.Arch}}' 2>$null

    if ($LASTEXITCODE -ne 0) {
        podman machine start
        if ($LASTEXITCODE -ne 0) {
            throw "Unable to start Podman Machine."
        }
    }

    podman image exists $ImageId

    if ($LASTEXITCODE -eq 1) {
        if ((Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash -ne $ArchiveSha256) {
            throw "The image archive is missing or damaged."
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

    $Running = podman ps --format '{{.Names}}'

    if ($LASTEXITCODE -ne 0) {
        throw "Unable to inspect containers."
    }

    if ($Running -contains $Container) {
        throw "Demo is already running. Stop it before starting a new session."
    }

    podman container exists $Container
    $Exists = $LASTEXITCODE

    if ($Exists -eq 0) {
        $Actual = podman container inspect --format '{{.Image}}' $Container

        if (($Actual -replace '^sha256:', '') -ne $ImageId) {
            throw "$Container was made from another image. It was left untouched."
        }

        podman start $Container
    } elseif ($Exists -eq 1) {
        podman run -d `
            --name $Container `
            --pull=never `
            --stop-timeout 60 `
            -p 127.0.0.1:1880:8000 `
            $ImageId
    } else {
        throw "Unable to inspect demo container."
    }

    if ($LASTEXITCODE -ne 0) {
        throw "Container startup failed. If port 1880 is in use, stop the other demo first."
    }

    $Started = $true

    Write-Host "Waiting for demo services..."

    $Ready = $false

    for ($i = 0; $i -lt 60; $i++) {
        podman exec $Container demo ready

        if ($LASTEXITCODE -eq 0) {
            $Ready = $true
            break
        }

        Start-Sleep -Seconds 1
    }

    if (-not $Ready) {
        throw "Demo readiness check failed."
    }

    Write-Host "`nDemo ready." -ForegroundColor Green
    Write-Host "Dashboard: http://127.0.0.1:1880/"
    Write-Host "Press Ctrl+C to stop the demo."

    Start-Process "http://127.0.0.1:1880/"

    while ($true) {
        Start-Sleep -Seconds 1
    }
}
finally {
    if ($Started) {
        & "$PSScriptRoot\stop.ps1"
    }
}
