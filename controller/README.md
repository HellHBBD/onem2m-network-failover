# Controller AE (owner B)

Node-RED hosts the HTTP endpoints. All decision logic lives in plain CommonJS modules under `lib/`, so it can be unit-tested without Node-RED. [flows.json](flows.json) only routes each endpoint to `createApi().handle()`.

| Module | Responsibility |
|---|---|
| `lib/detector.js` | §4.1–4.2: freshness, dedup, ordering and gaps, three consecutive abnormal samples of the active path, `FAULT_DETECTED` transitions. |
| `lib/reconciler.js` | §9, one instance per command, either direction: ACK + State evidence, the 5 s monotonic deadline, late results, conflicts and revocation. |
| `lib/core.js` | §8 coordinator (start, test reset, pause, peer probe); the shared telemetry pipeline for Notification and Polling; §4.3 decisions (one unresolved command at a time, BLOCKED, retry after FAILED); command issue; evidence of earlier commands; post-timeout reconciliation rounds; Dashboard snapshot. |
| `lib/api.js` | Dashboard API, Test API (OpenAPI validation order), internal lifecycle API and notification callbacks. |
| `lib/events.js` | §5 event projection and telemetry history. |
| `lib/om2m-cse.js` | OM2M 1.4.1 HTTP binding: `createCin`, `getLatest`, `listCins`. Follows the wire behaviour A verified in `om2m/`; each call has a 5 s limit. |
| `lib/device-client.js` | HTTP client for the Device's internal interface. Timeouts: 1 s for probes, 5 s otherwise. |
| `lib/http-request.js` | One HTTP request with an overall deadline. Headers and body leave in one write, which OM2M requires. |
| `lib/journal.js` | Local records kept outside CINs (see [Local records](#local-records)). |
| `lib/raw-body.js` | Passes POST bodies to `lib/api.js` unparsed, so malformed JSON gets the contract's error in the contract's order. |
| `lib/config.js` | Settings and environment rules, including `TELEMETRY_ACQUISITION_MODE`. |
| `settings.js` | Node-RED settings. Binds `bind_host`, keeps the editor off unless `NODE_RED_EDITOR=true`, and serves `dashboard/` at `/`. |

## Run

```bash
ONEM2M_SETTINGS_FILE=... OM2M_CONTROLLER_ORIGINATOR=... INTERNAL_TOKEN=... TEST_MODE=false \
  node-red --settings controller/settings.js
```

`TEST_TOKEN` is also required when `TEST_MODE=true`. Node-RED does not start if the originator or a token is missing, or if `cse_base_url` is still the example placeholder.

## Local records

These files are under the git-ignored `runtime/`. They contain no tokens, identities or payload text from rejected requests.

| File | Content |
|---|---|
| `measurements/controller.jsonl` | §7 measurement stages. |
| `measurements/attempts-controller.jsonl` | One row per HTTP request the Controller actually sent, including probes and retries, in the format of `tests/integration/analysis_evidence.py`. |
| `measurements/runs.jsonl` | Acquisition mode of each run. It is not written to any CIN. |
| `logs/controller-audit.jsonl` | Every audit and alarm record, with `stored` telling whether the CSE holds it, and every rejected token or callback. |

## Status

- **CSE port.** Tested against an HTTP mock and against A's `fake_cse.py`. Also run against a live OM2M 1.4.1; see [the platform record](../om2m/VERIFICATION.md).
- **Alarm and audit projection.** Records appear in `/api/events` as soon as the Controller creates them. If the CSE write fails, the local audit log has `stored: false`, and the event does not count as audit evidence held by the CSE.
- **Rejected requests.** Every one is logged locally. Audit CINs are limited to one per kind of rejection every 10 s, so a flood cannot push real evidence out of the container.
- **Query cost.** Each telemetry or ACK notification reads the whole retained container (`rcn=4`). Notifications that arrive together share one query.
- **Uncertain CREATE.** If a CREATE times out, OM2M may still be processing it when the next one is sent.

## Tests

```bash
node --test tests/unit/controller/*.test.js
```

`tests/unit/device/test_controller_schemas.py` also validates the Controller's real outputs against the JSON Schemas.

`node-red.test.js` starts a real Node-RED process. It is skipped when Node-RED is not installed globally; set `NODE_RED_JS` to the path of `red.js` to use another installation.
