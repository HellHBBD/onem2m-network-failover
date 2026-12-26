"""Build the analysis inputs from the records that experiment.py captured for each trial.

Reads the dataset and its <name>.records folder and writes evidence.json (the format of
analysis_evidence.py), device.jsonl and controller.jsonl into a new folder. Raw records are
never changed. A wrong or missing OM2M build stops the build. Any other gap leaves the affected
value unattested or incomplete, with the reason in the run's "evidence_issues".
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from analysis import SCHEMAS, manifest_trials, read_json
from analysis_evidence import HTTP_CLASSES, SCOPES, choice, control_events, in_window, integer, normalize, require, text
from deployment import OFFICIAL_CORE_SHA256, RAW_LOGS, check_public, digest


CLOCK_STEP_MS = 1        # resolution of the recorded timestamps
CLOCK_ERROR_US = 1_000   # a reading less certain than the smallest step looked for proves nothing
PAIR_MS = 500            # a measurement precedes its request by about 1 ms; the next one is 1 s later
TELEMETRY_UNSENT = r'telemetry \d+ not published'  # the Device's note of a CREATE that may have reached no one
# What the writers of A and B print when a record is lost; the tests produce these messages with their code.
WRITE_FAILURES = {
    'device': {'HTTP attempt': r'HTTP attempt not recorded:|on_request callback failed for ',
               'measurement': r'measurement [A-Z_]+ not written:'},
    'controller': {'HTTP attempt': r'attempt record not written:', 'measurement': r'measurement not written:'},
}
CLOCK_GAP_MS = 5_000     # longest accepted time without a clock sample
CREATE_LEAD_MS = 5_000   # a CREATE may take 5 s, and its notification follows it
ATTEMPT_FIELDS = ('attempt_id', 'run_id', 'started_at_ms', 'sender', 'receiver', 'observation', 'class', 'scope')
# Notification route -> receiver, writer of the container, and the CREATE that causes it.
ROUTES = {'/notify/telemetry': ('controller', 'device', 'telemetry'),
          '/notify/ack': ('controller', 'device', 'acknowledgements'),
          '/notify/commands': ('device', 'controller', 'commands')}
LOG_ENTRY = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) +[A-Z]+\] - (\S+)')
NOTIFIER = 'org.eclipse.om2m.core.notifier.Notifier'
HTTP_CLIENT = 'org.eclipse.om2m.binding.http.RestHttpClient'


def check_builds(trials):
    """One dataset holds one OM2M build: the official release, before and after every window."""
    errors = []
    for trial in trials:
        for key, when in (('deployment', 'at admission'), ('deployment_after', 'after the window')):
            facts = trial.get(key) or {}
            if key == 'deployment_after' and ('error' in facts or not facts):
                continue  # the deployment was gone; the build it was admitted on is recorded
            found = (facts.get('om2m') or {}).get('sha256')
            if found != OFFICIAL_CORE_SHA256:
                errors.append(f"{trial['trial_id']}: OM2M core bundle {when} is "
                              + (f'{found}, not the official build' if found else 'not recorded'))
    require(not errors, 'OM2M build; nothing was written and the raw records are unchanged:\n  '
            + '\n  '.join(errors))


def load_records(trial, folder):
    """Bytes of every captured log, or the reason why one is unavailable."""
    logs = (trial.get('raw_records') or {}).get('logs') or {}
    data, gaps = {}, {}
    for name in RAW_LOGS:
        row = logs.get(name)
        if not row:
            gaps[name] = 'not captured'
        elif 'error' in row:
            gaps[name] = row['error']
        else:
            try:
                content = (folder / trial['trial_id'] / row['file']).read_bytes()
            except OSError:
                gaps[name] = 'the captured file is missing'
                continue
            if len(content) != row['bytes'] or digest(content) != row['sha256']:
                gaps[name] = 'the captured file was changed or truncated after its capture'
            else:
                data[name] = content
    return data, gaps


def json_rows(content):
    rows, bad = [], 0
    for line in content.decode('utf-8', errors='replace').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if isinstance(row, dict):
            rows.append(row)
        else:
            bad += 1
    return rows, bad + bool(content and not content.endswith(b'\n'))


def clock_flags(trial, same_services):
    """Attest the clocks only from the recorded samples and process identities."""
    samples = trial.get('clock_samples') or []
    if not samples:
        return {}, 'clocks not attested: no clock samples were recorded'
    # Two readings differ for certain only beyond their own errors, so compare the certain bounds.
    moved = max(offset - error for _, offset, error in samples) - min(offset + error for _, offset, error in samples)
    if moved > CLOCK_STEP_MS * 1000:
        # The recorded step is itself the evidence, however complete the samples are.
        offsets = [offset for _, offset, _ in samples]
        return ({'device': False, 'controller': False, 'cross_process': False},
                f'the wall clock moved {(max(offsets) - min(offsets)) / 1000:.1f} ms against the monotonic clock')
    if max(error for _, _, error in samples) > CLOCK_ERROR_US:
        return {}, f'clocks not attested: a sample is uncertain by more than {CLOCK_ERROR_US} us'
    times = [at for at, _, _ in samples]
    if times[0] > trial['admitted_at_ms'] or times[-1] < trial['window_end_ms']:
        return {}, 'clocks not attested: the samples do not cover the window'
    if max(b - a for a, b in zip(times, times[1:])) > CLOCK_GAP_MS:
        return {}, f'clocks not attested: no sample for more than {CLOCK_GAP_MS} ms'
    if not same_services:
        return {}, 'clocks not attested: the services were not confirmed on this host after the window'
    # Every service was found in this host's process table at admission and after the window.
    return {'device': True, 'controller': True, 'cross_process': True}, None


def application_attempts(actor, content):
    """Rows of one attempt log, and why they may be incomplete."""
    rows, bad = json_rows(content)
    issues = [f'{bad} unreadable record(s)'] if bad else []
    valid = [row for row in rows if text(row.get('attempt_id')) and row.get('sender') == actor
             and row.get('observation') == 'sender' and text(row.get('receiver')) and integer(row.get('started_at_ms'))
             and 'run_id' in row and (row['run_id'] is None or text(row['run_id']))
             and choice(row.get('class'), HTTP_CLASSES) and choice(row.get('scope'), SCOPES)]
    if len(valid) != len(rows):
        issues.append(f'{len(rows) - len(valid)} invalid record(s) or records of another sender')
    copies = defaultdict(list)
    for row in valid:
        copies[row['attempt_id']].append(row)
    repeated = [same for same in copies.values() if len(same) > 1]
    conflicts = sum(any(row != same[0] for row in same) for same in repeated)
    if len(repeated) > conflicts:
        issues.append(f'{len(repeated) - conflicts} duplicated attempt(s), counted once')
    if conflicts:
        issues.append(f'{conflicts} attempt ID(s) with conflicting records, not counted')
    return [same[0] for same in copies.values() if all(row == same[0] for row in same)], issues


def bad_measurements(actor, content, validator):
    """Lines of a measurement log that the analysis cannot use."""
    rows, bad = json_rows(content)
    return bad + sum(not validator.is_valid(row) or row['source'] != actor for row in rows)


def write_failures(content):
    """How many records of each kind a service reports as lost. Its log lines are never copied out."""
    log = content.decode('utf-8', errors='replace')
    return {actor: {kind: len(re.findall(pattern, log)) for kind, pattern in kinds.items()}
            for actor, kinds in WRITE_FAILURES.items()}


def unpaired_telemetry(trial, measured, requested):
    """Measurements and telemetry requests of one run that have no partner and may concern the window.

    The Device records TELEMETRY_SENT and then sends, so pairs are matched over the whole run,
    including a pair that straddles an edge of the window.
    """
    requests, index, lost, extra = sorted(requested), 0, [], []
    for at in sorted(measured):
        while index < len(requests) and requests[index] < at:
            extra.append(requests[index])
            index += 1
        if index < len(requests) and requests[index] - at <= PAIR_MS:
            index += 1
        else:
            lost.append(at)
    extra += requests[index:]
    return (sum(trial['admitted_at_ms'] - PAIR_MS <= at < trial['window_end_ms'] for at in lost),
            sum(in_window(trial, at) for at in extra))


def cse_sends(content, settings):
    """Notifications that OM2M's HTTP client sent: (time, route), and why they may be incomplete."""
    origins = {'controller': settings['controller_url'], 'device': settings['device_url']}
    sends, announced, issues = [], 0, Counter()
    header = None
    for line in content.decode('utf-8', errors='replace').splitlines():
        entry = LOG_ENTRY.match(line)
        if entry:
            header = entry
            continue
        if header is None:
            continue
        logger, header_time = header[2], header[1]
        header = None  # only the first line of a message is meaningful
        if logger == NOTIFIER and line.startswith('Sending notify request to: '):
            announced += 1
        elif logger == HTTP_CLIENT and line.startswith('Request to be send: '):
            match = re.fullmatch(r'Request to be send: POST (https?://[^/\s]+)(/\S*) HTTP/[\d.]+', line.strip())
            route = match and ROUTES.get(match[2])
            if not route or match[1] != origins[route[0]]:
                issues['request(s) to an unexpected target'] += 1
                continue
            # prepare-cse and nf.py run the JVM in UTC.
            at = datetime.strptime(header_time, '%Y-%m-%d %H:%M:%S,%f').replace(tzinfo=timezone.utc)
            sends.append((round(at.timestamp() * 1000), match[2]))
        elif 'Retrying request' in line:
            issues['request(s) retried inside the HTTP client'] += 1
    if announced != len(sends) + issues['request(s) to an unexpected target']:
        issues['notification(s) announced but not matched by a request, or the reverse'] = abs(announced - len(sends))
    return sorted(sends), [f'{n} {what}' for what, n in issues.items()]


