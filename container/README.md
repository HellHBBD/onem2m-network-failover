# Classroom demo image

One `linux/amd64` image with the official OM2M 1.4.1, the Device Agent, Node-RED and the Dashboard, for classroom failover demonstrations. **It is not for experiment data:** it runs with `TEST_MODE=true` and creates a clean CSE on each start.

Tested with rootless Podman on Linux. The project owner confirmed normal operation of version 3 on a Windows 10 laptop with WSL 2 and Podman; no automated acceptance run was recorded there. **Version 4, the current candidate, has not been run on Windows.** **Not tested with Docker.** Version 4 behaves like version 3 and adds stricter request checks and separate AE-IDs; see [Demo v3](../docs/development/demo-v3.md).

## Release scripts

The ZIP and the image archive are too large for Git and are handed over by the team directly. There is no GitHub Release. Check the file you received against these SHA-256 values:

| File | SHA-256 |
|---|---|
| `om2m-failover-demo-v4.zip` | `f05d1f2f47fed792a35112d8cfd2cbc9d0e847da82dbb6ff1c181f5b8d404e38` |
| `om2m-failover-demo-v4-amd64.tar.gz` (inside the ZIP) | `190bc94dbe69baa249ee9ee49352d8d079d3deca0cbd3c253191ec5c93b2ef72` |

