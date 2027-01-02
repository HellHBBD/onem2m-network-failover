# Formal experiments at revision `793c777`

All 55 planned trials were admitted and completed at one frozen revision, with no setup failures and no reruns. Every trial met its expected outcome, and the three acceptance indicators were met. Paths are software-simulated on one host. The root [README](../../README.md#實驗方法與結果) summarises these results in Chinese.

## Setup

| Item | Value | Source |
|---|---|---|
| Revision | `793c777fcb5be579635c712f747a1f15fb816ca4` (contract v0.4, PR #9) | `environment/environment.json` |
| Date | 2026-12-31 15:32 to 16:39 UTC, on a freshly booted host | `data/admissions.csv` |
| CSE | Eclipse OM2M 1.4.1, official archive, new database | `environment/environment.json` |
| Runtime | OpenJDK 1.8.0_514, Node-RED 5.0.12 on Node.js 26.15.1, Python 3.14.10 | `environment/environment.json` |
| Host | i7-13700K, 24 logical CPUs, 32 GB RAM, Linux 7.3.9, loopback only | `environment/environment.json` |
| Telemetry history | 600 retained records before the first trial | `environment/telemetry-fill-count.txt` |
| Detection rule | 1 s sampling, 3 consecutive abnormal samples, 100 ms or 10% loss | `environment/environment.json` |

The experiments ran natively from source, not in the v5 demo image. The commits after `793c777` that publish this folder change documentation and evidence only.

## Trial counts

| Dataset | Planned | Admitted | Met expected outcome | Failed or late | Incomplete |
|---|---:|---:|---:|---:|---:|
| E1 Polling | 20 | 20 | 20 | 0 | 0 |
| E1 Notification | 20 | 20 | 20 | 0 | 0 |
| E2 bidirectional | 10 | 10 | 10 | 0 | 0 |
| E3 BLOCKED recovery | 5 | 5 | 5 | 0 | 0 |

Source: `e1/report/aggregate.json`, `e2/report/supplementary.json`, `e3/report/supplementary.json`.

## Acceptance

| Indicator | Target | Measured | Result |
|---|---|---|---|
| E01 | At least 19 of 20 timely Notification successes | 20 of 20 | TARGET_MET |
| E02 | Notification command-confirmation P95 at most 3,000 ms | 26 ms, 20 of 20 valid | TARGET_MET |
| E04 | Manifest and pairing checks | No deviations | MANIFEST_CHECKS_MET |

Source: `e1/report/aggregate.json`. E2 and E3 have no acceptance threshold in the contract.

## E1: Notification versus Polling

Latencies in milliseconds. All 20 timings per cell are valid. P95 is nearest-rank, which is the second-largest of 20 values.

| Metric | Mode | Mean | Median | P95 | Sample SD | Min | Max |
|---|---|---:|---:|---:|---:|---:|---:|
| Acquisition | Polling | 824.65 | 838.5 | 873 | 47.52 | 694 | 880 |
| | Notification | 43.70 | 40 | 62 | 12.43 | 32 | 86 |
| Fault detection | Polling | 2,828.05 | 2,842 | 2,868 | 44.60 | 2,705 | 2,878 |
| | Notification | 2,037.40 | 2,037.5 | 2,044 | 4.17 | 2,031 | 2,046 |
| Command to confirmation | Polling | 25.60 | 26 | 29 | 2.41 | 21 | 30 |
| | Notification | 22.35 | 22 | 26 | 5.89 | 17 | 44 |
| Fault to confirmation | Polling | 2,854.70 | 2,868 | 2,895 | 43.82 | 2,734 | 2,905 |
| | Notification | 2,060.80 | 2,059 | 2,069 | 6.87 | 2,050 | 2,081 |
| HTTP requests per trial | Polling | 255 | 255 | 255 | 0 | 255 | 255 |
| | Notification | 315 | 315 | 315 | 0 | 315 | 315 |

Source: `data/e1-aggregate.csv`; per trial in `data/e1-per-trial.csv`.

| Paired difference, Notification − Polling | Mean | Median | Sample SD | Min | Max | Pairs lower with Notification |
|---|---:|---:|---:|---:|---:|---:|
| Acquisition | −780.95 | −795 | 46.44 | −840 | −647 | 20 of 20 |
| Fault detection | −790.65 | −803 | 45.92 | −843 | −662 | 20 of 20 |
| Command to confirmation | −3.25 | −4 | 5.54 | −9 | 18 | 19 of 20 |
| Fault to confirmation | −793.90 | −808 | 46.00 | −849 | −668 | 20 of 20 |
| HTTP requests | +60 | +60 | 0 | +60 | +60 | 0 of 20 |

Source: `data/e1-aggregate.csv`, `verification/e1-recalculation.json`.

- **Latency:** the whole gain comes from getting the telemetry sooner. Most of the roughly 2 s that remains is the three-sample rule.
- **Command confirmation:** nearly the same, because both modes use notifications for commands and ACKs. The 3 ms difference has no practical weight.
- **Traffic:** Notification sent 60 more requests per trial (about 24%). Each sample costs one delivery plus one authoritative retrieval, against one poll. Request sizes were not measured. Source: `data/e1-http-by-class.csv`.

**The size of the latency gap is specific to this setup.** Both 1 s timers start with the run, so each poll came 673 to 919 ms after its telemetry sample in every trial (`data/e1-poll-phase.csv`). The 20 pairs repeat nearly the same phase instead of sampling all phases. If the phase were random, polling would add about 500 ms on average; that figure is an estimate, not a measurement. Do not present 0.79 s as a general advantage of Notification.

## E2: bidirectional failover (10 runs, Notification)

Schedule: fault A at 0 s, recover A at 15 s, fault B at 30 s, recover B at 45 s.

| Result | A→B | B→A | Source |
|---|---:|---:|---|
| Confirmed in time | 10 of 10 | 10 of 10 | `e2/report/supplementary.json` |
| Command to confirmation, mean (max) | 27.40 (35) ms | 27.00 (38) ms | `e2/report/supplementary.json` |
| Fault to confirmation, mean (max) | 2,067.30 (2,101) ms | 2,064.10 (2,077) ms | `e2/report/supplementary.json` |

Run-level success is 10 of 10. Each run had exactly two commands with different IDs. No recovery caused a switch back (`data/e2-e3-per-switch.csv`).

## E3: BLOCKED recovery (5 runs, Notification)

Schedule: fault both paths at 0 s, recover B at 20 s.

| Result | Value | Source |
|---|---:|---|
| Runs verified | 5 of 5 | `e3/report/supplementary.json` |
| Commands while BLOCKED | 0 in every run | `data/e2-e3-per-switch.csv` |
| Fault applied to BLOCKED alarm | 2,688 to 2,770 ms | `data/e2-e3-per-switch.csv` |
| Recovery of B to confirmed A→B, mean (range) | 767.20 (742 to 797) ms | `e3/report/supplementary.json` |
| Command to confirmation, mean (max) | 34.40 (48) ms | `e3/report/supplementary.json` |

The recovery time is mostly the wait for the next telemetry sample. No new three-sample count is needed, because A stayed abnormal.

## Reproduce the statistics

This needs only this repository and [`requirements-dev.txt`](../../requirements-dev.txt):

```bash
python results/formal-793c777/verification/reproduce.py
```

It checks the checksums, runs the project's analysis tools on the sanitized inputs, and compares the output with the stored reports and CSV files. Measuring again is a new experiment; see the [experiment guide](../../docs/development/contributor-c.md#full-40-trial-experiment).

## What needs the private raw records

The raw archive holds the OM2M log, the service logs and the CSE database. It is confidential and stays with the team. These checks were made on it and cannot be repeated from this folder:

- **Independent recalculation:** `verification/recalc.py` shares no code with the project's analysis. It rebuilt the values from the raw records: 410 for E1, 80 for E2 and 31 for E3, with no mismatches. All 440 raw files matched their recorded SHA-256. Its output is in `verification/*-recalculation.json`.
- **oneM2M records:** all 65 commands have one matching SUCCESS ACK with the same Run ID, Command ID and target path. Of these, 40 also have a matching State record. The other 25 State records, all from E1, had been evicted by the 100-record limit before this check, so they were not verified afterwards. The Controller had verified State during each trial. Result: `data/command-correlation.csv`.
- **Poll phase:** `data/e1-poll-phase.csv` was computed from the raw request logs.

The clock samples of every trial are in the `dataset.json` files. They show no step.

## Limitations

1. The latency gap depends on the fixed timer phase described above.
2. One host, loopback, two simulated paths, one CSE, light load. No real network was rerouted.
3. No significance test was run. With 20 trials, P95 and the extremes are uncertain.
4. Statistical outliers were kept: T17 and T29 (Polling, faster than the rest), and T15, T26, T02 and T22 (Notification, slower on some metrics). T15 has the 44 ms maximum confirmation. Causes were not established.
5. Command, ACK and State histories grew during the trials. Their effect on timing was not measured.
6. That no Dashboard was open is a declaration in `environment/operator-setup.json`. It was not verified independently, and the tools cannot detect an open Dashboard.
7. Setup traffic is only partly logged and is excluded from the request counts.
8. The earlier 40-trial experiment (revision `add1845`, contract v0.3) is separate. Its raw records are not in this repository. Differences between the two are not evidence of a performance change.

## Files

| Path | Content |
|---|---|
| `environment/` | Host, versions, settings, source hashes, preflight, and load during the runs |
| `e1/`, `e2/`, `e3/` | Schedule declared before the first trial, dataset with every admission, analysis inputs (`evidence/`), generated reports (`report/`) |
| `data/` | The same results as CSV files, and derived tables |
| `charts/` | Charts, drawn by `verification/charts.py` |
| `verification/` | Scripts and the recalculation output |
| `SHA256SUMS` | Checksums of all files |

The files come from the sanitized package `onem2m-formal-package-793c777.zip` (SHA-256 `f42f0c70286ae36c8025e44220d6b624db1688ac86f8e4a57b6a24f826e20cd5`). SVG copies of the charts are left out. `e1/report/analysis-inputs.json` was not in that package. It comes from the same analysis run, matches the checksum that `analysis.py` recorded, and only combines `e1/dataset.json` and `e1/evidence/evidence.json`. This README and `verification/charts.py` were adapted, and `verification/reproduce.py` was added.

| File in `charts/` | Shows |
|---|---|
| [`e1-latency.png`](charts/e1-latency.png) | Three latencies, one dot per trial |
| [`e1-paired-differences.png`](charts/e1-paired-differences.png) | Fault-to-confirmation difference per pair |
| [`e1-http.png`](charts/e1-http.png) | Requests per trial by class |
| [`e2-e3-timelines.png`](charts/e2-e3-timelines.png) | Active path over time in all 15 runs |
