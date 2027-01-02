# LIVE comparison: formal-793c777-paired

## Acceptance indicators

- **E01: TARGET_MET**
- **E02: TARGET_MET**
- **E04: MANIFEST_CHECKS_MET**

E01 uses all admitted Notification trials (19 of 20 required). E02 uses timely successes with valid confirmation timings (P95 ≤3000 ms); incomplete timing coverage is partial. E04 checks the manifest structure, not unrecorded deployment controls or instrumentation.

| Outcome | Polling | Notification |
|---|---:|---:|
| Admitted | 20 | 20 |
| timely success | 20 | 20 |
| late success | 0 | 0 |
| confirmed failure | 0 | 0 |
| unresolved after timeout | 0 | 0 |
| other unresolved | 0 | 0 |
| timeouts | 0 | 0 |
| revoked | 0 | 0 |
| Timely success rate | 100.0% | 100.0% |

Timeout is an overlapping flag. In-window revocation removes a confirmed outcome; its original timing remains diagnostic. Comparison confirmation metrics include recorded first confirmations regardless of final outcome when valid; E02 is separate.

## Polling

| Metric | Valid / eligible | Mean | Median | P95 | Sample SD | Min | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| Acquisition (ms) | 20/20 | 824.65 | 838.50 | 873 | 47.52 | 694 | 880 |
| Detection (ms) | 20/20 | 2828.05 | 2842.00 | 2868 | 44.60 | 2705 | 2878 |
| Confirmation (ms) | 20/20 | 25.60 | 26.00 | 29 | 2.41 | 21 | 30 |
| Fault to confirmation (ms) | 20/20 | 2854.70 | 2868.00 | 2895 | 43.82 | 2734 | 2905 |
| Timely confirmation / E02 (ms) | 20/20 | 25.60 | 26.00 | 29 | 2.41 | 21 | 30 |
| Configuration (ms) | 20/20 | 11.05 | 11.00 | 13 | 1.15 | 9 | 13 |
| Trigger E2E (ms) | 20/20 | 854.45 | 867.50 | 894 | 43.64 | 734 | 905 |
| Notification receive diagnostic (ms) | 0/0 | — | — | — | — | — | — |
| HTTP attempts (complete counts) | 20/20 | 255 | 255.00 | 255 | 0.00 | 255 | 255 |

### Confirmation latency by outcome

| Metric | Valid / eligible | Mean | Median | P95 | Sample SD | Min | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| timely success: Confirmation (ms) | 20/20 | 25.60 | 26.00 | 29 | 2.41 | 21 | 30 |
| timely success: Fault to confirmation (ms) | 20/20 | 2854.70 | 2868.00 | 2895 | 43.82 | 2734 | 2905 |

### Diagnostics

- Controller confirmation without CONTROL_TIMEOUT: 20
- Acquisition (ms) Tukey-fence flags (retained): T17, T29
- Detection (ms) Tukey-fence flags (retained): T17, T29
- Fault to confirmation (ms) Tukey-fence flags (retained): T17, T29
- Trigger E2E (ms) Tukey-fence flags (retained): T17, T29
- HTTP: 20 complete, 0 incomplete; 0 unattributed in-window observations, 0 receiver records suppressed by sender preference.
- HTTP controller coverage: sender_complete=20
- HTTP cse coverage: sender_complete=20
- HTTP device coverage: sender_complete=20
- HTTP runner coverage: sender_complete=20
- HTTP sender observations by class: audit_alarm=60, authoritative_retrieval=40, command_ack_state=80, fault_injection=40, notification_delivery=40, peer_readiness=2440, polling_retrieval=1200, telemetry_publication=1200
- HTTP receiver lower bound observations by class: none observed

## Notification

| Metric | Valid / eligible | Mean | Median | P95 | Sample SD | Min | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| Acquisition (ms) | 20/20 | 43.70 | 40.00 | 62 | 12.43 | 32 | 86 |
| Detection (ms) | 20/20 | 2037.40 | 2037.50 | 2044 | 4.17 | 2031 | 2046 |
| Confirmation (ms) | 20/20 | 22.35 | 22.00 | 26 | 5.89 | 17 | 44 |
| Fault to confirmation (ms) | 20/20 | 2060.80 | 2059.00 | 2069 | 6.87 | 2050 | 2081 |
| Timely confirmation / E02 (ms) | 20/20 | 22.35 | 22.00 | 26 | 5.89 | 17 | 44 |
| Configuration (ms) | 20/20 | 9.40 | 9.00 | 11 | 2.64 | 8 | 20 |
| Trigger E2E (ms) | 20/20 | 60.60 | 59.00 | 69 | 6.95 | 50 | 81 |
| Notification receive diagnostic (ms) | 20/20 | 15.75 | 15.00 | 22 | 3.19 | 12 | 24 |
| HTTP attempts (complete counts) | 20/20 | 315 | 315.00 | 315 | 0.00 | 315 | 315 |

