# Device Agent (owner B)

Python 3.9+ standard library only. Simulates paths A/B, executes `SWITCH_PATH`, and publishes
telemetry, state and ACK through the CSE. Contract references: [CONTRACT §3, §4.4, §6, §7, §8](../docs/development/CONTRACT.md).

| Module | Responsibility |
|---|---|
| `simulator.py` | A/B quality, the ten §6 scenarios and the six path operations. Fault onset sets `FAULT_INJECTED` on the first affected sample. |
| `agent.py` | Lifecycle barrier (paused → prepare → resume, generation checks, peer probe, 5 s handover), telemetry ticks, command validation, dedup, state-then-ACK order, `ACK_DROP` and `EXECUTION_FAIL`. |
| `server.py` | `/healthz`, `/notify/commands`, `/internal/run/{prepare,resume,pause}`, `/internal/test/scenario`, plus background loops. |
| `notifications.py` | Tells a verification request apart from an event. The body is never used as control data. |
| `measurements.py` | `runtime/measurements/device.jsonl` (append, flush per line). |
| `attempts.py` | `runtime/measurements/attempts-device.jsonl`: one row per HTTP request actually sent, including probes and retries. |
| `config.py` | Settings and environment rules from [security-config.md](../docs/development/security-config.md). |

## Status

- Unit-tested against the in-memory fake CSE in `tests/unit/device/fakes.py`, and run end to end with A's client and `fake_cse.py`. Also run against a live OM2M 1.4.1; see [the platform record](../om2m/VERIFICATION.md).
- `python -m device_agent` needs A's `om2m.client` (PR #3), `OM2M_DEVICE_ORIGINATOR`, `INTERNAL_TOKEN` and a verified `cse_base_url`. It exits with a clear error if one is missing. It does not need `TEST_TOKEN`, which only the Controller checks.
- A failed Controller probe before execution pauses the Device (§8). A new operator start is then required.
- The first `prepare` of a process is recorded with scope `startup`, later ones with scope `reset`.

## Tests

Run in a Python environment with [requirements-dev.txt](../requirements-dev.txt) installed, for example the git-ignored `.venv`:

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-dev.txt   # once
.venv/Scripts/python -m unittest discover -s tests/unit -t .
```
