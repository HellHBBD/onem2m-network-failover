"""Offline analysis of the supplementary datasets (experiment.py plan --design ...).

Both designs are descriptive: they have no acceptance threshold and are never pooled with the
20 paired trials. Every admitted sequence stays in the report. A sequence is VERIFIED only if
all of its checks hold; a check without evidence fails.

Per command it reports t4 - t2 (as in the paired analysis) and, from the operation that made the
switch possible, onset -> t4. The onset is the Device's FAULT_INJECTED record for a fault, and
the Device's applied_at for the recovery in BLOCKED_RECOVERY, where no new fault occurs.
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path

from analysis import decision, dumps, elapsed, manifest_trials, measurements, pick, read_json
from analysis_evidence import EPOCH, control_events, in_window, normalize, require
from analysis_report import cell, stat_row, stats

# (step that makes the switch possible, from, to)
SWITCHES = {'A_B_A': ((0, 'A', 'B'), (2, 'B', 'A')), 'BLOCKED_RECOVERY': ((1, 'A', 'B'),)}


def epoch_ms(stamp):
    return (datetime.fromisoformat(stamp.replace('Z', '+00:00')) - EPOCH) // timedelta(milliseconds=1)


def unhealthy(path):
    return path['status'] == 'DOWN' or path['latency_ms'] >= 100 or path['packet_loss_pct'] >= 10


def analyze_sequence(trial, rows, evidence, declared):
    """All checks of one sequence. ``declared`` is the predeclared step list of the dataset."""
    clock, issues = evidence.get('clock', {}), list(evidence.get('evidence_issues', []))
    acks, gap = control_events(trial)
    steps = [{**step, 'applied_ms': epoch_ms(step['applied_at'])} for step in trial.get('steps', [])]
    samples = sorted(((epoch_ms(row['timestamp']), row) for row in trial.get('telemetry', [])
                      if in_window(trial, epoch_ms(row['timestamp']))), key=lambda row: row[0])
    switches = SWITCHES[trial['scenario']]
    sends = sorted((row for row in rows if row['stage'] == 'COMMAND_SENT'), key=lambda row: row['timestamp_ms'])
    checks = {
        'every operation was applied': [(s['at_ms'], s['scenario']) for s in steps]
                                       == [(s['at_ms'], s['scenario']) for s in declared],
        'expected number of commands': len(sends) == len(switches),
        'distinct Command IDs': bool(sends) and len({row['command_id'] for row in sends}) == len(sends),
        'last applied command is the last one sent': bool(sends)
            and (trial.get('post_window_diagnostic') or {}).get('last_command_id') == sends[-1]['command_id'],
    }

    def active(start, end):
        """Active paths that the Device reported in [start, end)."""
        return {row['active_path'] for at, row in samples if start <= at < end}

    commands = []
    for index, send in enumerate(sends):
        own = [row for row in rows if row['command_id'] == send['command_id']]
        own_acks = [row for row in acks if row['command_id'] == send['command_id']]
        notes = []
        outcome, timed_out, revoked, reason = decision(
            own, [row for row in own if row['stage'] == 'COMMAND_SENT'], own_acks, gap, notes)
        executed, confirmed = pick(own, 'COMMAND_EXECUTED'), pick(own, 'CONTROL_CONFIRMED')
        result = {'command_id': send['command_id'], 'trigger_event_id': send['event_id'], 'outcome': outcome,
                  'timeout': timed_out, 'revoked': revoked, 'reason': reason, 'issues': notes,
                  'direction': None, 'correct_direction': False,
                  'confirmation_ms': elapsed(send, confirmed, clock, 't2', 't4'),
                  'onset_to_confirmation_ms': {'value': None, 'reason': 'no matching operation'}}
        if index < len(switches) and switches[index][0] < len(steps):
            number, source, target = switches[index]
            step = steps[number]
            following = steps[number + 1]['applied_ms'] if number + 1 < len(steps) else trial['window_end_ms']
            result['direction'] = f'{source}->{target}'
            result['within_its_step'] = step['applied_ms'] <= send['timestamp_ms'] < following
            if executed:
                later = sends[index + 1]['timestamp_ms'] if index + 1 < len(sends) else trial['window_end_ms']
                # Until the next command, or the end of the window: a switch back would show here.
                result['correct_direction'] = (active(step['applied_ms'], send['timestamp_ms']) == {source}
                                               and active(executed['timestamp_ms'] + 1, later) == {target})
            onset = (min((row for row in rows if row['stage'] == 'FAULT_INJECTED'
                          and step['applied_ms'] <= row['timestamp_ms'] < following),
                         key=lambda row: row['timestamp_ms'], default=None)
                     if step['scenario'].startswith('FAULT') else
                     {'source': 'device', 'timestamp_ms': step['applied_ms']})
            result['onset_to_confirmation_ms'] = elapsed(onset, confirmed, clock, 'fault onset', 't4')
        commands.append(result)
    checks['every command follows its operation'] = bool(commands) and all(c.get('within_its_step') for c in commands)
    checks['every command confirmed in time'] = bool(commands) and all(
        c['outcome'] == 'timely_success' and not c['issues'] for c in commands)
    checks['correct direction, and no switch without a command'] = (
        bool(commands) and all(c['correct_direction'] for c in commands))
    if trial['scenario'] == 'BLOCKED_RECOVERY':
        recovered = steps[1]['applied_ms'] if len(steps) > 1 else trial['window_end_ms']
        before = [row for at, row in samples if steps and steps[0]['applied_ms'] < at < recovered]
        checks['both paths unhealthy before the recovery'] = len(before) >= 3 and all(
            unhealthy(path) for row in before for path in row['paths'].values())
        checks['no command while BLOCKED'] = bool(steps) and not any(
            row['timestamp_ms'] < recovered for row in sends)
        checks['BLOCKED alarm raised'] = any(
            row['type'] == 'ALARM' and 'persistently abnormal' in row['message'] and steps
            and steps[0]['applied_ms'] <= epoch_ms(row['timestamp']) < recovered
            for row in (trial.get('controller_events') or {}).get('items', []))
    issues += [f'{key}: {trial[key]}' for key in ('injection_error', 'controller_events_error', 'telemetry_error')
               if trial.get(key)]
    return {'trial_id': trial['trial_id'], 'run_id': trial['run_id'], 'verified': all(checks.values()),
            'checks': checks, 'commands': commands, 'issues': issues}


def summarize(manifest, sequences):
    switches = SWITCHES[manifest['protocol']['script']]
    directions = {}
    for index, (_, source, target) in enumerate(switches):
        # A missing command counts against its direction: the denominator is every admitted sequence.
        found = [s['commands'][index] if index < len(s['commands']) else None for s in sequences]
        directions[f'{source}->{target}'] = {
            'admitted': len(sequences), 'outcomes': dict(Counter(c['outcome'] if c else 'no_command' for c in found)),
            **{key: stats([c[key]['value'] for c in found if c and c[key]['value'] is not None], len(sequences))
               for key in ('confirmation_ms', 'onset_to_confirmation_ms')}}
    return {'experiment_id': manifest['experiment_id'], 'evidence_kind': manifest['evidence_kind'],
            'purpose': manifest.get('purpose'), 'protocol': manifest['protocol'],
            'declared': len(manifest['schedule']), 'admitted': len(sequences),
            'verified': sum(s['verified'] for s in sequences), 'directions': directions,
            'setup_failures': manifest.get('setup_failures'), 'sequences': sequences}


def markdown(summary):
    label = 'Rehearsal' if summary['purpose'] == 'rehearsal' else 'Supplementary dataset'
    if summary['evidence_kind'] != 'live':
        label = 'Synthetic data'
    lines = [f"# {label}: {summary['protocol']['design']} — {cell(summary['experiment_id'])}", '',
             'Descriptive only. No acceptance threshold applies, and these sequences are not part of the paired '
             'Polling/Notification comparison.', '',
             f"Admitted {summary['admitted']} of {summary['declared']} declared sequences; "
             f"{summary['verified']} verified; {len(summary['setup_failures'] or [])} setup failure(s) before admission.", '']
    for direction, group in summary['directions'].items():
        lines += [f'## {direction}', '', 'Outcomes of all admitted sequences: ' + ', '.join(
                      f'{name.replace("_", " ")} {n}' for name, n in sorted(group['outcomes'].items())), '',
                  '| Metric | Valid / admitted | Mean | Median | P95 | Sample SD | Min | Max |',
                  '|---|---:|---:|---:|---:|---:|---:|---:|',
                  stat_row('Command to confirmation (ms)', group['confirmation_ms']),
                  stat_row('Fault or recovery to confirmation (ms)', group['onset_to_confirmation_ms']), '']
    lines += ['## Sequences', '', '| Trial | Run ID | Verified | Failed checks / issues |', '|---|---|---|---|']
    lines += [f"| {s['trial_id']} | {cell(s['run_id'])} | {s['verified']} | "
              f"{cell('; '.join([k for k, ok in s['checks'].items() if not ok] + s['issues'])) or '—'} |"
              for s in summary['sequences']]
    return '\n'.join(lines) + '\n'


def analyze(dataset, folder, output):
    manifest = read_json(dataset)
    trials = manifest_trials(manifest)
    protocol = manifest.get('protocol') or {}
    require(protocol.get('design') and protocol.get('script') in SWITCHES, 'dataset: not a supplementary design')
    require(all(trial['scenario'] == protocol['script'] for trial in trials), 'dataset: mixed scenarios')
    evidence, _ = normalize(read_json(folder / 'evidence.json'))
    index = {trial['run_id']: trial for trial in trials}
    rows, raw = measurements(((folder / 'device.jsonl', 'device'), (folder / 'controller.jsonl', 'controller')), index)
    sequences = [analyze_sequence(trial, rows[trial['run_id']], evidence.get(trial['run_id'], {}), protocol['steps'])
                 for trial in trials]
    summary = summarize(manifest, sequences)
    summary['measurement_status'] = dict(Counter(row['status'] for row in raw))
    output.mkdir(parents=True)  # refuses to replace an earlier report
    (output / 'supplementary.json').write_text(dumps(summary) + '\n', encoding='utf-8')
    (output / 'report.md').write_text(markdown(summary), encoding='utf-8')
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dataset', required=True, type=Path)
    parser.add_argument('--evidence-dir', required=True, type=Path, help='folder written by build_evidence.py')
    parser.add_argument('--out-dir', required=True, type=Path, help='new folder for the report')
    args = parser.parse_args()
    try:
        summary = analyze(args.dataset, args.evidence_dir, args.out_dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f'supplementary: {type(exc).__name__}: {exc}\n')
    print(json.dumps({key: summary[key] for key in ('declared', 'admitted', 'verified')}))


if __name__ == '__main__':
    main()
