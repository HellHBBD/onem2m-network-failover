# oneM2M Network Failover Demo v5.1

Deployment package 5.1 with the application image of version 5. The image is the same as in package 5; the scripts are newer.

Two simulated network paths, A and B, monitored through a real Eclipse OM2M 1.4.1 CSE. When the active path stays abnormal and the other one is usable, the Controller switches to it, **in either direction**. A recovered path never causes a switch back by itself.

Tested on Linux x86-64 with rootless Podman and with Docker Engine, and on Windows 10 with Podman and WSL 2. **Docker Desktop on Windows has not been tested.** Version 3 remains the fallback. Version 5 uses its own container, `om2m-demo-v5`, and only one demo can run at a time because they share port 1880.

Compared with version 3, the presentation below is the same. The Device refuses malformed and incomplete HTTP requests, the CSE no longer shows the identity of the Device or Controller to readers, and `fault` and `recover` no longer report the FAILED result of an earlier command as their own.

## Check the files

Extract the ZIP and enter `om2m-failover-demo-v5.1`.

- Linux: `sha256sum --strict -c SHA256SUMS`. If the scripts are not executable, run `chmod +x linux/*.sh`.
- Windows: `start.ps1` checks the image archive before loading it.

The scripts can reuse the locally loaded image without pulling it; the Dashboard uses loopback. No command asks for or prints a token.

## Windows (PowerShell)

You need Podman with an initialised Podman Machine; these scripts do not support Docker. Verify the ZIP digest before unblocking a downloaded copy if needed, and follow your local PowerShell policy.

```powershell
cd .\windows
```

**Window 1:** `.\start.ps1`. Wait for `Demo ready.`; the launcher checks the Windows Dashboard at <http://127.0.0.1:1880/> and verifies that it shows the current container's Run ID before opening it.

**Window 2:** the commands in the next table. `.\monitor.ps1` shows live telemetry and events in a third window. To shut down, use `.\stop.ps1`.

## Linux

You need Podman or Docker Engine, and Bash, curl, jq, flock, timeout and sha256sum. **Terminal 1:** `./linux/start.sh`; wait for `Demo ready.`. Ctrl+C stops the demo. **Terminal 2:** the commands below.

The scripts use Podman. To use Docker Engine instead, run this first in **every** terminal; your account must be allowed to use Docker:

```bash
export OM2M_DEMO_ENGINE=docker
```

## Presentation

| Step | Windows | Linux | Expected |
|---|---|---|---|
| New run | `.\reset.ps1` | `./linux/reset.sh` | Path A, IDLE |
| Show the CSE resources | `.\resources.ps1` | `./linux/resources.sh` | 2 AE, 6 CNT, 3 SUB, 6 ACP |
| Break both paths | `.\fault.ps1 ALL` | `./linux/fault.sh ALL` | Path A, BLOCKED, no command |
| Repair B | `.\recover.ps1 B` | `./linux/recover.sh B` | switches A -> B, SUCCESS |
| Prove it | `.\evidence.ps1` | `./linux/evidence.sh` | A -> B, CONSISTENT |
| Repair A | `.\recover.ps1 A` | `./linux/recover.sh A` | stays on B |
| Break B | `.\fault.ps1 B` | `./linux/fault.sh B` | switches B -> A, SUCCESS |
| Prove it | `.\evidence.ps1` | `./linux/evidence.sh` | B -> A, CONSISTENT, 2 commands |
| Repair B | `.\recover.ps1 B` | `./linux/recover.sh B` | stays on A |

`status` shows the current state at any time. `fault` and `recover` take `A`, `B` or `ALL` in upper or lower case, and return when the system has reacted. Neither starts a new run; only `reset` and a restart do.

| Exit code of a demo command | Meaning |
|---|---|
| 0 | Done. For `evidence`: Command, State and ACK agree. |
| 1 | Not possible, for example the demo is not ready. |
| 2 | Wrong or missing argument. |
| 3 | The expected result was not reached, or there is no confirmed command. |

After BLOCKED ends, the Dashboard shows the result of the latest command again, for example SUCCESS.

## If something fails

- Port 1880 in use: identify the listener. If it is another demo, stop that demo before retrying. The launcher leaves existing listeners alone.
- `podman logs om2m-demo-v5` (or `docker logs om2m-demo-v5`) shows the services' output.
- UNKNOWN means that a command could not be confirmed. No further switch happens in that run; use `reset`.
- `stop` stops the demo. The container and the image are kept, and every start creates a new CSE and a new run.

## Acceptance check (Linux)

With the demo stopped, `./linux/verify.sh` runs the presentation above, checks invalid arguments, repeated requests, reset and restart, and stops the demo. It prints one line per check and the directory with the evidence. The exit code is 0 only if everything passed.