### Confirmation latency by outcome

| Metric | Valid / eligible | Mean | Median | P95 | Sample SD | Min | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| timely success: Confirmation (ms) | 20/20 | 22.35 | 22.00 | 26 | 5.89 | 17 | 44 |
| timely success: Fault to confirmation (ms) | 20/20 | 2060.80 | 2059.00 | 2069 | 6.87 | 2050 | 2081 |

### Diagnostics

- Controller confirmation without CONTROL_TIMEOUT: 20
- Acquisition (ms) Tukey-fence flags (retained): T26
- Confirmation (ms) Tukey-fence flags (retained): T15
- Fault to confirmation (ms) Tukey-fence flags (retained): T15
- Timely confirmation / E02 (ms) Tukey-fence flags (retained): T15
- Configuration (ms) Tukey-fence flags (retained): T15
- Trigger E2E (ms) Tukey-fence flags (retained): T15
- Notification receive diagnostic (ms) Tukey-fence flags (retained): T02, T22, T26
- HTTP: 20 complete, 0 incomplete; 0 unattributed in-window observations, 0 receiver records suppressed by sender preference.
- HTTP controller coverage: sender_complete=20
- HTTP cse coverage: sender_complete=20
- HTTP device coverage: sender_complete=20
- HTTP runner coverage: sender_complete=20
- HTTP sender observations by class: audit_alarm=60, authoritative_retrieval=1240, command_ack_state=80, fault_injection=40, notification_delivery=1240, peer_readiness=2440, telemetry_publication=1200
- HTTP receiver lower bound observations by class: none observed

## Paired differences (Notification − Polling)

Matched pairs: 20; setup failures outside the denominator: 0.

| Metric | Valid / eligible | Mean | Median | P95 | Sample SD | Min | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| Acquisition (ms) | 20/20 | -780.95 | -795.00 | -686 | 46.44 | -840 | -647 |
| Detection (ms) | 20/20 | -790.65 | -803.00 | -689 | 45.92 | -843 | -662 |
| Confirmation (ms) | 20/20 | -3.25 | -4.00 | -1 | 5.54 | -9 | 18 |
| Fault to confirmation (ms) | 20/20 | -793.90 | -808.00 | -692 | 46.00 | -849 | -668 |
| Timely confirmation / E02 (ms) | 20/20 | -3.25 | -4.00 | -1 | 5.54 | -9 | 18 |
| Configuration (ms) | 20/20 | -1.65 | -2.00 | 0 | 3.03 | -5 | 10 |
| Trigger E2E (ms) | 20/20 | -793.85 | -808.50 | -692 | 45.94 | -850 | -668 |
| HTTP attempts (complete counts) | 20/20 | 60 | 60.00 | 60 | 0.00 | 60 | 60 |

P95 is nearest-rank (with 20 valid values it is the second-largest). Sample SD uses n−1. Small samples make tails uncertain; do not generalize outside this setting. Negative paired differences favor lower Notification measurements; no condition is required to win.

HTTP statistics use complete attributed sender coverage. Receiver fallback is a lower bound and is never added to sender observations of the same direction. Setup and excluded traffic are separate:

- reset: sender=359
- startup: sender=240
- subscription: sender=100
- dashboard: none observed
- pre_admission_probe: sender=200

## Per-trial outcomes

| Trial | Pair | Mode | Outcome | Timeout | Revoked | Reason / issues |
|---|---|---|---|---|---|---|
| T01 | P01 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T02 | P01 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T03 | P02 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T04 | P02 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T05 | P03 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T06 | P03 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T07 | P04 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T08 | P04 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T09 | P05 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T10 | P05 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T11 | P06 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T12 | P06 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T13 | P07 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T14 | P07 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T15 | P08 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T16 | P08 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T17 | P09 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T18 | P09 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T19 | P10 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T20 | P10 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T21 | P11 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T22 | P11 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T23 | P12 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T24 | P12 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T25 | P13 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T26 | P13 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T27 | P14 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T28 | P14 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T29 | P15 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T30 | P15 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T31 | P16 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T32 | P16 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T33 | P17 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T34 | P17 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T35 | P18 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T36 | P18 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T37 | P19 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T38 | P19 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T39 | P20 | notification | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |
| T40 | P20 | polling | timely_success | False | False | Controller confirmation without CONTROL_TIMEOUT |

[Comparison plot](comparison.svg) · [Per-trial values](trials.json) · [Aggregate values](aggregate.json) · [Raw measurement diagnostics](measurements-raw.jsonl) · [Manifest and auxiliary evidence](analysis-inputs.json)
