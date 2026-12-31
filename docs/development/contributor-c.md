# Dashboard, integration tests and comparative evaluation

This guide uses the [v0.4 contract](CONTRACT.md), the [public API](contracts/openapi.yaml), and the [acceptance plan](ACCEPTANCE.md). Run the commands from the repository root with Python 3.9+ and the existing development dependencies. On Arch Linux, `uv run --no-project --with-requirements requirements-dev.txt python …` can replace `python …` without changing system Python. Node is only needed for offline JavaScript tests.

## Dashboard and development mock

```bash
python tests/integration/mock_api.py --development --port 8765
```

Open <http://127.0.0.1:8765/>. The server binds only to loopback and marks the page **Mock data**. Stop it with Ctrl+C. Use `--preset empty`, `stale`, `not-ready`, `dependency-unavailable`, or `post-switch` to start a particular read-only example. Mock timings and the scripted scenario list are available through `--help`.

For the live Dashboard, B's Controller serves `dashboard/index.html` unchanged at `/`, and serves `dashboard.css`, `api.mjs` and `dashboard.mjs` at matching root asset URLs with CSS and JavaScript content types. The browser uses relative same-origin public reads and has no privileged credentials. Use **Pause refresh** or close all Dashboard tabs during measured trials. The mock banner is injected by the mock server only; a failed live request does not switch the UI to mock data.

## Automated checks and scenario CLI

```bash
python tests/contract/validate_fixtures.py
python -m unittest discover -s tests/integration -v
node --test dashboard/dashboard.test.mjs
```

To exercise the CLI, set `TEST_MODE=true` and provide the same private, disposable `TEST_TOKEN` through the process environment in both the mock server and CLI terminals. Restart the mock with those values. Keep all actual secrets out of the command line and results. The CLI rejects redirects and non-loopback targets. Using `--kind mock` also requires the mock response marker.

```bash
mkdir -p runtime/c
python tests/integration/acceptance.py --url http://127.0.0.1:8765 --kind mock \
  --confirm-target http://127.0.0.1:8765 --cases all --output runtime/c/mock-checks.json
```

Use `--cases F01 F03 F16 F21` to select cases, or `--reset` and `--inject PERSISTENT` for a controlled scenario. `--timeout` bounds each HTTP request; `--observe` controls the per-scenario observation timeout. A supplied report path must be new. Reports differentiate `MOCK_PASS`, `PASS`, `PARTIAL`, `BLOCKED`, and `FAIL`; process status 2 means missing checks/evidence and status 1 means a failure. The report identifies each remaining required hook or evidence. In particular, a public `ACK` projection is not proof that the underlying authoritative ACK and State were correctly reconciled. For F16, repeat the test with the service and CLI set to `TEST_MODE=false` to exercise the disabled branch.

F01 and F10 check fresh A/B telemetry after scenario application. F14 can use retained mock events if polling misses a brief `UNKNOWN`. For live F14, pass `--controller-measurements runtime/measurements/controller.jsonl`: the check passes only if that log records `CONTROL_TIMEOUT` followed by `CONTROL_CONFIRMED` for the same Run and Command ID. Without the log, live F14 stays `PARTIAL` even if polling sampled `UNKNOWN`; event descriptions alone do not establish those decisions.

