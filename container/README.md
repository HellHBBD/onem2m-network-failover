# Classroom demo image

One `linux/amd64` image with the official OM2M 1.4.1, the Device Agent, Node-RED and the Dashboard, for classroom failover demonstrations. **It is not for experiment data:** it runs with `TEST_MODE=true` and creates a clean CSE on each start.

| Host and engine | Status of the version 5 image, 2026-12-31 |
|---|---|
| Linux x86-64, rootless Podman 6.2.1 | Verified: `linux/verify.sh` 15/15 from an empty image store |
| Linux x86-64, Docker Engine 29.10.2 | Verified: the same 15/15, with the containerd and with the classic image store; see [Docker](#docker) for the test conditions |
| Windows 10 22H2, WSL 2, Podman 6.2.1 | Verified with PowerShell 5.1 and 7.7.1; Ctrl+C still needs a check by hand |
| Windows, Docker Desktop | **Not tested** |

Windows runs the same Linux container. The services themselves and the experiment tools are not supported on Windows without it. See [Demo v3](../docs/development/demo-v3.md) for the changes per version and the test records.

## Release scripts

The ZIP and the image archive are too large for Git and are handed over by the team directly. There is no GitHub Release. Check the file you received against these SHA-256 values:

| File | SHA-256 |
|---|---|
| `om2m-failover-demo-v5.1.zip` | `e3436c25dc713c17a290f092a5e14564b0e964491e3c409912fe1ff0e2b5f9b7` |
| `om2m-failover-demo-v5-amd64.tar.gz` (inside the ZIP) | `4b13aa347822f19f24934724b9ff3ef253e2567352422800ece434b6b98dd8ba` |

**Package 5.1 contains the unchanged image of version 5** and its unchanged archive; only the scripts and their documentation are newer. For an image you build yourself, use the engine commands under [Run](#run), because the scripts accept only the release image.

Earlier packages are kept: `om2m-failover-demo-v5.zip` (SHA-256 `9645dbe462b3d8f0d6d60787ac476ccde515f9ae67f5f85e1a27cc868869265e`, scripts at `5fb2cc7`), version 4 (`f05d1f2f47fed792a35112d8cfd2cbc9d0e847da82dbb6ff1c181f5b8d404e38`, `9e61bae`) and version 3 (`c31fcfdd5ecae67ba1df693d3568089cf4ddb3d5ca0bba5ba90090c4290a7f2f`, `629a869`), which remains the fallback. Do not use the Windows launcher of the original v5 package: it can report `Demo ready.` while another program holds port 1880.

The distribution README, `VERSION`, and the canonical Linux and Windows scripts are in [release/](release/README.md). Export them with the image archive into the `om2m-failover-demo-v5.1/` ZIP layout: archive, README, `VERSION` and `SHA256SUMS` at the top, `linux/*.sh` and `windows/*.ps1` below. `SHA256SUMS` covers every other file, relative to that directory. Store the already compressed image without ZIP recompression, and test checksums and executable modes from a separate extraction. Do not put the image or the generated manifest in the source tree. Keep the Windows scripts ASCII with CRLF line ends, because Windows PowerShell 5.1 reads files without a BOM in the local code page.

To exercise the sources before packaging, set `OM2M_DEMO_RELEASE_ROOT` to the absolute directory containing the image archive. Without that development override, `start.sh` looks one level above its own directory. Image releases must update the tag and image ID in `linux/engine.sh`, the archive digest and image fingerprint in `linux/start.sh`, and the same values in `windows/start.ps1` and `VERSION`, together.

**Provenance**

| Version | Image ID | Source commit |
|---|---|---|
| 5 | `bef7f9c3b3dbf088cd3c14523dc7b5b86314f06dc2d5f4d91d46c7334b31df20` | `e20aa041239d0d70f3d05219553a5d700e1de236`; built from a clean clone of it |
| 4 | `b470a53c187d33640641ad75edbcd06121d0c8f31e6618051a8d9637b4621d67` | `b453018fd47cf663fe4ed13b85e84d8180453acd`; built just before the commit, from the same content. Its version label still says 3. |

All 51 application files (`/app`) in each image are byte-identical to its commit. Later commits that change only documentation, release scripts or evidence do not affect the image.

### Check version 5 on Windows

If another version is running, stop it first, for example with `podman stop om2m-demo-v3`; its container and image stay. In PowerShell, in the folder with the ZIP:

```powershell
(Get-FileHash .\om2m-failover-demo-v5.1.zip -Algorithm SHA256).Hash -eq "e3436c25dc713c17a290f092a5e14564b0e964491e3c409912fe1ff0e2b5f9b7"
Unblock-File .\om2m-failover-demo-v5.1.zip
Expand-Archive .\om2m-failover-demo-v5.1.zip -DestinationPath .
cd .\om2m-failover-demo-v5.1\windows
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\start.ps1
```

The first line must print `True`; otherwise stop. After `Demo ready.`, run these in a second PowerShell in the same folder, after the same `Set-ExecutionPolicy`:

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

The launcher rejects an occupied Windows port and verifies that the host Dashboard API and the container report the same Run ID. Check that the Dashboard shows the same path and result. `.\stop.ps1` from the second window is the verified shutdown path. To check Ctrl+C in person, press it in the starter window and confirm `podman ps --filter name=om2m-demo-v5` has no v5 row, using `.\stop.ps1` if necessary. Restart with `.\start.ps1`.

## Before the class (Windows)

Use Podman: it is the tested way on Windows, and the Windows scripts always use it. Docker Desktop is untested; install it only on a system that meets its current requirements. Windows 10 Home 22H2 is past standard servicing; do not assume it is eligible for current Docker Desktop releases based on the build number alone. On Windows, both WSL2 backends need hardware virtualization; first enabling WSL may require an administrator.

| | Podman | Docker Desktop (untested) |
|---|---|---|
| Per-user install | MSI from the [Podman releases](https://github.com/podman-container-tools/podman/releases), user scope (default) | `"Docker Desktop Installer.exe" install --user` |
| WSL | 2.5.1 or later | 2.1.5 or later |
| First run | `podman machine init` downloads a machine image, then `podman machine start` | Start Docker Desktop and accept its terms |
| Notes | | Check that Docker's license terms allow your use |

These requirements come from the [Podman](https://github.com/podman-container-tools/podman/blob/main/docs/tutorials/podman-for-windows.md) and [Docker](https://docs.docker.com/desktop/setup/install/windows-install/) installation pages.

While a network is available, install the engine, finish its first run, and copy the ZIP to the PC. Startup pulls nothing from a registry, and the Dashboard uses loopback. On Linux, the archive was loaded and the demo run with Docker in a network namespace without any outside connection. On Windows, a disconnected host was not tested.

## Run

The release scripts do all of this. The commands below work without them, also for an image that you built yourself. Start in the folder that holds the archive. On Windows, run `podman machine start` first after a reboot. With Docker on Linux, write `docker` instead of `podman`.

| Step | Command |
|---|---|
| Check the file | Linux: `sha256sum om2m-failover-demo-v5-amd64.tar.gz`; Windows: `Get-FileHash om2m-failover-demo-v5-amd64.tar.gz` |
| Load (once) | `podman load -i om2m-failover-demo-v5-amd64.tar.gz` |
| Start | `podman run -d --name om2m-demo-v5 --pull=never --stop-timeout 60 -p 127.0.0.1:1880:8000 localhost/om2m-failover-demo:5` |
| Wait until ready | `podman exec om2m-demo-v5 demo ready` |
| Operate and inspect | `podman exec om2m-demo-v5 demo COMMAND`, where `COMMAND` is `status`, `resources`, `fault A`, `recover A`, `evidence` or `reset` |
| Stop and retain | `podman stop -t 60 om2m-demo-v5` |
| Logs, if something fails | `podman logs om2m-demo-v5` |

Open <http://127.0.0.1:1880/> after `ready`. The page updates by itself. `fault A` degrades path A; within a few seconds the page shows path B and `SUCCESS`. `fault B` then switches back to A if A was repaired. `reset` returns to path A under a new run ID.

- Always keep `127.0.0.1:` in `-p`. Without it, other computers can open the Dashboard.
- If port 1880 is in use, change only the first `1880`, for example `-p 127.0.0.1:18880:8000`.
- Publish no other port.
- Every container start creates new identities, tokens and an empty CSE. No command asks for or prints a token.
- To show Polling instead of Notification, add `-e TELEMETRY_ACQUISITION_MODE=polling` to the start command.

### Docker

On Linux, the scripts use Docker Engine when `OM2M_DEMO_ENGINE=docker` is set, and Podman otherwise. Set it in every terminal:

```bash
export OM2M_DEMO_ENGINE=docker
./linux/start.sh
```

- You need a local Docker Engine that your account may use. Docker Desktop is not needed.
- The scripts never change the engine by themselves. They refuse a remote Docker endpoint and a `docker` command that is connected to Podman.
- The image ID depends on Docker's image store: `bef7f9c3b3db…` with the classic store, as in Podman, and `10d0cd2636a2…` with the containerd store. `start.sh` therefore compares the layers, platform, user and command of the image.
- A container of one engine is not visible to the other. Both use port 1880, so only one demo can run.

**Test conditions:** Docker Engine 29.10.2 ran as an ordinary user's process in private user, network and process namespaces, with its default bridge network, not as the system service `docker.service`. "Host" in these tests is that namespace. The system service, rootless Docker with RootlessKit and other Docker versions were not tested.

**Windows with Docker Desktop is untested**, and `windows/*.ps1` do not support it. For a trial, use the commands above with `docker`. First check the server that `docker version` shows: with Podman installed, `docker` can be connected to Podman.

## How it works

`demo serve` runs `nf.py env`, `prepare-cse` and `start`. The CSE, Device API and Controller listen on loopback inside the container, as the contract requires. A forwarder in [demo.py](demo.py) listens on port 8000 and passes on only `GET` requests for the Dashboard's files and its three `/api/` reads, with a `127.0.0.1` or `localhost` Host header. The CSE callbacks, lifecycle API, Test API and `/healthz` share the Controller's port and are not reachable through it. `fault`, `recover` and `reset` call the Test API from inside the container; `resources` and `evidence` only read the CSE.

## Build

From the repository root, on a machine with network access:

```bash
podman build --platform linux/amd64 -t localhost/om2m-failover-demo:5 -f Containerfile .
podman save localhost/om2m-failover-demo:5 | gzip -n > ../om2m-failover-demo-v5-amd64.tar.gz
sha256sum ../om2m-failover-demo-v5-amd64.tar.gz
```

The base images are pinned by digest and the OM2M zip by SHA-256. Node-RED is pinned to 5.0.12; its own dependencies are resolved at build time. Versions 3 to 5 were built with the cached layers of version 2, so its Node-RED, OM2M, Java and Python layers are identical; a build with `--no-cache` may resolve newer Node-RED dependencies.

With Docker, use `docker build` with the same options. **It needs BuildKit, that is, the `buildx` plugin.** Without the plugin, Docker 29.10.2 used its legacy builder, which does not run the script in the OM2M `RUN` step, and the build stopped with `COPY failed: stat opt/in-cse`. The BuildKit inside the same engine built the image from `e20aa04`, called through the Engine API because the plugin was not installed; the result had the same application files and passed the presentation sequence. The `docker build` command with the plugin was not run. An image that you build has another ID than the release image, which says nothing about its function.
