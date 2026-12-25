"""Trial-weighted summaries and dependency-free report rendering."""

from collections import Counter, defaultdict
from html import escape
from statistics import mean, median, stdev


CONDITIONS = ("polling", "notification")
OUTCOMES = ("timely_success", "late_success", "confirmed_failure", "unresolved_after_timeout", "other_unresolved")
METRICS = {
    "acquisition_ms": "Acquisition (ms)", "detection_ms": "Detection (ms)",
    "confirmation_ms": "Confirmation (ms)", "fault_to_confirmation_ms": "Fault to confirmation (ms)",
    "timely_confirmation_ms": "Timely confirmation / E02 (ms)",
    "configuration_ms": "Configuration (ms)", "trigger_e2e_ms": "Trigger E2E (ms)",
    "notification_diagnostic_ms": "Notification receive diagnostic (ms)",
    "http_count": "HTTP attempts (complete counts)",
}
PAIRED = tuple(key for key in METRICS if key != "notification_diagnostic_ms")
SLOT_FIELDS = ('trial_id', 'pair_id', 'order', 'condition', 'scenario', 'seed')


def schedule_deviations(schedule, trials):
    """Check the actual chronological admission prefix against the declared slots."""
    if not isinstance(schedule, list) or len(schedule) != 40:
        return ['Missing or invalid predeclared 40-slot schedule']
    if any(not isinstance(slot, dict) or not all(k in slot for k in SLOT_FIELDS)
           or not all(isinstance(slot[k], str) and slot[k] for k in ('trial_id', 'pair_id'))
           or type(slot['order']) is not int or slot['order'] != n
           or slot['condition'] not in CONDITIONS or slot['scenario'] != 'PERSISTENT'
           for n, slot in enumerate(schedule, 1)):
        return ['Invalid predeclared slot identities or conditions']
    if len({slot['trial_id'] for slot in schedule}) != 40:
        return ['Duplicate predeclared trial ID']
    pairs, first = set(), None
    for a, b in zip(schedule[::2], schedule[1::2]):
        if (a['pair_id'] != b['pair_id'] or a['pair_id'] in pairs
                or a['condition'] == b['condition'] or a['condition'] == first or a['seed'] != b['seed']):
            return ['Invalid predeclared consecutive pairs or first-condition alternation']
        pairs.add(a['pair_id'])
        first = a['condition']
    actual = sorted(trials, key=lambda t: (t['admitted_at_ms'], t['trial_id']))
    return [f"{trial['trial_id']}: admission does not match declared slot {index + 1}"
            for index, trial in enumerate(actual)
            if index >= len(schedule) or any(trial[key] != schedule[index][key] for key in SLOT_FIELDS)]


