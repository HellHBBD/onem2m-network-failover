# Device Agent (owner B)

Python 3.9+ standard library only. Simulates paths A/B, executes `SWITCH_PATH`, and publishes
telemetry, state and ACK through the CSE. Contract references: [CONTRACT §3, §4.4, §6, §7, §8](../docs/development/CONTRACT.md).

| Module | Responsibility |
|---|---|
| `simulator.py` | A/B quality and the ten §6 scenarios. Fault onset sets `FAULT_INJECTED` on the first affected sample. |
| `agent.py` | Lifecycle barrier (paused → prepare → resume, generation checks, peer probe, 5 s handover), telemetry ticks, command validation, dedup, state-then-ACK order, `ACK_DROP` and `EXECUTION_FAIL`. |
| `server.py` | `/healthz`, `/notify/commands`, `/internal/run/{prepare,resume,pause}`, `/internal/test/scenario`, plus background loops. |
| `notifications.py` | Tells a verification request apart from an event. The body is never used as control data. |
| `measurements.py` | `runtime/measurements/device.jsonl` (append, flush per line). |
| `config.py` | Settings and environment rules from [security-config.md](../docs/development/security-config.md). |

## Status

- Runs against the in-memory fake CSE in `tests/unit/device/fakes.py`. Not yet integrated with a real CSE.
- `python -m device_agent` needs A's `om2m.client` ([python-api.md](../docs/development/contracts/python-api.md)) and a verified `cse_base_url`. Until both exist it exits with a clear error.
- **Pending platform verification (A + B):**
  - the `m2m:sgn` shape (`vrq` / `m2m:vrq`, how `nev` / `rep` reference the CIN);
  - `list_cins` ordering and paging on the selected OM2M build.

## Tests

Run in a Python environment with [requirements-dev.txt](../requirements-dev.txt) installed, for example the git-ignored `.venv`:

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-dev.txt   # once
.venv/Scripts/python -m unittest discover -s tests/unit -t .
```
