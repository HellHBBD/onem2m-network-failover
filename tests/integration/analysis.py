"""Offline §7/§9 analysis of Contributor C's admitted runs (see --help)."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator

from analysis_evidence import (
    choice, control_events, http_counts, in_window, integer, normalize, require, text,
)
from analysis_report import aggregate, markdown, svg


SCHEMAS = Path(__file__).resolve().parents[2] / "docs/development/contracts/schemas"
DEADLINE_MS = 5_000
OTHER = "other_unresolved"
TIMED_OUT = "unresolved_after_timeout"
OUTPUT_RECEIPT = '.analysis-outputs.json'


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_trials(manifest):
    require(isinstance(manifest, dict) and choice(manifest.get("evidence_kind"), {"live", "synthetic"})
            and text(manifest.get("experiment_id")) and isinstance(manifest.get("trials"), list), "dataset")
    events = Draft202012Validator(read_json(SCHEMAS / "events-response.schema.json"))
    ids, runs = set(), set()
    for index, trial in enumerate(manifest["trials"]):
        where = f"dataset.trials[{index}]"
        require(isinstance(trial, dict) and all(text(trial.get(key)) for key in
                ("trial_id", "pair_id", "run_id", "scenario")) and integer(trial.get("order"))
                and choice(trial.get("condition"), {"polling", "notification"})
                and integer(trial.get("admitted_at_ms")) and integer(trial.get("window_end_ms"))
                and trial["window_end_ms"] > trial["admitted_at_ms"]
                 and "seed" in trial and (trial["seed"] is None or type(trial["seed"]) is int
                                          or text(trial["seed"])), where)
        require(trial["trial_id"] not in ids and trial["run_id"] not in runs, f"{where}: repeated trial/run ID")
        captured = trial.get("controller_events")
        require(captured is None or (isinstance(captured, dict) and integer(captured.get("requested_at_ms"))
                and events.is_valid({k: v for k, v in captured.items() if k != "requested_at_ms"})),
                f"{where}.controller_events")
        ids.add(trial["trial_id"])
        runs.add(trial["run_id"])
    return manifest["trials"]


def measurements(paths, trials):
    validator = Draft202012Validator(read_json(SCHEMAS / "measurement.schema.json"))
    by_run = defaultdict(list)
    raw = []
    for path, expected_source in paths:
        with path.open(encoding="utf-8") as stream:
            for line_no, line in enumerate(stream, 1):
                entry = {"input": path.name, "line": line_no}
                try:
                    row = json.loads(line)
                except ValueError:
                    entry.update(raw_text=line.rstrip("\n"), status="invalid_json")
                else:
                    entry["record"] = row
                    errors = sorted(validator.iter_errors(row), key=lambda err: (err.json_path, err.message))
                    if errors:
                        entry.update(status="schema_invalid", errors=[f"{err.json_path}: {err.message}" for err in errors])
                    elif row["source"] != expected_source:
                        entry.update(status="wrong_source")
                    elif row["run_id"] not in trials:
                        entry.update(status="unmatched_run")
                    elif not in_window(trials[row["run_id"]], row["timestamp_ms"]):
                        entry.update(status="outside_window")
                    else:
                        entry.update(status="in_window")
                        by_run[row["run_id"]].append(row)
                raw.append(entry)
    return by_run, raw


def pick(rows, stage, *, event=None, after=None):
    return min((row for row in rows if row["stage"] == stage
                and (event is None or row["event_id"] == event)
                and (after is None or row["timestamp_ms"] >= after)),
               key=lambda row: (row["timestamp_ms"], row["event_id"] or ""), default=None)


def elapsed(start, end, clock, start_name, end_name):
    if start is None or end is None:
        missing = [name for row, name in ((start, start_name), (end, end_name)) if row is None]
        return {"value": None, "reason": "missing " + ", ".join(missing)}
    keys = sorted({start["source"], end["source"]})
    if len(keys) > 1:
        keys.append("cross_process")
    reasons = [f"clock {'invalid' if key in clock else 'unknown'}: {key}" for key in keys if clock.get(key) is not True]
    value = end["timestamp_ms"] - start["timestamp_ms"]
    if value < 0:
        reasons.append("negative elapsed time")
    return {"value": None, "reason": "; ".join(reasons)} if reasons else {"value": value, "reason": None}


def decision(command_rows, sends, acks, gap, issues):
    """Classify one command from Controller records.

    CONTROL_TIMEOUT is the Controller's own monotonic §9 decision, so it alone separates late
    from timely (§7). Wall timestamps never do: when they contradict that record the result
    stays unresolved, and when latency is unavailable only the timing sample is lost.
    ``sends`` holds every COMMAND_SENT copy, so a conflicting copy cannot hide a contradiction.
    """
    timeout, confirmed, failed = (pick(command_rows, stage) for stage in
                                  ("CONTROL_TIMEOUT", "CONTROL_CONFIRMED", "CONTROL_FAILED"))
    result = confirmed or failed
    timed_out = timeout is not None
    unresolved = TIMED_OUT if timed_out else OTHER
    executions = {row["outcome"] for row in command_rows if row["stage"] == "COMMAND_EXECUTED"}
    execution_conflict = confirmed and "FAILED" in executions
    failure_conflict = failed and "OK" in executions
    if execution_conflict:
        issues.append('Device FAILED execution contradicts Controller confirmation')
    if failure_conflict:
        issues.append('Device successful execution contradicts Controller failure')
    # Each measured decision has one ACK event. §9 allows only a conflict to follow a
    # result, so a further transition from that point on revokes it.
    measured = sum(row is not None for row in (timeout, confirmed, failed))
    unmatched = len(acks) > measured
    if unmatched and result and sum(row["timestamp_ms"] >= result["timestamp_ms"] for row in acks) > 1:
        return unresolved, timed_out, True, "Controller conflict/revocation"
    if (execution_conflict or failure_conflict or (confirmed and failed)
            or (timeout and result and timeout["timestamp_ms"] > result["timestamp_ms"])):
        issues.append("contradictory Controller evidence")
        return unresolved, timed_out, False, issues[-1]
    # Recorded values are compared whether or not the clock is attested, so that omitting
    # the attestation cannot improve an outcome.
    latencies = [confirmed["timestamp_ms"] - row["timestamp_ms"] for row in sends] if confirmed else []
    if latencies and min(latencies) < 0:
        issues.append(f"evidence inconsistency: negative t4 - t2 ({min(latencies)} ms)")
        return unresolved, timed_out, False, issues[-1]
    if latencies and not timed_out and max(latencies) > DEADLINE_MS:
        issues.append(f"evidence inconsistency: t4 - t2 is {max(latencies)} ms, over {DEADLINE_MS} ms, "
                      "without CONTROL_TIMEOUT")
        return unresolved, timed_out, False, issues[-1]
    if unmatched:
        issues.append("Controller result transition without a matching measurement")
        return unresolved, timed_out, False, issues[-1]
    if result:
        if not gap and len(acks) < measured:
            gap = "Controller event history omits a measured decision"
        if gap:
            return unresolved, timed_out, False, f"revocation coverage incomplete: {gap}"
        if failed:
            return "confirmed_failure", timed_out, False, "Controller confirmed failed ACK + state"
        return (("late_success", True, False, "Controller confirmation after CONTROL_TIMEOUT") if timed_out else
                ("timely_success", False, False, "Controller confirmation without CONTROL_TIMEOUT"))
    if timed_out:
        return unresolved, True, False, "Controller timeout without confirmed outcome"
    return OTHER, False, False, "no Controller resolution evidence" if command_rows else "no command evidence"


def fault_attribution(trial, fault, first_sent, trigger_sent, trigger_detect, first,
                      command_id, trigger, evidence, groups):
    """Attribute a successful decision to the scripted fault, independently of timeliness."""
    if fault is None or trial['scenario'] != 'PERSISTENT':
        return 'missing', 'missing unambiguous PERSISTENT fault onset'
    clock = evidence.get('clock', {})
    # clock.controller is needed for latency values, not for this link; only a clock known to
    # be invalid breaks comparability.
    comparable = (clock.get('device') is True and clock.get('cross_process') is True
                  and clock.get('controller') is not False)
    # Use schema-admitted, Run-scoped copies for causal checks even when no
    # unique measurement can be selected for timing. Copies at one step are
    # not ordered against each other.
    keys = [('FAULT_INJECTED', None, None)]
    if first != trigger:
        keys.append(('TELEMETRY_SENT', first, None))
    keys.extend((('TELEMETRY_SENT', trigger, None), ('TELEMETRY_ACQUIRED', trigger, None),
                 ('FAULT_DETECTED', trigger, None), ('COMMAND_SENT', trigger, command_id),
                 ('COMMAND_EXECUTED', trigger, command_id), ('CONTROL_CONFIRMED', trigger, command_id)))
    chain = [groups.get(key, ()) for key in keys]
    latest = {}
    for step in chain:
        for row in step:
            source = row['source']
            if any(start > row['timestamp_ms'] and (clock.get(source) is not False if previous == source else comparable)
                   for previous, start in latest.items()):
                return 'invalid', 'correlated fault, telemetry, command, execution or confirmation is out of causal order'
        for row in step:
            source, timestamp = row['source'], row['timestamp_ms']
            latest[source] = max(latest.get(source, timestamp), timestamp)
    explicit = evidence.get('fault_attribution')
    if explicit and (explicit['command_id'], explicit['event_id']) == (command_id, trigger):
        return 'established', 'explicit fault-to-trigger-to-command trace'
    if comparable and first_sent and trigger_sent and trigger_detect:
        return 'established', 'matching post-onset Device trigger and Controller detection'
    return 'missing', 'missing comparable fault-to-trigger-to-command evidence or explicit causal trace'


def analyze_trial(trial, rows, evidence, attempts, input_issues):
    issues = [*input_issues, *evidence.get("evidence_issues", [])]
    groups = defaultdict(list)
    for row in rows:
        key = (row['stage'], None if row['stage'] == 'FAULT_INJECTED' else row['event_id'],
               row['command_id'])
        groups[key].append(row)
    rows = []
    conflicts = set()
    for key, copies in groups.items():
        unique = {tuple(sorted(row.items())) for row in copies}
        if len(unique) == 1:
            rows.append(copies[0])
            if len(copies) > 1:
                issues.append(f'{key[0]}: {len(copies) - 1} exact duplicate(s)')
        else:
            conflicts.add(key)
            issues.append(f'{key[0]}: conflicting records for event={key[1]}, command={key[2]}')
    acks, gap = control_events(trial)
    clock = evidence.get("clock", {})
    command_rows = [row for row in rows if row["command_id"] is not None]
    identities = ({(row["command_id"], row["event_id"]) for row in command_rows}
                  | {(key[2], key[1]) for key in conflicts if key[2] is not None})
    command_id = trigger = None
    if (len(identities) > 1 or any(key[2] is not None and key[0] != 'COMMAND_SENT' for key in conflicts)
            or (identities and {row["command_id"] for row in acks} - {command for command, _ in identities})):
        issues.append("conflicting command identities or outcome records")
        timed_out, revoked = any(key[0] == 'CONTROL_TIMEOUT' for key in groups), False
        outcome, reason = (TIMED_OUT if timed_out else OTHER), issues[-1]
        command_rows = []  # No join across contradictory identities.
    else:
        if identities:
            command_id, trigger = next(iter(identities))
        sends = groups.get(("COMMAND_SENT", trigger, command_id), ())
        outcome, timed_out, revoked, reason = decision(command_rows, sends, acks, gap, issues)

    # FAULT_INJECTED names the first affected telemetry; the contract lets it be null.
    affected = {row["event_id"] for row in groups.get(("FAULT_INJECTED", None, None), ())}
    affected = (affected | {evidence.get("first_affected_event_id")}) - {None}
    first = next(iter(affected)) if len(affected) == 1 else None
    first_reason = "missing Device first affected Event ID"
    if len(affected) > 1:
        first_reason = "conflicting first affected Event IDs"
        issues.append(first_reason)
    fault = pick(rows, "FAULT_INJECTED")
    detect = pick(rows, "FAULT_DETECTED", after=fault["timestamp_ms"]) if fault else None
    if any(key[0] == 'FAULT_DETECTED' for key in conflicts):
        detect = None  # Cannot show that any retained transition was the first post-onset detection.
    sent = pick(rows, "TELEMETRY_SENT", event=first) if first else None
    acq = pick(rows, "TELEMETRY_ACQUIRED", event=first) if first else None
    received = pick(rows, "TELEMETRY_RECEIVED", event=first) if first else None
    t2 = pick(command_rows, "COMMAND_SENT")
    t3 = pick(command_rows, "COMMAND_EXECUTED")
    t4 = pick(command_rows, "CONTROL_CONFIRMED")
    trigger_sent = pick(rows, "TELEMETRY_SENT", event=trigger) if trigger else None
    trigger_detect = pick(rows, 'FAULT_DETECTED', event=trigger) if trigger else None
    attribution = None
    if outcome in ('timely_success', 'late_success'):
        kind, detail = fault_attribution(trial, fault, sent, trigger_sent, trigger_detect, first,
                                         command_id, trigger, evidence, groups)
        attribution = {'status': kind, 'reason': detail}
        if kind != 'established':
            issues.append(detail)
            outcome, reason = (TIMED_OUT if timed_out else OTHER), detail
    endpoints = {
        "acquisition_ms": (sent, acq, "first affected t0", "first affected t_acq"),
        "detection_ms": (fault, detect, "t_fault", "post-onset t_detect"),
        "confirmation_ms": (t2, t4, "t2", "t4"),
        "fault_to_confirmation_ms": (fault, t4, "t_fault", "t4"),
        "configuration_ms": (t2, t3, "t2", "t3"),
        "trigger_e2e_ms": (trigger_sent, t4, "trigger t0", "t4"),
    }
    metrics = {name: elapsed(start, end, clock, begin, finish)
               for name, (start, end, begin, finish) in endpoints.items()}
    metrics["notification_diagnostic_ms"] = (elapsed(sent, received, clock, "first affected t0", "first affected t1")
                                               if trial["condition"] == "notification"
                                               else {"value": None, "reason": "not applicable to polling"})
    if not first:
        for name in ("acquisition_ms", "notification_diagnostic_ms"):
            if metrics[name]["reason"] != "not applicable to polling":
                metrics[name] = {"value": None, "reason": first_reason}
    invalid_confirmation = ('contradictory execution or Controller evidence' if any(
                            issue in issues for issue in ('contradictory Controller evidence',
                                                         'Device FAILED execution contradicts Controller confirmation'))
                            else attribution['reason'] if attribution and attribution['status'] != 'established'
                             else None)
    if invalid_confirmation:
        for name in ("confirmation_ms", "fault_to_confirmation_ms", "trigger_e2e_ms"):
            metrics[name] = {"value": None, "reason": invalid_confirmation}
    if attribution and attribution['status'] == 'invalid':
        metrics['configuration_ms'] = {'value': None, 'reason': attribution['reason']}
    if outcome in ("timely_success", "late_success") and metrics["confirmation_ms"]["value"] is None:
        issues.append(f"invalid timing: {metrics['confirmation_ms']['reason']}")
    metrics["timely_confirmation_ms"] = (metrics["confirmation_ms"] if outcome == "timely_success"
                                          else {"value": None, "reason": "not a timely success"})
    return {
        **trial, "command_id": command_id, "trigger_event_id": trigger, "first_affected_event_id": first,
        "outcome": outcome, "outcome_reason": reason, "timeout": timed_out, "revoked": revoked,
        'fault_attribution': attribution,
        "issues": issues, "clock": clock, "controller_event_gap": gap,
        "timestamps_ms": {name: row["timestamp_ms"] if row else None for name, row in {
            "t_fault": fault, "t0": sent, "t1": received if trial["condition"] == "notification" else None,
            "t_acq": acq, "t_detect": detect, "t2": t2, "t3": t3, "t4": t4, "trigger_t0": trigger_sent,
        }.items()},
        "detection_event_id": detect["event_id"] if detect else None,
        "controller_transitions_in_window": acks, "metrics": metrics,
        "http": http_counts(trial, evidence, attempts),
    }


def dumps(data):
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=True)


def publish(output, artifacts, inputs, regenerate):
    files = {name: (content.rstrip('\n') + '\n' if content else '').encode('utf-8')
             for name, content in artifacts.items()}
    receipt = {name: sha256(content).hexdigest() for name, content in files.items()}
    files[OUTPUT_RECEIPT] = (dumps(receipt) + '\n').encode('utf-8')
    require(not output.is_symlink(), 'output directory cannot be a symlink')
    for name in files:
        target = output / name
        require(not target.is_symlink() and all(target.resolve() != path
                and not (target.exists() and target.samefile(path)) for path in inputs),
                f'output collision with an input or symlink: {name}')
    if regenerate:
        marker = output / OUTPUT_RECEIPT
        require(marker.is_file(), 'regeneration requires the analysis output receipt')
        previous = read_json(marker)
        require(isinstance(previous, dict) and previous.keys() == artifacts.keys(),
                'invalid analysis output receipt')
        for name, checksum in previous.items():
            target = output / name
            require(target.is_file() and sha256(target.read_bytes()).hexdigest() == checksum,
                    f'output is missing or no longer matches the analysis receipt: {name}')
        with TemporaryDirectory(dir=output) as staging:
            for name, content in files.items():
                (Path(staging) / name).write_bytes(content)
            for name in files:
                os.replace(Path(staging) / name, output / name)
    else:
        output.mkdir(parents=True, exist_ok=True)
        require(not any(output.iterdir()), 'output directory must be empty; see --regenerate')
        for name, content in files.items():
            with (output / name).open('xb') as stream:
                stream.write(content)


def analyze(dataset, device, controller, evidence, output, *, regenerate=False):
    manifest = read_json(dataset)
    require("design" not in (manifest.get("protocol") or {}),
            "dataset: a supplementary dataset is analysed by supplementary.py, not with the paired trials")
    trials = manifest_trials(manifest)
    run_index = {trial["run_id"]: trial for trial in trials}
    evidence_data = read_json(evidence) if evidence is not None else {}
    evidence_runs, external = normalize(evidence_data)
    _, attempts = normalize({'http_attempts': [*external, *(
        row for trial in [*trials, *manifest.get('setup_failures', [])]
        for row in trial.get('runner_http_attempts', []))]})
    rows, raw = measurements(((device, "device"), (controller, "controller")), run_index)
    input_issues = defaultdict(Counter)
    for entry in raw:
        record = entry.get("record")
        if (entry["status"] in {"schema_invalid", "wrong_source"} and isinstance(record, dict)
                and text(record.get("run_id"))):
            input_issues[record["run_id"]][entry["status"]] += 1
    analyzed = [analyze_trial(trial, rows[trial["run_id"]], evidence_runs.get(trial["run_id"], {}), attempts,
                              [f"{status}: {count} raw measurement(s)" for status, count in
                               sorted(input_issues[trial["run_id"]].items())]) for trial in trials]
    summary = aggregate(manifest, analyzed, attempts, Counter(entry["status"] for entry in raw))
    summary["unmatched_evidence_run_ids"] = sorted(evidence_runs.keys() - run_index.keys())
    summary["inputs"] = {k: v.name if v is not None else None for k, v in
                         {"dataset": dataset, "device": device, "controller": controller, "evidence": evidence}.items()}
    artifacts = {
        "trials.json": dumps({"evidence_kind": manifest["evidence_kind"], "experiment_id": manifest["experiment_id"],
                              "trials": analyzed}),
        "aggregate.json": dumps(summary),
        "report.md": markdown(summary, analyzed),
        "comparison.svg": svg(summary, analyzed),
        "measurements-raw.jsonl": "\n".join(json.dumps(entry, sort_keys=True) for entry in raw),
        "analysis-inputs.json": dumps({"dataset": manifest, "evidence": evidence_data}),
    }
    inputs = {path.resolve() for path in (dataset, device, controller, evidence) if path is not None}
    publish(output, artifacts, inputs, regenerate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path, help="runner dataset.json manifest")
    parser.add_argument("--device", required=True, type=Path, help="sanitized Device measurement JSONL")
    parser.add_argument("--controller", required=True, type=Path, help="sanitized Controller measurement JSONL")
    parser.add_argument("--evidence", type=Path, help="optional sanitized analysis-evidence JSON")
    parser.add_argument("--out-dir", required=True, type=Path, help="directory for generated artifacts")
    parser.add_argument('--regenerate', action='store_true', help='replace only outputs verified by the analysis receipt')
    args = parser.parse_args()
    try:
        analyze(args.dataset, args.device, args.controller, args.evidence, args.out_dir, regenerate=args.regenerate)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"analysis: {exc}\n")


if __name__ == "__main__":
    main()