def stats(samples, eligible):
    values = sorted(samples)
    n = len(values)
    return {
        "n": n, "eligible": eligible, "coverage": n / eligible if eligible else None,
        "mean": mean(values) if n else None, "median": median(values) if n else None,
        "p95": values[(95 * n + 99) // 100 - 1] if n else None,
        "sample_stdev": stdev(values) if n > 1 else None,
        "min": values[0] if n else None, "max": values[-1] if n else None,
    }


def sample(trial, key):
    return trial["http"]["count"] if key == "http_count" else trial["metrics"][key]["value"]


def distribution(records, key):
    samples = [(trial["trial_id"], sample(trial, key)) for trial in records if sample(trial, key) is not None]
    values = sorted(value for _, value in samples)
    result = stats(values, len(records))
    result["extreme_trials"] = {edge: [trial_id for trial_id, value in samples if value == result[edge]]
                                for edge in ("min", "max")}
    result["outlier_trials"] = []
    if len(values) >= 4:
        mid = len(values) // 2
        q1, q3 = median(values[:mid]), median(values[-mid:])
        margin = 1.5 * (q3 - q1)
        result["outlier_trials"] = [trial_id for trial_id, value in samples if not q1 - margin <= value <= q3 + margin]
    return result


def pairing(trials):
    pairs = defaultdict(list)
    deviations = []
    previous = None
    max_end = -1
    for trial in sorted(trials, key=lambda row: (row["admitted_at_ms"], row["trial_id"])):
        pairs[trial["pair_id"]].append(trial)
        trial_id = trial["trial_id"]
        if trial["window_end_ms"] - trial["admitted_at_ms"] != 60_000:
            deviations.append(f"{trial_id}: window is not 60 seconds")
        if trial["scenario"] != "PERSISTENT":
            deviations.append(f"{trial_id}: scenario is not PERSISTENT")
        if trial["http"]["dashboard_observations_in_window"]:
            deviations.append(f"{trial_id}: Dashboard refresh traffic observed during trial")
        if trial["admitted_at_ms"] < max_end:
            deviations.append(f"{trial_id}: overlapping observation windows")
        max_end = max(max_end, trial["window_end_ms"])
    first_counts = Counter()
    matched = {}
    for pair_id, rows in pairs.items():
        if len(rows) == 1:  # A valid interrupted prefix may end halfway through a pair.
            continue
        if len(rows) != 2 or {row["condition"] for row in rows} != set(CONDITIONS):
            deviations.append(f"{pair_id}: expected one trial per condition")
            continue
        first, second = rows
        first_counts[first["condition"]] += 1
        if first["order"] >= second["order"]:
            deviations.append(f"{pair_id}: order does not match admission order")
        if first["condition"] == previous:
            deviations.append(f"{pair_id}: first condition did not alternate")
        previous = first["condition"]
        if first["seed"] != second["seed"] or first["scenario"] != second["scenario"]:
            deviations.append(f"{pair_id}: scenario/seed mismatch; excluded from paired statistics")
            continue
        matched[pair_id] = {row["condition"]: row for row in rows}
    return pairs, matched, first_counts, deviations


def aggregate(manifest, trials, attempts, measurement_status):
    groups = {}
    for mode in CONDITIONS:
        records = [trial for trial in trials if trial["condition"] == mode]
        outcomes = Counter(trial["outcome"] for trial in records)
        metrics = {}
        for name in METRICS:
            eligible = records
            if name == "timely_confirmation_ms":
                eligible = [trial for trial in records if trial["outcome"] == "timely_success"]
            if name == "notification_diagnostic_ms" and mode == "polling":
                eligible = []
            metrics[name] = distribution(eligible, name)
            if name != "http_count":
                metrics[name]["missing_reasons"] = dict(Counter(trial["metrics"][name]["reason"]
                    for trial in eligible if sample(trial, name) is None))
        breakdown = defaultdict(list)
        for trial in records:
            bucket = "revoked" if trial["revoked"] else trial["outcome"]
            breakdown[bucket].append(trial)
        traffic = {key: Counter() for key in ("sender_by_class", "receiver_lower_bound_by_class")}
        gaps = defaultdict(Counter)
        for trial in records:
            for key, counts in traffic.items():
                counts.update(trial["http"][key])
            for actor, status in trial["http"]["coverage"].items():
                gaps[actor][status] += 1
        groups[mode] = {
            "admitted": len(records), "outcomes": {name: outcomes[name] for name in OUTCOMES},
            "timely_success_rate": outcomes["timely_success"] / len(records) if records else None,
            "timeouts": sum(trial["timeout"] for trial in records), "revoked": sum(trial["revoked"] for trial in records),
            "outcome_reasons": dict(Counter(trial["outcome_reason"] for trial in records)),
            "metrics": metrics,
            "confirmation_by_outcome": {key: {name: distribution(items, name) for name in
                                               ("confirmation_ms", "fault_to_confirmation_ms")}
                                        for key, items in breakdown.items()},
            "http": {"complete_trials": metrics["http_count"]["n"],
                     "incomplete_trials": len(records) - metrics["http_count"]["n"],
                     "coverage_by_actor": gaps, **traffic,
                     "unattributed_in_window": sum(len(trial["http"]["unattributed_attempts"]) for trial in records),
                     "suppressed_receiver_records": sum(trial["http"]["suppressed_receiver_records"] for trial in records)},
        }

    pairs, matched, first_counts, deviations = pairing(trials)
    schedule_issues = schedule_deviations(manifest.get('schedule'), trials)
    deviations = schedule_issues + deviations
    paired = {}
    for key in PAIRED:
        values = {}
        eligible = 0
        for pair_id, pair in matched.items():
            p, n = (pair[mode] for mode in CONDITIONS)
            if key == "timely_confirmation_ms" and any(t["outcome"] != "timely_success" for t in (p, n)):
                continue
            eligible += 1
            pv, nv = sample(p, key), sample(n, key)
            if pv is not None and nv is not None:
                values[pair_id] = nv - pv
        paired[key] = {**stats(values.values(), eligible), "differences_by_pair": values}

    notification = groups["notification"]
    e02 = notification["metrics"]["timely_confirmation_ms"]
    e01_status = ("INCOMPLETE" if notification["admitted"] != 20 else
                  "TARGET_MET" if notification["outcomes"]["timely_success"] >= 19 else "TARGET_NOT_MET")
    e02_status = ("NOT_EVALUABLE" if not e02["n"] else "PARTIAL" if e02["n"] < e02["eligible"] else
                  "INCOMPLETE" if notification["admitted"] != 20 else
                  "TARGET_MET" if e02["p95"] <= 3_000 else "TARGET_NOT_MET")
    if any(trial["condition"] == "notification" and (trial["scenario"] != "PERSISTENT" or
           trial["window_end_ms"] - trial["admitted_at_ms"] != 60_000) for trial in trials):
        e01_status = "PROTOCOL_DEVIATION"
        if e02_status in {"TARGET_MET", "TARGET_NOT_MET"}:
            e02_status = "PROTOCOL_DEVIATION"
    e04_status = ("PROTOCOL_DEVIATION" if schedule_issues else
                  "INCOMPLETE" if len(pairs) != 20 or any(groups[mode]["admitted"] != 20 for mode in CONDITIONS)
                  else "PROTOCOL_DEVIATION" if deviations else "MANIFEST_CHECKS_MET")
    rehearsal = manifest.get("purpose") == "rehearsal"
    label = "SYNTHETIC_ONLY" if manifest["evidence_kind"] != "live" else "REHEARSAL_ONLY" if rehearsal else None
    return {
        "purpose": manifest.get("purpose"),
        "experiment_id": manifest["experiment_id"], "evidence_kind": manifest["evidence_kind"],
        "conditions": groups, "paired_notification_minus_polling": paired, "matched_pairs": len(matched),
        "pair_ids": list(pairs), "first_condition_counts": dict(first_counts), "manifest_deviations": deviations,
        "acceptance": {key: {"status": label or status, "computed_status": status}
                       for key, status in {"E01": e01_status, "E02": e02_status, "E04": e04_status}.items()},
        "measurement_status": dict(measurement_status),
        "setup_failures": manifest.get("setup_failures"),
        "non_trial_http_evidence": {scope: dict(Counter(row["observation"] for row in attempts if row["scope"] == scope))
                                    for scope in ("reset", "startup", "subscription", "dashboard", "pre_admission_probe")},
    }


def cell(value):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ").replace("<", "&lt;")


def stat_row(label, row):
    return "| " + " | ".join([label, f"{row['n']}/{row['eligible']}"] + [cell(row[key]) for key in
                             ("mean", "median", "p95", "sample_stdev", "min", "max")]) + " |"


def markdown(summary, trials):
    kind = summary["evidence_kind"].upper()
    rehearsal = summary["purpose"] == "rehearsal"
    if rehearsal:
        kind = f"REHEARSAL ({kind})"
    lines = [f"# {kind} comparison: {cell(summary['experiment_id'])}", ""]
    if rehearsal:
        lines += ["**Rehearsal data — not part of the formal experiment.**", ""]
    if summary["evidence_kind"] == "synthetic":
        lines += ["**Synthetic data — not acceptance or live experiment evidence.**", ""]
    lines += ["## Acceptance indicators", ""]
    for key, result in summary["acceptance"].items():
        computed = f" (calculated: {result['computed_status']})" if result["status"].endswith("_ONLY") else ""
        lines.append(f"- **{key}: {result['status']}**{computed}")
    lines += ["", "E01 uses all admitted Notification trials (19 of 20 required). E02 uses timely successes "
              "with valid confirmation timings (P95 ≤3000 ms); incomplete timing coverage is partial. "
              "E04 checks the manifest structure, not unrecorded deployment controls or instrumentation.", ""]
    lines += ["| Outcome | Polling | Notification |", "|---|---:|---:|"]
    groups = summary["conditions"]
    outcome_rows = [("Admitted", [groups[m]["admitted"] for m in CONDITIONS])]
    outcome_rows += [(name.replace("_", " "), [groups[m]["outcomes"][name] for m in CONDITIONS]) for name in OUTCOMES]
    outcome_rows += [(key, [groups[m][key] for m in CONDITIONS]) for key in ("timeouts", "revoked")]
    outcome_rows += [("Timely success rate", [f"{rate:.1%}" if rate is not None else None for rate in
                                              (groups[m]["timely_success_rate"] for m in CONDITIONS)])]
    lines += [f"| {name} | {cell(p)} | {cell(n)} |" for name, (p, n) in outcome_rows]
    lines += ["", "Timeout is an overlapping flag. In-window revocation removes a confirmed outcome; its original "
              "timing remains diagnostic. Comparison confirmation metrics include recorded first confirmations "
              "regardless of final outcome when valid; E02 is separate.", ""]
    header = ["| Metric | Valid / eligible | Mean | Median | P95 | Sample SD | Min | Max |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for mode, group in groups.items():
        lines += [f"## {mode.title()}", "", *header]
        lines += [stat_row(label, group["metrics"][key]) for key, label in METRICS.items()]
        lines += ["", "### Confirmation latency by outcome", "", *header]
        for bucket, values in sorted(group["confirmation_by_outcome"].items()):
            lines += [stat_row(f"{bucket.replace('_', ' ')}: {METRICS[key]}", row) for key, row in values.items()]
        lines += ["", "### Diagnostics", ""]
        lines += [f"- {cell(reason)}: {count}" for reason, count in sorted(group["outcome_reasons"].items())]
        for key, label in METRICS.items():
            info = group["metrics"][key]
            if info.get("missing_reasons"):
                lines.append(f"- {label} missing: " + "; ".join(f"{cell(reason)} ({n})" for reason, n in
                                                                  sorted(info["missing_reasons"].items())))
            if info["outlier_trials"]:
                lines.append(f"- {label} Tukey-fence flags (retained): " + ", ".join(map(cell, info["outlier_trials"])))
        http = group["http"]
        lines += [f"- HTTP: {http['complete_trials']} complete, {http['incomplete_trials']} incomplete; "
                  f"{http['unattributed_in_window']} unattributed in-window observations, "
                  f"{http['suppressed_receiver_records']} receiver records suppressed by sender preference."]
        for actor, counts in sorted(http["coverage_by_actor"].items()):
            lines.append(f"- HTTP {actor} coverage: " + ", ".join(f"{status}={n}" for status, n in sorted(counts.items())))
        for key, name in (("sender_by_class", "sender"), ("receiver_lower_bound_by_class", "receiver lower bound")):
            lines.append(f"- HTTP {name} observations by class: " + (", ".join(f"{k}={v}" for k, v in
                         sorted(http[key].items())) or "none observed"))
        lines.append("")

    setup = summary["setup_failures"]
    setup_count = str(len(setup)) if isinstance(setup, list) else "not reported"
    lines += ["## Paired differences (Notification − Polling)", "",
              f"Matched pairs: {summary['matched_pairs']}; setup failures outside the denominator: {setup_count}.",
              "", *header]
    lines += [stat_row(METRICS[key], summary["paired_notification_minus_polling"][key]) for key in PAIRED]
    lines += ["", "P95 is nearest-rank (with 20 valid values it is the second-largest). Sample SD uses n−1. "
              "Small samples make tails uncertain; do not generalize outside this setting. "
              "Negative paired differences favor lower Notification measurements; no condition is required to win.", "",
              "HTTP statistics use complete attributed sender coverage. Receiver fallback is a lower bound and is "
              "never added to sender observations of the same direction. Setup and excluded traffic are separate:", ""]
    for scope, counts in summary["non_trial_http_evidence"].items():
        lines.append(f"- {scope}: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none observed"))
    if summary["manifest_deviations"]:
        lines += ["", "### Manifest deviations", ""] + [f"- {cell(item)}" for item in summary["manifest_deviations"]]
    lines += ["", "## Per-trial outcomes", "", "| Trial | Pair | Mode | Outcome | Timeout | Revoked | Reason / issues |",
              "|---|---|---|---|---|---|---|"]
    for trial in trials:
        fields = [trial[k] for k in ("trial_id", "pair_id", "condition", "outcome", "timeout", "revoked")]
        fields.append("; ".join([trial["outcome_reason"], *trial["issues"]]))
        lines.append("| " + " | ".join(map(cell, fields)) + " |")
    lines += ["", "[Comparison plot](comparison.svg) · [Per-trial values](trials.json) · "
              "[Aggregate values](aggregate.json) · [Raw measurement diagnostics](measurements-raw.jsonl) · "
              "[Manifest and auxiliary evidence](analysis-inputs.json)"]
    return "\n".join(lines)


def svg(summary, trials):
    """Plot individual trial values on a shared scale per endpoint."""
    keys = ("acquisition_ms", "detection_ms", "confirmation_ms", "fault_to_confirmation_ms",
            "timely_confirmation_ms", "http_count")
    label = "REHEARSAL " if summary["purpose"] == "rehearsal" else ""
    title = escape(f"{label}{summary['evidence_kind'].upper()} comparison: {summary['experiment_id']}")
    height = 56 + 108 * len(keys)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 780 {height}" role="img" '
             'aria-labelledby="title desc">', f'<title id="title">{title}</title>',
             '<desc id="desc">Per-trial dot plots for six metrics, with each condition in a separate lane. '
             'Missing data is not shown as zero.</desc>',
             '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="sans-serif" font-size="13" fill="#202832">',
             f'<text x="20" y="25" font-weight="bold">{title}</text>',
             '<text x="20" y="45">Dots: observed values · outlines: revoked · see report for coverage</text>']
    for index, key in enumerate(keys):
        y = 70 + 108 * index
        points = [(trial, sample(trial, key)) for trial in trials if sample(trial, key) is not None]
        upper = max((value for _, value in points), default=0)
        parts += [f'<text x="20" y="{y}" font-weight="bold">{METRICS[key]}</text>']
        for mode, color, offset in (("polling", "#125a97", 22), ("notification", "#983f1b", 47)):
            lane = y + offset
            selected = [(t, value) for t, value in points if t["condition"] == mode]
            coverage = summary["conditions"][mode]["metrics"][key]
            parts += [f'<text x="20" y="{lane + 4}">{mode.title()} ({coverage["n"]}/{coverage["eligible"]})</text>',
                      f'<path d="M190 {lane}H740" stroke="#d6dde4"/>']
            if not selected:
                parts.append(f'<text x="200" y="{lane - 4}">no valid samples</text>')
            for pos, (trial, value) in enumerate(selected):
                x = 190 + 550 * (value / upper if upper else 0)
                cy = lane + (pos % 5 - 2) * 3
                tooltip = escape(f"{trial['trial_id']}: {value} ({trial['outcome']})")
                fill = "white" if trial["revoked"] else color
                parts.append(f'<circle cx="{x:.2f}" cy="{cy}" r="3.5" fill="{fill}" stroke="{color}">'
                             f'<title>{tooltip}</title></circle>')
        if points:
            parts.append(f'<text x="190" y="{y + 70}">0</text>')
            if upper:
                parts.append(f'<text x="740" y="{y + 70}" text-anchor="end">{upper}</text>')
    parts.append("</g></svg>")
    return "\n".join(parts)