**Live gate:** After A and B clear the [platform gates](platform-preflight.md) and [lifecycle start](CONTRACT.md#8-lifecycle-and-readiness-a-orchestrates-b-implements), confirm the specific test deployment with the team. Use the same command with `--kind live`, the agreed loopback origin repeated in `--confirm-target`, authorized `TEST_MODE`/`TEST_TOKEN`, and a new results path. Do not run against an existing Lab deployment. The CLI serializes cooperating C tools on a local port; reserve exclusive use of that deployment with the team as well.

## Comparative runner

```bash
python tests/integration/experiment.py plan --kind mock --experiment-id mock-rehearsal \
  --dataset runtime/c/mock-dataset.json
python tests/integration/experiment.py preflight --kind mock --url http://127.0.0.1:8765 \
  --dataset runtime/c/mock-dataset.json --slot 1
```

`plan` is offline and can print the 40-slot schedule without creating a file. `preflight` only reads the selected target. Both omit fault injection. A mock rehearsal may use `trial` with the same arguments plus `--confirm-target http://127.0.0.1:8765`; it takes at least 60 seconds and remains synthetic.

Live trials follow the [experiment procedure](#full-40-trial-experiment). The runner coordinates a fresh reset, waits for healthy A/IDLE, repeats the check after a three-second warm-up, records admission and dispatch intent durably, then attempts injection once. It makes no further requests during the 60-second window. After the window it saves the Controller's `/api/events` response in the trial as `controller_events`; the post-window API status is diagnostic only. Setup failures may be retried before admission, but a failed or interrupted admitted slot cannot be replaced. An unresolved intent is neither a counted HTTP attempt nor proof that no request was sent.

An expired window prevents an unsent injection but does not remove its admitted slot. The local deadline does not establish when an already-dispatched operation applies remotely. Verify the remote Run before retrying setup after an uncertain reset. An acknowledged injection without a matched sender attempt does not establish a complete request count.

## Full 40-trial experiment

The current formal datasets (20 pairs, 10 `bidirectional` and 5 `blocked-recovery` trials) were recorded at revision `793c777fcb5be579635c712f747a1f15fb816ca4` (contract v0.4); see [`results/formal-793c777/`](../../results/formal-793c777/README.md). An earlier paired dataset was recorded at `add1845ebf77c2a99419f0d576d8d3c8fe4b62d4` (contract v0.3). Any further run is a new experiment, also at the same revision, and must not be merged with either.

Linux only. `experiment.py run` handles one slot at a time: it checks that nothing else is running, starts a fresh deployment with `nf.py start` in the mode of the slot, runs the trial, copies the raw records, and stops the deployment. Both modes therefore get the same setup. A slot took about 72 s in rehearsal, so 40 slots need about 50 minutes. The preparation below, with the history fill and the rehearsal pair, takes about 15 minutes more.

`python` below is an interpreter with `requirements-dev.txt` installed, as described at the top of this page. `OM2M_JAVA` must point to Java 8.

### Before starting

1. Agree with the team that nobody uses this host's deployment, and close every Dashboard tab. The tools cannot detect an open Dashboard.
2. Use a fresh clone of the agreed revision. A formal trial is refused on a modified checkout, and an untracked file in the repository root that is named like a Python module, such as `inspect.py`, stops the services from starting.
3. On that frozen commit, prepare a new CSE copy from the official zip as described in [om2m/README.md](../../om2m/README.md). Move an older `runtime/om2m` and `config/secrets/platform.env` away first. A copy that Demo v3 (`629a869`) or an earlier version initialized is incompatible: its AEs have other AE-IDs, so `start` refuses it.
4. Keep the host awake and on power. A suspended host or a stepped clock invalidates the timings of that trial.
5. Run `python tests/integration/experiment.py check`. It fails if the ports are in use, if another service or `nf.py start` of this checkout is running, or if the copy does not contain the official `org.eclipse.om2m.core` bundle.
6. [Fill the telemetry history](#fill-the-telemetry-history), confirm it, and stop the deployment. **Do not prepare a new CSE copy after this step**: that would empty the history again. If a new copy becomes necessary before slot 1, repeat from step 3.
7. Run one rehearsal pair on the same copy, then build and analyse it.
8. Only now declare the formal dataset with `plan`. It starts after the existing log records, so the fill and the rehearsal stay out of it.

Write `runtime/c/setup.json` once. It is the operator's statement; do not put identities, tokens or personal paths in it. `run` adds the mode, the commit and the settings hash itself.

```json
{
  "dashboard_refresh_off": true,
  "platform_validation": "om2m/VERIFICATION.md, official 1.4.1 release",
  "environment": "one Linux host, loopback only, OpenJDK 8, Node-RED 5.0.12",
  "clock_quality": "one host; samples recorded per trial",
  "measurement_sources": "runtime/measurements and the CSE log"
}
```

### Fill the telemetry history

Every telemetry query reads the whole retained history, which grows by about 67 records per slot up to its limit of 600. Without a fill, the first nine or so trials would run with a shorter history and faster queries than the later ones. In a benchmark on the official release, one read took about 1 ms with one record and 16 ms with 600. Both modes are affected. Agree on the fill with A and B, and state it in the report.

Start the normal deployment without injecting a fault:

```bash
export OM2M_JAVA=/usr/lib/jvm/java-8-openjdk/bin/java
python scripts/nf.py start --cse-home runtime/om2m --device-cmd "python -m device_agent" \
  --controller-cmd "node-red --settings controller/settings.js"
```

Leave it running for at least 11 minutes after `ready:` appears; telemetry is sent once per second. Then, in a second terminal and **before stopping**, because the CSE stops with the deployment, ask the CSE how many records it holds:

```bash
python - <<'PY'
import os
from pathlib import Path
from om2m.client import OM2MClient
from om2m.settings import load_env_file, load_identities, load_settings
env = dict(os.environ)
load_env_file(Path("config/secrets/platform.env"), env)
settings = load_settings(env)
viewer = OM2MClient(base_url=settings["cse_base_url"], originator=load_identities(env)["VIEWER"].originator,
                    device_ae_name=settings["device_ae_name"], controller_ae_name=settings["controller_ae_name"])
print("telemetry instances in the CSE:", len(viewer.list_cins("telemetry")))
PY
```

This only reads, uses the read-only Viewer identity, and prints no secret. It must report 600. If it reports fewer, wait and repeat it. As a secondary check, `grep -c '"class":"telemetry_publication"' runtime/measurements/attempts-device.jsonl` should be above 600. It counts every attempt in that file, including failed ones and those of earlier runs, so it does not replace the query.

Then stop the deployment:

```bash
python scripts/nf.py stop
```

Wait until the start command in the first terminal has ended, which takes a few seconds, and check that nothing is left:

```bash
python tests/integration/experiment.py check
```

Run the rehearsal pair on the same copy, after writing `runtime/c/setup.json`. Keep its data outside the repository:

```bash
mkdir -p -m 700 ~/onem2m-rehearsal
python tests/integration/experiment.py plan --kind live --rehearsal --experiment-id rehearsal \
  --dataset ~/onem2m-rehearsal/rehearsal.json
python tests/integration/experiment.py run --kind live --url http://127.0.0.1:1880 \
  --confirm-target http://127.0.0.1:1880 --dataset ~/onem2m-rehearsal/rehearsal.json \
  --setup runtime/c/setup.json --slots 1-2
```

Build and analyse it with the commands of the next section and the paths of this dataset. Both trials should be reported as `complete`.

The fill covers telemetry only. The other histories still grow during the 40 trials: each slot adds one command, one ACK and three state records. Commands and ACKs reach about 40, and state reaches its limit of 100 around slot 34. They are read only a few times per trial. Their effect on the timings was not measured; state this in the report.

### Run, build and analyse

```bash
export OM2M_JAVA=/usr/lib/jvm/java-8-openjdk/bin/java
mkdir -p runtime/c
python tests/integration/experiment.py plan --kind live --experiment-id formal-2026-12-28 \
  --dataset runtime/c/formal.json
python tests/integration/experiment.py run --kind live --url http://127.0.0.1:1880 \
  --confirm-target http://127.0.0.1:1880 --dataset runtime/c/formal.json \
  --setup runtime/c/setup.json --slots 1-40

python tests/integration/build_evidence.py --dataset runtime/c/formal.json --out-dir runtime/c/evidence
python tests/integration/analysis.py --dataset runtime/c/formal.json \
  --device runtime/c/evidence/device.jsonl --controller runtime/c/evidence/controller.jsonl \
  --evidence runtime/c/evidence/evidence.json --out-dir runtime/c/report
```

`run` creates a `TEST_TOKEN` for the session if none is set, and never reads the CSE identities. If Node-RED needs another start command, pass it with `--controller-cmd`; use a command that runs Node-RED directly, not a wrapper script that leaves it running.

`preflight` and `trial` do the same for one `--slot` on a deployment that you started yourself. They need `TEST_MODE=true`, the `TEST_TOKEN` of that deployment, `TELEMETRY_ACQUISITION_MODE`, and a setup file that also contains `condition`, `mode_and_subscriptions`, `software_revision` and `config_revision`.

### Supplementary datasets

Two further datasets describe behaviour that contract v0.4 added. They use Notification only, are declared, run and reported separately, and must not be merged with the 20 pairs: `analysis.py` refuses them, and `supplementary.py` refuses a paired dataset. They have no acceptance threshold.

| Design | Trials | Operations after admission (60-second window) |
|---|---|---|
| `bidirectional` | 10 | `FAULT_A` 0 s, `RECOVER_A` 15 s, `FAULT_B` 30 s, `RECOVER_B` 45 s |
| `blocked-recovery` | 5 | `FAULT_ALL` 0 s, `RECOVER_B` 20 s |

The times are fixed in `experiment.py` and stored in the dataset. The runner sends only these operations during the window and reads the status, telemetry and events after it. If an operation fails, the later ones are not sent and the trial stays in the dataset. Everything else (fresh deployment per slot, records, `finish`, recovery) works as for the pairs. Run them on the same CSE copy after the paired dataset is complete:

```bash
python tests/integration/experiment.py plan --kind live --design bidirectional \
  --experiment-id bidirectional-2027 --dataset runtime/c/bidirectional.json
python tests/integration/experiment.py run --kind live --url http://127.0.0.1:1880 \
  --confirm-target http://127.0.0.1:1880 --dataset runtime/c/bidirectional.json \
  --setup runtime/c/setup.json --slots 1-10
python tests/integration/build_evidence.py --dataset runtime/c/bidirectional.json \
  --out-dir runtime/c/bidirectional-evidence
python tests/integration/supplementary.py --dataset runtime/c/bidirectional.json \
  --evidence-dir runtime/c/bidirectional-evidence --out-dir runtime/c/bidirectional-report
```

For the other dataset, use `--design blocked-recovery`, its own file names and `--slots 1-5`.

A sequence is `verified` only if every operation was applied, each expected command was sent in its own step with its own ID and confirmed in time, and the Device's telemetry shows the right path before and after each switch, so a switch back would fail it. `blocked-recovery` also needs both paths unhealthy, the BLOCKED alarm, and no command before the recovery. Missing evidence never counts as verified. Per direction, the report gives the outcomes of all admitted sequences, `t4 − t2`, and the time from the fault to `t4`. After `RECOVER_B` there is no new fault, so that time starts at the Device's `applied_at`. HTTP totals are not reported for these datasets.

### Keep the raw records

`runtime/` is not in Git, and the raw records of the formal datasets are not in the repository. Copy each finished dataset with its `.records` folder, evidence and report to durable storage before the checkout is cleaned or removed, and keep a checksum:

```bash
mkdir -p -m 700 ~/onem2m-formal
tar -C runtime -czf ~/onem2m-formal/formal.tar.gz c measurements
sha256sum ~/onem2m-formal/formal.tar.gz > ~/onem2m-formal/formal.tar.gz.sha256
```

This archive is confidential because it contains `log.out`. Publish only the outputs of `build_evidence.py` and the analysis.

### When something fails

| Situation | What to do |
|---|---|
| A slot fails before admission (listed in `setup_failures`) | Fix the cause and run the same slot again. |
| `run` stops after a trial with a recorded problem | The trial stays in the dataset and counts. Fix the cause and continue with the next slot. |
| The failover itself fails or is late | This is a result, not an error. `run` continues. |
| `run` ends after admission and reports that the services were not stopped | This happens after Ctrl+C, an error or a full disk, inside the 60-second window or in the seconds after it while the records are collected. Follow [the recovery steps](#recover-an-interrupted-slot). |
| The runner was killed, or its terminal was closed | The services keep running. If the last trial in the dataset has no `raw_records`, follow the same recovery steps. Otherwise only run `nf.py stop`. |
| The services or the host went down after admission | Do not restart the services. Run the same `finish` command. It copies the raw logs that exist and exits with status 1, listing what is missing. HTTP counts and clocks stay unattested, and without the Controller's event history the outcome stays unresolved. |
| `check` reports a leftover process | Stop it only if it belongs to this experiment, then check again. |

#### Recover an interrupted slot

1. Leave the services running. They are needed to read the event history, complete the HTTP count and attest the clocks.
2. Wait until the 60-second window is over. `finish` refuses to run earlier and changes nothing; if it refuses, do not stop the services, but wait and run it again. Do not wait much longer: OM2M rotates its log.
3. Run `finish`. `run` prints this command with its own paths:

   ```bash
   python tests/integration/experiment.py finish --kind live --url http://127.0.0.1:1880 \
     --dataset runtime/c/formal.json --slot N
   ```

   If it is interrupted or fails, for example on a full disk, fix the cause and run it again.
4. Run `python scripts/nf.py stop`, wait until `experiment.py check` passes, and continue with slot N+1. Slot N stays used.

One Ctrl+C is enough. Repeated ones are ignored while the runner saves the dataset. If the records were already saved when Ctrl+C arrived, `run` stops the services itself and `finish` is not needed. A trial interrupted inside its window has an incomplete HTTP count and unattested clocks, because the runner stopped observing; after the window, both can still be complete.

Records are copied to `T03.partial-*` and renamed to `T03` when complete. A remaining `.partial-*` folder is an unfinished or unrecorded copy. `build_evidence.py` does not read it. Leave it in place, and treat it as confidential too.

To continue, use `--slots` with the remaining range, for example `--slots 13-40`. Never delete or edit the dataset, its `.records` folder or `runtime/measurements`, and do not declare a new dataset to replace admitted trials. Do not change the revision or settings halfway: the runner refuses a deployment that differs from the first admitted trial. Do not prepare a new CSE copy either: the runner cannot detect one made from the same official build, and its history would be empty.

### What is recorded

Each admitted trial holds its mode, order, seed, commit, settings without secrets, OM2M bundle and SHA-256, the process ID and start time of each service before and after the window, and one wall-clock/monotonic sample per second. `<dataset>.records/T01/` and so on hold the exact bytes that each raw log gained since the previous trial, with SHA-256 values in the dataset. This also protects against OM2M's log rotation, which keeps only about 20 MB. They also include what `runtime/platform/device.log` and `controller.log` gained. **The `.records` folder contains OM2M's `log.out` and the service logs. Treat it as confidential and do not publish it.**

`build_evidence.py` reads only the dataset and these copies. It refuses to write anything if a trial has a missing or different OM2M build. For other problems it leaves the value out where it cannot be trusted and gives the reason, which the report lists with the trial. This includes unreadable or invalid measurement lines, a missing or possibly truncated event history, and a commit or settings hash that changed between admission and the end of the window:

- **HTTP counts.** Device and Controller requests come from their attempt logs. OM2M's requests come from the `Request to be send` lines of `log.out`, checked against its `Notifier` lines. Each notification takes the Run ID of the CREATE that caused it, and every request belongs to a window by its own start time. A count is complete only if all logs are intact and unmixed, the same processes ran before and after the window, and the attempt logs agree with the separate measurements: every `TELEMETRY_SENT` pairs with one request within 500 ms, and every telemetry CREATE has a notification in Notification mode unless the Device reports that it was not published.
- **Lost records.** The Device and Controller keep running when they cannot write a record, and only their service log says so. A reported attempt failure leaves that sender's count empty; a reported measurement failure is listed with the trial. The count is also left empty if the service log is missing, unreadable or was not the output of the service (services started without `nf.py start`). Failure lines carry no time, so one from the startup of a slot counts as well.
- **What cannot be detected.** If a failure is not logged either (for example, the disk is full for the service log too), a lost request is found only if it is a telemetry or command CREATE with a measurement, or a telemetry notification. A lost polling or authoritative retrieval, health check, ACK, state or audit request, and a lost measurement without a partner, would not be seen. A notification lost from `log.out` is checked for telemetry only.
- **Clocks.** `clock.device`, `clock.controller` and `clock.cross_process` are attested only if the samples cover the window, the wall clock did not move against the monotonic clock, no sample is uncertain by more than 1 ms, and all three services were found on this host before and after the window. A recorded step sets them to false; a missing check leaves them out. Two samples show a step only if they differ by more than 1 ms plus their own two errors, so one noisy sample does not widen the tolerance for the others. The 1 ms limit on a sample's error is the timestamp resolution and the smallest step looked for; the error is normally 1 µs.

Not covered: requests by `nf.py` during startup are not logged by A's tools, so the setup traffic in the report is incomplete. A Dashboard request leaves no record; its absence rests on the operator's statement.

## Offline reports and figures

For live trials, use the inputs written by `build_evidence.py` as shown above. The general form is:

```bash
python tests/integration/analysis.py --dataset runtime/c/dataset.json \
  --device runtime/measurements/device.jsonl --controller runtime/measurements/controller.jsonl \
  --evidence runtime/c/analysis-evidence.json --out-dir runtime/c/report
```

The generated artifacts are `trials.json`, `aggregate.json`, `report.md`, `comparison.svg`, `measurements-raw.jsonl` and `analysis-inputs.json`. Use a new or empty output directory by default. To regenerate in place, repeat the command with `--regenerate`; retain `.analysis-outputs.json`, the receipt written at successful generation, so the tool can verify the existing artifacts before replacing them. Edited or older unreceipted reports should be preserved and regenerated into a new directory. Unrelated files and input paths are never regeneration targets. For an offline synthetic reproduction, run `python -m unittest discover -s tests/integration -p test_analysis.py -v`: the tests generate, parse and compare temporary synthetic outputs.

Use [measurement JSONL](contracts/schemas/measurement.schema.json) as produced by B. Supply only sanitized inputs, since the analysis preserves them, including invalid lines. Keep the predeclared schedule in the dataset; the paired-protocol check compares actual admissions with that schedule, independently of measurement coverage. The optional [evidence adapter format](../../tests/integration/analysis_evidence.py) maps existing A/B evidence to Run IDs: clock comparability, sender/receiver transport attempts with coverage, and, only when `FAULT_INJECTED.event_id` is null, the first fault-affected Event ID from Device. When clocks cannot establish the causal link, C can normalize independently corroborated fault-to-trigger-to-command evidence; matching IDs alone are insufficient. This format is local analysis input, not a new application interface. Runner attempts are taken from the dataset. Without sufficient evidence the report identifies incomplete coverage; an API success never establishes a timely success.

Outcomes come from the Controller measurement log. Contract §7 requires timeliness to follow the Controller's monotonic §9 decision, not wall-clock subtraction. A confirmation is timely when `CONTROL_CONFIRMED` exists and no `CONTROL_TIMEOUT` precedes it for the same Run and Command ID; after `CONTROL_TIMEOUT` it is late. `t4 − t2` is reported as the confirmation latency and does not decide between them. If it is negative, or over 5,000 ms without a `CONTROL_TIMEOUT`, the evidence is inconsistent: the trial stays admitted but unresolved, with that reason. If it cannot be computed, for example because a timestamp or the `clock.controller` attestation is missing, only the timing sample is invalid; a timely success then counts for E01 and reduces E02 coverage. Success still requires the fault to be linked to the command, through comparable clocks (`clock.device` and `clock.cross_process` attested, and `clock.controller` not declared invalid) or an explicit trace. Revocations come from `controller_events`: Contract §5 projects each §9 result transition as an `ACK` event, so a further transition after the measured result revokes it. If that history is missing, truncated or captured too early, the result stays unresolved.

Once measurements are verified and sanitized, keep the selected inputs, artifacts, and reproduction metadata under `results/`. Do not put mock, synthetic or raw secret-bearing datasets there.

## Integrated demonstration (up to ten minutes)

1. **0:00–2:00:** Show a ready A/IDLE run with fresh telemetry, and identify the actual CSE and paths.
2. **2:00–5:00:** Inject `PERSISTENT` with the authorized CLI. Show the anomaly, command ID, observed B and confirmed outcome; match the CSE Command, ACK and State to that Run/Command ID.
3. **5:00–7:00:** Reset and inject `BOTH_BAD`. Show `BLOCKED`, the alarm, and the absence of a switching command.
4. **7:00–10:00:** Show the measured paired comparison, timing coverage, admitted failures, and deployment limits. Rehearse and playback-check a fallback recording of the same integrated workflow before delivery.