The files in `release/` are byte-identical to those in this ZIP. Version 3 stays available as the fallback: `om2m-failover-demo-v3.zip`, SHA-256 `c31fcfdd5ecae67ba1df693d3568089cf4ddb3d5ca0bba5ba90090c4290a7f2f`; its scripts are in Git at `629a869`. The scripts accept only the image with the ID in `release/VERSION`; for an image that you build yourself, use the commands under [Run](#run-powershell).

The distribution README, `VERSION`, and the canonical Linux and Windows scripts are in [release/](release/README.md). Export them with the image archive into the `om2m-failover-demo-v4/` ZIP layout: archive, README, `VERSION` and `SHA256SUMS` at the top, `linux/*.sh` and `windows/*.ps1` below. `SHA256SUMS` covers every other file, relative to that directory. Store the already compressed image without ZIP recompression, and test checksums and executable modes from a separate extraction. Do not put the image or the generated manifest in the source tree. Keep the Windows scripts ASCII with CRLF line ends, because Windows PowerShell 5.1 reads files without a BOM in the local code page.

To exercise the sources before packaging, set `OM2M_DEMO_RELEASE_ROOT` to the absolute directory containing the image archive. Without that development override, `start.sh` looks one level above its own directory. Image releases must update the pinned tag, archive digest and image ID in `start.sh` and the image ID in `stop.sh`, and the same values in `windows/start.ps1` and `VERSION`, together.

**Provenance of version 4:** image ID `b470a53c187d33640641ad75edbcd06121d0c8f31e6618051a8d9637b4621d67`, built on 2026-12-31. All 51 application files in the image (`/app`) are byte-identical to commit `b453018fd47cf663fe4ed13b85e84d8180453acd`. The image was built just before that commit was made, from the same content, so it carries no commit label. Later commits that change only documentation or evidence do not affect it.

### Check version 4 on Windows

Stop version 3 first (`podman stop om2m-demo-v3`); its container and image stay. In PowerShell, in the folder with the ZIP:

```powershell
(Get-FileHash .\om2m-failover-demo-v4.zip -Algorithm SHA256).Hash -eq "f05d1f2f47fed792a35112d8cfd2cbc9d0e847da82dbb6ff1c181f5b8d404e38"
Unblock-File .\om2m-failover-demo-v4.zip
Expand-Archive .\om2m-failover-demo-v4.zip -DestinationPath .
cd .\om2m-failover-demo-v4\windows
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\start.ps1
```

The first line must print `True`. After `Demo ready.`, run these in a second PowerShell in the same folder, after the same `Set-ExecutionPolicy`:

| Command | Expected | `$LASTEXITCODE` |
|---|---|---|
| `.\status.ps1` | Path A active, IDLE | 0 |
| `.\resources.ps1` | 2 AE, 6 CNT, 3 SUB, 6 ACP | 0 |
| `.\fault.ps1 ALL` | Path A, BLOCKED, no command | 0 |
| `.\evidence.ps1` | no confirmed command | 3 |
| `.\recover.ps1 B`, then `.\evidence.ps1` | A -> B, SUCCESS; CONSISTENT | 0 |
| `.\recover.ps1 A` | stays on B | 0 |
| `.\fault.ps1 B`, then `.\evidence.ps1` | B -> A, SUCCESS; CONSISTENT | 0 |
| `.\recover.ps1 B` | stays on A | 0 |
| `.\reset.ps1` | Path A, IDLE, new run ID | 0 |

Check that the Dashboard shows the same path and result, press Ctrl+C in the first window, and start once more with `.\start.ps1`. Note the Windows, PowerShell (`$PSVersionTable`) and Podman (`podman version`) versions with the result. If anything fails, run `.\stop.ps1` and use version 3.

## Before the class (Windows)

Install one of the two tools. Both offer a per-user install that needs no administrator rights, but **both need WSL 2**, and installing or first enabling WSL needs an administrator once. Ask for that in advance if `wsl --version` fails on the PC. Hardware virtualization must be enabled.

| | Podman | Docker Desktop |
|---|---|---|
| Per-user install | MSI from the [Podman releases](https://github.com/podman-container-tools/podman/releases), user scope (default) | `"Docker Desktop Installer.exe" install --user` |
| WSL | 2.5.1 or later | 2.1.5 or later |
| First run | `podman machine init` downloads a machine image, then `podman machine start` | Start Docker Desktop and accept its terms |
| Notes | | Check that Docker's license terms allow your use |

These requirements come from the [Podman](https://github.com/podman-container-tools/podman/blob/main/docs/tutorials/podman-for-windows.md) and [Docker](https://docs.docker.com/desktop/setup/install/windows-install/) installation pages.

While a network is available: install the tool, finish its first run, and copy `om2m-failover-demo-v4-amd64.tar.gz` to the PC. After the image is loaded, the demo needs no network.

## Run (PowerShell)

Start in the folder that holds the archive. With Podman, run `podman machine start` first after a reboot. With Docker, start Docker Desktop.

| Step | Podman | Docker |
|---|---|---|
| Check the file | `Get-FileHash om2m-failover-demo-v4-amd64.tar.gz` | same |
| Load (once) | `podman load -i om2m-failover-demo-v4-amd64.tar.gz` | `docker load -i om2m-failover-demo-v4-amd64.tar.gz` |
| Start | `podman run -d --name om2m-demo-v4 --pull=never --stop-timeout 60 -p 127.0.0.1:1880:8000 localhost/om2m-failover-demo:4` | `docker run -d --name om2m-demo-v4 --pull=never --stop-timeout 60 -p 127.0.0.1:1880:8000 localhost/om2m-failover-demo:4` |
| Wait until ready | `podman exec om2m-demo-v4 demo ready` | `docker exec om2m-demo-v4 demo ready` |
| Break or repair a path (`A`, `B` or `ALL`) | `podman exec om2m-demo-v4 demo fault A`, `… demo recover A` | `docker exec om2m-demo-v4 demo fault A`, `… demo recover A` |
| Resource tree, command evidence | `podman exec om2m-demo-v4 demo resources`, `… demo evidence` | `docker exec om2m-demo-v4 demo resources`, `… demo evidence` |
| Reset for another run | `podman exec om2m-demo-v4 demo reset` | `docker exec om2m-demo-v4 demo reset` |
| Stop and remove | `podman stop om2m-demo-v4; podman rm om2m-demo-v4` | `docker stop om2m-demo-v4; docker rm om2m-demo-v4` |
| Logs, if something fails | `podman logs om2m-demo-v4` | `docker logs om2m-demo-v4` |

Open <http://127.0.0.1:1880/> after `ready`. The page updates by itself. `fault A` degrades path A; within a few seconds the page shows path B and `SUCCESS`. `fault B` then switches back to A if A was repaired. `reset` returns to path A under a new run ID.

- Always keep `127.0.0.1:` in `-p`. Without it, other computers can open the Dashboard.
- If port 1880 is in use, change only the first `1880`, for example `-p 127.0.0.1:18880:8000`.
- Publish no other port.
- Every container start creates new identities, tokens and an empty CSE. No command asks for or prints a token.
- To show Polling instead of Notification, add `-e TELEMETRY_ACQUISITION_MODE=polling` to the start command.

## How it works

`demo serve` runs `nf.py env`, `prepare-cse` and `start`. The CSE, Device API and Controller listen on loopback inside the container, as the contract requires. A forwarder in [demo.py](demo.py) listens on port 8000 and passes on only `GET` requests for the Dashboard's files and its three `/api/` reads, with a `127.0.0.1` or `localhost` Host header. The CSE callbacks, lifecycle API, Test API and `/healthz` share the Controller's port and are not reachable through it. `fault`, `recover` and `reset` call the Test API from inside the container; `resources` and `evidence` only read the CSE.

## Build

From the repository root, on a machine with network access (`docker` works in place of `podman` as far as the files are concerned, but has not been tried):

```bash
podman build --platform linux/amd64 -t localhost/om2m-failover-demo:4 -f Containerfile .
podman save localhost/om2m-failover-demo:4 | gzip -n > ../om2m-failover-demo-v4-amd64.tar.gz
sha256sum ../om2m-failover-demo-v4-amd64.tar.gz
```

`podman save` writes a docker-archive by default, which both tools load. The base images are pinned by digest and the OM2M zip by SHA-256. Node-RED is pinned to 5.0.12; its own dependencies are resolved at build time. Versions 3 and 4 were built with the cached layers of version 2, so its Node-RED, OM2M, Java and Python layers are identical; a build with `--no-cache` may resolve newer Node-RED dependencies.
