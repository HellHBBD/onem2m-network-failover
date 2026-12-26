"""Contributor C's local normalization of already-sanitized evidence.

Pass one JSON object with optional ``runs`` (keyed by Run ID) and
``http_attempts`` (a list). For each run, all of these entries are optional:

* ``first_affected_event_id``: fallback for a Device ``FAULT_INJECTED`` record
  whose ``event_id`` is null; otherwise the analysis reads that record. Supply
  the Device-identified first affected Event ID, including if its POST failed.
  Do not derive it from Controller observations. A disagreement is reported.
* ``clock``: booleans ``device`` and ``controller`` for within-process wall
  timestamps; ``cross_process`` additionally attests comparability. Omit an
  unknown flag; use false for a known-invalid clock. ``controller`` is needed
  for ``t4 - t2`` values, not for the timely/late classification (CONTRACT §7).
* ``fault_attribution``: optional ``{command_id, event_id}`` normalized from
  an independently correlated trace linking this Run's actual scripted fault
  to the triggering observation and command. Use when wall clocks cannot
  establish that link; matching IDs alone do not justify this attestation.
* ``http_coverage``: runner/device/controller/cse mapped to sender_complete,
  partial, receiver_only, or missing. Complete attests logging of all in-scope
  outbound attempts by the actor, including retries and attempts with no reply.
* ``evidence_issues``: reasons for values that ``build_evidence.py`` left out;
  the analysis lists them with the trial.

``build_evidence.py`` writes this object for live trials. Its extra top-level keys
describe the build and are not evaluated.

§9 decisions are not supplied here: they come from the Controller measurement
log, and conflicts/revocations from the ``/api/events`` response the runner saves
in each dataset trial as ``controller_events`` (see ``control_events`` below).

An HTTP attempt record has ``attempt_id``, ``run_id`` (null if unattributed),
``started_at_ms``, ``sender``, ``receiver``, ``observation`` (sender/receiver),
``class`` (HTTP_CLASSES below), and ``scope`` (SCOPES below). Use a distinct ID
per actual send, reused by the receiver when correlated. Supply only receiver
observations known to belong to the window by request start; responses,
logical calls, and skipped ticks are not attempts. Pass only sanitized inputs:
the output retains raw records, including rejected measurement lines.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone


ACTORS = {"runner", "device", "controller", "cse"}
HTTP_CLASSES = {
    "telemetry_publication", "polling_retrieval", "notification_delivery",
    "authoritative_retrieval", "command_ack_state", "reconciliation",
    "fault_injection", "peer_readiness", "audit_alarm", "other",
}
SCOPES = {"trial", "reset", "startup", "subscription", "dashboard", "pre_admission_probe"}
EVENTS_CAP = 200  # /api/events maximum; a full page may have dropped older rows.
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def require(ok, where):
    if not ok:
        raise ValueError(f"invalid {where}")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def integer(value):
    return type(value) is int and value >= 0


def choice(value, options):
    return isinstance(value, str) and value in options


def in_window(trial, timestamp):
    return trial["admitted_at_ms"] <= timestamp < trial["window_end_ms"]


def normalize(data):
    """Validate optional evidence; omitted sections are explicitly unknown downstream."""
    require(isinstance(data, dict), "evidence object")
    runs = data.get("runs", {})
    attempts = data.get("http_attempts", [])
    require(isinstance(runs, dict) and isinstance(attempts, list), "evidence runs/http_attempts")
    for run_id, run in runs.items():
        where = f"evidence.runs[{run_id!r}]"
        require(text(run_id) and isinstance(run, dict), where)
        if "first_affected_event_id" in run:
            require(text(run["first_affected_event_id"]), f"{where}.first_affected_event_id")
        if "clock" in run:
            clock = run["clock"]
            require(isinstance(clock, dict) and all(
                key in {"device", "controller", "cross_process"} and type(value) is bool
                for key, value in clock.items()), f"{where}.clock")
        if 'fault_attribution' in run:
            trace = run['fault_attribution']
            require(isinstance(trace, dict) and all(text(trace.get(k)) for k in ('command_id', 'event_id')),
                    f'{where}.fault_attribution')
        require("controller" not in run, f"{where}.controller: decisions are read from Controller "
                "measurements and the dataset's controller_events, not from this file")
        if "evidence_issues" in run:
            require(isinstance(run["evidence_issues"], list) and all(map(text, run["evidence_issues"])),
                    f"{where}.evidence_issues")
        if "http_coverage" in run:
            coverage = run["http_coverage"]
            require(isinstance(coverage, dict) and all(
                actor in ACTORS and choice(status, {"sender_complete", "partial", "receiver_only", "missing"})
                for actor, status in coverage.items()), f"{where}.http_coverage")

    unique = {}
    for index, row in enumerate(attempts):
        where = f"evidence.http_attempts[{index}]"
        require(isinstance(row, dict) and text(row.get("attempt_id"))
                and choice(row.get("observation"), {"sender", "receiver"})
                and choice(row.get("sender"), ACTORS) and text(row.get("receiver"))
                and integer(row.get("started_at_ms")) and "run_id" in row
                and (row["run_id"] is None or text(row["run_id"]))
                and choice(row.get("class"), HTTP_CLASSES) and choice(row.get("scope"), SCOPES), where)
        key = (row["sender"], row["receiver"], row["attempt_id"], row["observation"])
        require(key not in unique or unique[key] == row, f"{where}: conflicting duplicate attempt")
        unique[key] = row
    for key, row in unique.items():
        if row['observation'] == 'receiver' and (sender := unique.get((*key[:3], 'sender'))):
            require(all(row[k] == sender[k] for k in ('class', 'scope'))
                    and (None in (row['run_id'], sender['run_id']) or row['run_id'] == sender['run_id']),
                    'evidence.http_attempts: conflicting correlated attempt identity')
    # Sender wins for a correlated attempt even if its receiver observed it in a
    # different window. Retain the original evidence separately for diagnosis.
    return runs, [row for key, row in unique.items()
                  if row["observation"] == "sender" or (*key[:3], "sender") not in unique]


def control_events(trial):
    """Return in-window §9 result transitions and why their coverage is incomplete, if it is.

    CONTRACT §5 projects every §9 result transition as an ACK event. Its message text is
    not specified, so only the type, command, and time are used.
    """
    captured = trial.get("controller_events")
    if captured is None:
        return [], "no Controller event history was captured after the window"
    if captured["run_id"] != trial["run_id"] or any(row["run_id"] != trial["run_id"] for row in captured["items"]):
        return [], "Controller event history belongs to another Run"
    rows = [{**row, "timestamp_ms": (datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")) - EPOCH)
             // timedelta(milliseconds=1)} for row in captured["items"] if row["type"] == "ACK"]
    gap = None
    if captured["requested_at_ms"] < trial["window_end_ms"]:
        gap = "Controller event history was captured before the window ended"
    elif len(captured["items"]) >= EVENTS_CAP:
        gap = "Controller event history may be truncated"
    return [row for row in rows if in_window(trial, row["timestamp_ms"])], gap


def http_counts(trial, evidence, attempts):
    coverage = {actor: evidence.get("http_coverage", {}).get(actor, "missing")
                for actor in sorted(ACTORS)}
    directions = defaultdict(list)
    unattributed = []
    dashboard = 0
    for row in attempts:
        if not in_window(trial, row["started_at_ms"]):
            continue
        if row["scope"] == "dashboard":
            dashboard += 1
        if row["scope"] != "trial":
            continue
        if row["run_id"] == trial["run_id"]:
            directions[row["sender"], row["receiver"]].append(row)
        else:
            # A different or absent Run ID in this window may signal leftover
            # traffic or ambiguous attribution. Do not credit it to this trial.
            unattributed.append(row)
    injection_rows = [row for row in directions.get(('runner', 'controller'), [])
                      if row['class'] == 'fault_injection']
    not_sent_conflict = trial.get('injection_dispatch') == 'NOT_SENT' and bool(injection_rows)
    if not_sent_conflict:
        coverage['runner'] = 'partial'
    dispatch_gap = (trial.get('injection_dispatch') in {'INTENT', 'UNCERTAIN'}
                    or (not trial.get('injection_dispatch')
                        and trial.get('runner_state') == 'INTERRUPTED_OR_IN_PROGRESS'))
    dispatch_evidence = None
    if dispatch_gap or trial.get('injection_dispatch') == 'ACKNOWLEDGED':
        if len(injection_rows) == 1 and injection_rows[0]['observation'] == 'sender':
            dispatch_evidence = 'sender_observed'
        else:
            dispatch_evidence = ('receiver_lower_bound' if len(injection_rows) == 1 else 'unresolved')
            coverage['runner'] = 'partial'
    sender_count, receiver_count = Counter(), Counter()
    suppressed_receivers = 0
    for (actor, target), rows in directions.items():
        sender = [row for row in rows if row["observation"] == "sender"]
        receiver = [row for row in rows if row["observation"] == "receiver"]
        if not_sent_conflict and (actor, target) == ('runner', 'controller'):
            # Unrelated sender records in this direction cannot erase the
            # receiver-only evidence that disproves the dispatch declaration.
            if not any(row['class'] == 'fault_injection' for row in sender):
                receiver_count.update(row['class'] for row in receiver if row['class'] == 'fault_injection')
                receiver = [row for row in receiver if row['class'] != 'fault_injection']
        if sender or coverage[actor] == "sender_complete":
            sender_count.update(row["class"] for row in sender)
            suppressed_receivers += len(receiver)
        else:
            receiver_count.update(row["class"] for row in receiver)
    observed = sum(sender_count.values()) + sum(receiver_count.values())
    complete = (all(value == "sender_complete" for value in coverage.values())
                and not unattributed and not suppressed_receivers)
    return {
        "coverage": coverage, "complete": complete,
        'interrupted_dispatch_evidence': dispatch_evidence if dispatch_gap else None,
        'acknowledged_dispatch_evidence': dispatch_evidence if trial.get('injection_dispatch') == 'ACKNOWLEDGED' else None,
        'not_sent_dispatch_conflict': not_sent_conflict,
        "count": observed if complete else None,
        "observed_lower_bound": observed if observed or complete else None,
        "sender_by_class": dict(sorted(sender_count.items())),
        "receiver_lower_bound_by_class": dict(sorted(receiver_count.items())),
        "suppressed_receiver_records": suppressed_receivers,
        "unattributed_attempts": unattributed,
        "dashboard_observations_in_window": dashboard,
    }