def attribute_sends(trial, sends, applications, runs, unsent):
    """Give each notification the Run ID of the CREATE that caused it.

    Both logs share one clock. A send that no CREATE explains is OM2M's subscription
    verification if it precedes the first run of its deployment, else it stays unattributed.
    """
    creates = defaultdict(list)
    for row in applications:
        if row.get('method') == 'POST' and row['receiver'] == 'cse':
            creates[row['sender'], str(row.get('target')).rpartition('/')[2]].append(row)
    rows = []
    for index, (at, route) in enumerate(sends, 1):
        receiver, writer, container = ROUTES[route]
        # Newest unused CREATE at or before the send: one CREATE causes one notification.
        cause = max((row for row in creates[writer, container] if at - CREATE_LEAD_MS <= row['started_at_ms'] <= at),
                    key=lambda row: row['started_at_ms'], default=None)
        scope, run_id = 'trial', None
        if cause:
            creates[writer, container].remove(cause)
            scope, run_id = cause['scope'], cause['run_id']
        elif not in_window(trial, at) and any(0 <= start - at <= 120_000 for start in runs):
            scope = 'subscription'
        rows.append({'attempt_id': f"cse-{trial['trial_id']}-{index:05}", 'run_id': run_id, 'started_at_ms': at,
                     'sender': 'cse', 'receiver': receiver, 'observation': 'sender',
                     'class': 'notification_delivery', 'scope': scope})
    unsent.update(creates)
    return rows


