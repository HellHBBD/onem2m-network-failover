# Classroom demo image

One `linux/amd64` image with the official OM2M 1.4.1, the Device Agent, Node-RED and the Dashboard, for showing the Dashboard and one failover. **It is not for experiment data:** it runs with `TEST_MODE=true`, keeps nothing and was not part of acceptance.

Tested with rootless Podman on Linux only. **Not tested on Windows, and not tested with Docker.**

## Before the class (Windows 11)

Install one of the two tools. Both offer a per-user install that needs no administrator rights, but **both need WSL 2**, and installing or first enabling WSL needs an administrator once. Ask for that in advance if `wsl --version` fails on the PC. Hardware virtualization must be enabled.

| | Podman | Docker Desktop |
|---|---|---|
| Per-user install | MSI from the [Podman releases](https://github.com/podman-container-tools/podman/releases), user scope (default) | `"Docker Desktop Installer.exe" install --user` |
| WSL | 2.5.1 or later | 2.1.5 or later |
| First run | `podman machine init` downloads a machine image, then `podman machine start` | Start Docker Desktop and accept its terms |
| Notes | | Check that Docker's license terms allow your use |

These requirements come from the [Podman](https://github.com/podman-container-tools/podman/blob/main/docs/tutorials/podman-for-windows.md) and [Docker](https://docs.docker.com/desktop/setup/install/windows-install/) installation pages.

While a network is available: install the tool, finish its first run, and copy `om2m-failover-demo-amd64.tar.gz` to the PC. After the image is loaded, the demo needs no network.

## Run (PowerShell)

Start in the folder that holds the archive. With Podman, run `podman machine start` first after a reboot. With Docker, start Docker Desktop.

| Step | Podman | Docker |
|---|---|---|
| Check the file | `Get-FileHash om2m-failover-demo-amd64.tar.gz` | same |
| Load (once) | `podman load -i om2m-failover-demo-amd64.tar.gz` | `docker load -i om2m-failover-demo-amd64.tar.gz` |
| Start | `podman run -d --name om2m-demo --pull=never --stop-timeout 60 -p 127.0.0.1:1880:8000 localhost/om2m-failover-demo:1` | `docker run -d --name om2m-demo --pull=never --stop-timeout 60 -p 127.0.0.1:1880:8000 localhost/om2m-failover-demo:1` |
| Wait until ready | `podman exec om2m-demo demo ready` | `docker exec om2m-demo demo ready` |
| Inject the fault | `podman exec om2m-demo demo fault` | `docker exec om2m-demo demo fault` |
| Reset for another run | `podman exec om2m-demo demo reset` | `docker exec om2m-demo demo reset` |
| Stop and remove | `podman stop om2m-demo; podman rm om2m-demo` | `docker stop om2m-demo; docker rm om2m-demo` |
| Logs, if something fails | `podman logs om2m-demo` | `docker logs om2m-demo` |

Open <http://127.0.0.1:1880/> after `ready`. The page updates by itself. `fault` degrades path A; within a few seconds the page shows path B and `SUCCESS`. `reset` returns to path A under a new run ID.

- Always keep `127.0.0.1:` in `-p`. Without it, other computers can open the Dashboard.
- If port 1880 is in use, change only the first `1880`, for example `-p 127.0.0.1:18880:8000`.
- Publish no other port.
- Every container start creates new identities, tokens and an empty CSE. No command asks for or prints a token.
- To show Polling instead of Notification, add `-e TELEMETRY_ACQUISITION_MODE=polling` to the start command.

## How it works

`demo serve` runs `nf.py env`, `prepare-cse` and `start`. The CSE, Device API and Controller listen on loopback inside the container, as the contract requires. A forwarder in [demo.py](demo.py) listens on port 8000 and passes on only `GET` requests for the Dashboard's files and its three `/api/` reads, with a `127.0.0.1` or `localhost` Host header. The CSE callbacks, lifecycle API, Test API and `/healthz` share the Controller's port and are not reachable through it. `fault` and `reset` call the Test API from inside the container.

## Build

From the repository root, on a machine with network access (`docker` works in place of `podman` as far as the files are concerned, but has not been tried):

```bash
podman build --no-cache --platform linux/amd64 -t om2m-failover-demo:1 -f Containerfile .
podman save localhost/om2m-failover-demo:1 | gzip -n > ../om2m-failover-demo-amd64.tar.gz
sha256sum ../om2m-failover-demo-amd64.tar.gz
```

`podman save` writes a docker-archive by default, which both tools load. The base images are pinned by digest and the OM2M zip by SHA-256. Node-RED is pinned to 5.0.12; its own dependencies are resolved at build time.
