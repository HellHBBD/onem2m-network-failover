# Controller AE (owner B)

Node-RED hosts the HTTP endpoints. All decision logic lives in plain CommonJS modules under `lib/`, so it can be unit-tested without Node-RED. [flows.json](flows.json) only routes each endpoint to `createApi().handle()`.

| Module | Responsibility |
|---|---|
| `lib/detector.js` | §4.1–4.2: freshness, dedup, ordering and gaps, three consecutive abnormal A samples, `FAULT_DETECTED` transitions. |
| `lib/reconciler.js` | §9: ACK + State evidence, the 5 s monotonic deadline, late results, conflicts and revocation. |
| `lib/core.js` | §8 coordinator (start, test reset, pause, peer probe); the shared telemetry pipeline for Notification and Polling; §4.3 decisions (IDLE, BLOCKED, PENDING); command issue; post-timeout reconciliation rounds; Dashboard snapshot. |
| `lib/api.js` | Dashboard API, Test API (OpenAPI validation order), internal lifecycle API and notification callbacks. |
| `lib/events.js` | §5 event projection and telemetry history. |
| `lib/device-client.js` | HTTP client for the Device's internal interface. Timeouts: 1 s for probes, 5 s otherwise. |
| `lib/config.js` | Settings and environment rules, including `TELEMETRY_ACQUISITION_MODE`. |
| `settings.js` | Node-RED settings. Binds `bind_host`, keeps the editor off unless `NODE_RED_EDITOR=true`, and serves `dashboard/` at `/`. |

## Run

```bash
INTERNAL_TOKEN=... TEST_MODE=false node-red --settings controller/settings.js
```

## Status

- **CSE port not implemented yet.** `lib/runtime.js` uses `unconfiguredCse()`, so `/internal/run/start` returns `503 DEPENDENCY_UNAVAILABLE`. The OM2M HTTP binding (`createCin`, `getLatest`, `listCins`, and optionally `retrieveCin` for verified CIN lookup by reference) will follow A's [platform preflight](../docs/development/platform-preflight.md) results.
- **Alarm and audit projection.** Records appear in `/api/events` as soon as the Controller creates them, even if the CSE write fails (the failure is logged). The team still needs to confirm that this matches the contract's "已接納".

## Tests

```bash
node --test tests/unit/controller/detector.test.js tests/unit/controller/reconciler.test.js \
  tests/unit/controller/core.test.js tests/unit/controller/api.test.js
```

`tests/unit/device/test_controller_schemas.py` also validates the Controller's real outputs against the JSON Schemas.