def build_trial(trial, folder, validator):
    data, gaps = load_records(trial, folder)
    issues = [f'raw log {name}: {reason}' for name, reason in gaps.items()]
    for actor in ('device', 'controller'):
        bad = bad_measurements(actor, data[actor], validator) if actor in data else 0
        if bad:
            issues.append(f'raw log {actor}: {bad} unreadable or invalid measurement(s)')
    issues += [f"raw log {name}: {row['note']}" for name, row in
               ((trial.get('raw_records') or {}).get('logs') or {}).items() if row.get('note')]
    facts, after = trial.get('deployment') or {}, trial.get('deployment_after') or {}
    same_services = bool(after.get('processes')) and after['processes'] == facts.get('processes')
    if not same_services:
        issues.append('services after the window: ' + (after.get('error') or (
            'a service was restarted' if after.get('processes') else 'not recorded')))
    for key in ('revision', 'settings_sha256'):
        if 'error' not in after and after and after.get(key) != facts.get(key):
            issues.append(f'{key} changed between admission and the end of the window')
    history = control_events(trial)[1]
    if history:
        issues.append(history)
    clock, reason = clock_flags(trial, same_services)
    if reason:
        issues.append(reason)

    modes = []
    if 'runs' in data:
        rows, bad = json_rows(data['runs'])
        modes = [row.get('acquisition_mode') for row in rows if row.get('run_id') == trial['run_id']]
        if bad:
            issues.append(f'raw log runs: {bad} unreadable record(s)')
        starts = sorted(row['started_at_ms'] for row in rows if integer(row.get('started_at_ms')))
    else:
        starts = []
    if 'runs' in data and modes != [trial['condition']]:
        issues.append(f"acquisition mode recorded by the Controller is {modes}, not once {trial['condition']}")

    late = (trial.get('raw_records') or {}).get('captured_at_ms', 0) >= trial['window_end_ms']
    partial = defaultdict(list)
    found = {}
    for actor in ('device', 'controller'):
        if f'attempts-{actor}' in data:
            found[actor], partial[actor] = application_attempts(actor, data[f'attempts-{actor}'])
    applications = [row for rows in found.values() for row in rows]
    # The writers go on after a failed write, so only the service's own log shows a lost record.
    for actor in ('device', 'controller'):
        if f'{actor}-log' in gaps:
            partial[actor].append(f'the service log is not available, so lost records cannot be ruled out')
            continue
        if not (facts.get('service_logs') or {}).get(actor):
            partial[actor].append('the service log was not confirmed to receive the output of the service')
        lost = write_failures(data[f'{actor}-log'])[actor]
        if lost['HTTP attempt']:
            partial[actor].append(f"the service log reports {lost['HTTP attempt']} unrecorded request(s)")
        if lost['measurement']:
            issues.append(f"{actor} service log reports {lost['measurement']} unwritten measurement(s)")
    # Two independent records of the same act must agree, so a lost row or a mixed log shows.
    for actor, stage, container in (('device', 'TELEMETRY_SENT', 'telemetry'),
                                    ('controller', 'COMMAND_SENT', 'commands')):
        if actor in found and actor in data:
            measured = {json.dumps(row, sort_keys=True) for row in json_rows(data[actor])[0]
                        if row.get('stage') == stage and row.get('run_id') == trial['run_id']
                        and integer(row.get('timestamp_ms')) and in_window(trial, row['timestamp_ms'])}
            posts = [row for row in found[actor] if row.get('method') == 'POST'
                     and row.get('target', '').endswith('/' + container) and row['run_id'] == trial['run_id']]
            if stage == 'TELEMETRY_SENT':
                times = [row['timestamp_ms'] for row in {(r.get('event_id'), r['timestamp_ms']): r
                         for r in json_rows(data[actor])[0] if r.get('stage') == stage
                         and r.get('run_id') == trial['run_id'] and integer(r.get('timestamp_ms'))}.values()]
                lost, extra = unpaired_telemetry(trial, times, [row['started_at_ms'] for row in posts])
                if lost:
                    partial[actor].append(f'{lost} {stage} measurement(s) without a recorded request')
                if extra:
                    partial[actor].append(f'{extra} recorded telemetry request(s) without a {stage} measurement')
                continue
            sent = sum(in_window(trial, row['started_at_ms']) for row in posts)
            if len(measured) != sent:
                partial[actor].append(f'{len(measured)} {stage} measurement(s) but {sent} recorded request(s)')
    if 'cse' in data and facts.get('settings'):
        unsent = {}
        sends, partial['cse'] = cse_sends(data['cse'], facts['settings'])
        found['cse'] = attribute_sends(trial, sends, applications, starts, unsent)
        routes = Counter(route for _, route in sends)
        for route, (_, writer, container) in ROUTES.items():
            # Notifications can fail to appear in one mode only: Polling has no telemetry SUB.
            if route == '/notify/telemetry' and trial['condition'] == 'polling':
                continue
            if not routes[route] and any(row.get('method') == 'POST' and row['sender'] == writer
                                         and row.get('target', '').endswith('/' + container) for row in applications):
                partial['cse'].append(f'no {route} request is logged although {container} were created')
            elif container == 'telemetry':
                # Every other telemetry CREATE has a notification, unless the Device says that it failed.
                failed = len(re.findall(TELEMETRY_UNSENT, data.get('device-log', b'').decode('utf-8', errors='replace')))
                silent = sum(in_window(trial, row['started_at_ms']) for row in unsent.get((writer, container), ()))
                if silent > failed:
                    partial['cse'].append(f'{silent} telemetry CREATE(s) without a logged notification')
    attempts, coverage = [], {}
    for actor in ('device', 'controller', 'cse'):
        if actor not in found:
            coverage[actor] = 'missing'
            issues += [f'HTTP {actor}: {reason}' for reason in partial[actor]]
            if actor == 'cse' and 'cse' not in gaps:
                issues.append('HTTP cse: the deployment settings were not recorded')
            continue
        foreign = [row for row in found[actor] if in_window(trial, row['started_at_ms'])
                   and (row['scope'] != 'trial' or row['run_id'] != trial['run_id'])]
        if foreign:
            partial[actor].append(f'{len(foreign)} request(s) in the window belong to another run or to none')
        if not late:
            partial[actor].append('captured before the window ended')
        if not same_services:
            partial[actor].append('the same service was not confirmed after the window')
        coverage[actor] = 'partial' if partial[actor] else 'sender_complete'
        issues += [f'HTTP {actor}: {reason}' for reason in partial[actor]]
        attempts += [{key: row[key] for key in ATTEMPT_FIELDS} for row in found[actor]]
    coverage['runner'] = ('sender_complete' if trial.get('runner_state') == 'OBSERVATION_WINDOW_ENDED'
                          and trial.get('injection_dispatch') in {'ACKNOWLEDGED', 'NOT_SENT'} else 'partial')
    if coverage['runner'] == 'partial':
        issues.append('HTTP runner: the injection request is unresolved or the runner was interrupted')
    return data, attempts, {'clock': clock, 'http_coverage': coverage, 'evidence_issues': issues}


def build(dataset_path):
    dataset = read_json(dataset_path)
    trials = manifest_trials(dataset)
    require(dataset['evidence_kind'] == 'live' and trials, 'dataset: expected a live dataset with admitted trials')
    check_builds(trials)
    folder = dataset_path.with_name(dataset_path.stem + '.records')
    validator = Draft202012Validator(read_json(SCHEMAS / 'measurement.schema.json'))
    runs, attempts, notes = {}, [], []
    streams = {'device': [], 'controller': []}
    for trial in trials:
        data, rows, runs[trial['run_id']] = build_trial(trial, folder, validator)
        attempts += rows
        for name, parts in streams.items():
            content = data.get(name, b'')
            parts.append(content + (b'\n' if content and not content.endswith(b'\n') else b''))
        for key in ('revision', 'settings_sha256'):
            if (trial.get('deployment') or {}).get(key) != (trials[0].get('deployment') or {}).get(key):
                runs[trial['run_id']]['evidence_issues'].append(f'{key} differs from the first trial')
    evidence = {'experiment_id': dataset['experiment_id'], 'purpose': dataset.get('purpose'),
                'dataset_sha256': digest(dataset_path.read_bytes()), 'admitted_trials': len(trials),
                'om2m_core_sha256': OFFICIAL_CORE_SHA256, 'runs': runs, 'http_attempts': attempts}
    normalize(evidence)
    files = {'evidence.json': (json.dumps(evidence, indent=1) + '\n').encode(),
             **{f'{name}.jsonl': b''.join(parts) for name, parts in streams.items()}}
    for name, content in [*files.items(), ('dataset', dataset_path.read_bytes())]:
        try:
            check_public(content.decode('utf-8', errors='replace'))
        except ValueError as exc:
            raise ValueError(f'{name}: {exc}') from None
    for trial in trials:
        run = runs[trial['run_id']]
        notes.append(f"{trial['trial_id']} {trial['condition']}: " + ('; '.join(run['evidence_issues']) or 'complete'))
    if len(trials) < len(dataset['schedule']):
        notes.append(f"{len(trials)} of {len(dataset['schedule'])} declared trials were admitted")
    return files, notes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', required=True, type=Path)
    parser.add_argument('--out-dir', required=True, type=Path, help='new folder for the three analysis inputs')
    args = parser.parse_args()
    try:
        files, notes = build(args.dataset)
        args.out_dir.mkdir(parents=True)
        for name, content in files.items():
            (args.out_dir / name).write_bytes(content)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'build_evidence: {type(exc).__name__}: {exc}\n')
    print('\n'.join(notes))


if __name__ == '__main__':
    main()
