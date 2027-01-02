"""Offline tests of the supplementary designs: runner steps and sequence analysis."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import analysis
from analysis_evidence import http_counts
from api_client import APIError
from experiment import DESIGNS, execute, load_dataset, plan, problems, select, write_json
import supplementary
from supplementary import analyze_sequence

BASE = 1_800_000_000_000
CLOCK = {'clock': {'device': True, 'controller': True, 'cross_process': True}}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def sequence(design):
    """A correct sequence as the services record it: (trial, measurement rows)."""
    steps = DESIGNS[design]['steps']
    trial = {**plan('x', 'mock', design=design)['schedule'][0], 'run_id': 'run', 'admitted_at_ms': BASE,
             'window_end_ms': BASE + 60_000, 'steps': [{**s, 'applied_at': iso(BASE + s['at_ms'] + 5)} for s in steps]}
    rows, items = [], []

    def row(source, stage, at, event=None, command=None, outcome='OK'):
        rows.append({'run_id': 'run', 'source': source, 'stage': stage, 'timestamp_ms': BASE + at,
                     'event_id': event, 'command_id': command, 'outcome': outcome})

    def switch(name, at):
        row('controller', 'COMMAND_SENT', at, f'evt-{name}', name)
        row('device', 'COMMAND_EXECUTED', at + 10, f'evt-{name}', name)
        row('controller', 'CONTROL_CONFIRMED', at + 30, f'evt-{name}', name)
        items.append({'type': 'ACK', 'command_id': name, 'timestamp': iso(BASE + at + 30), 'message': 'SUCCESS'})

    row('device', 'FAULT_INJECTED', 500, 'evt-f1')
    if design == 'bidirectional':
        switch('cmd-1', 2_600)
        row('device', 'FAULT_INJECTED', 30_500, 'evt-f2')
        switch('cmd-2', 32_600)
        bad = lambda at: {'A'} if at < 15_000 else {'B'} if 30_000 < at < 45_000 else set()
        path = lambda at: 'B' if 2_610 < at < 32_610 else 'A'
    else:
        items.append({'type': 'ALARM', 'command_id': None, 'timestamp': iso(BASE + 2_600),
                      'message': 'path A persistently abnormal but alternate path B is unavailable'})
        switch('cmd-1', 20_600)
        bad = lambda at: {'A', 'B'} if at < 20_000 else {'A'}
        path = lambda at: 'B' if at > 20_610 else 'A'
    trial['telemetry'] = [{'timestamp': iso(BASE + at), 'active_path': path(at), 'paths': {
        k: {'status': 'UP', 'latency_ms': 180 if k in bad(at) else 10, 'packet_loss_pct': 0} for k in 'AB'}}
        for at in range(500, 60_000, 1_000)]
    trial['controller_events'] = {'run_id': 'run', 'requested_at_ms': BASE + 60_100,
                                  'items': [{**i, 'run_id': 'run', 'event_id': str(n)} for n, i in enumerate(items)]}
    trial['post_window_diagnostic'] = {'last_command_id': 'cmd-2' if design == 'bidirectional' else 'cmd-1'}
    return trial, rows


def failed(design, trial, rows):
    result = analyze_sequence(trial, rows, CLOCK, DESIGNS[design]['steps'])
    return result, {name for name, ok in result['checks'].items() if not ok}


class PlanTest(unittest.TestCase):
    def test_designs_are_separate_from_the_unchanged_paired_plan(self):
        paired = plan('x', 'live')
        self.assertEqual(paired['protocol'], {'window_ms': 60_000, 'warmup_ms': 3000, 'script': 'PERSISTENT'})
        for design, count in (('bidirectional', 10), ('blocked-recovery', 5)):
            data = plan('x', 'live', design=design)
            self.assertEqual(len(data['schedule']), count)
            self.assertEqual({slot['condition'] for slot in data['schedule']}, {'notification'})
            with self.assertRaisesRegex(APIError, f'only {count} slots'):
                select(data, count + 1)

    def test_changed_steps_are_refused(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'd.json'
            data = plan('x', 'mock', design='bidirectional')
            write_json(path, data)
            args = argparse.Namespace(dataset=path, kind='mock')
            self.assertEqual(load_dataset(args), data)
            changed = deepcopy(data)
            changed['protocol']['steps'][1]['at_ms'] = 1
            write_json(path, changed)
            with self.assertRaisesRegex(APIError, 'declared protocol'):
                load_dataset(args)


class StepsTest(unittest.TestCase):
    def run_steps(self, fail_at=None):
        now, sent = 0, []
        client = Mock()
        ready = {'run_id': 'run', 'control_status': 'IDLE', 'active_path': 'A',
                 'pending_command_id': None, 'last_command_id': None}
        client.status.side_effect = [{'run_id': 'old'}, ready, ready]
        client.reset.return_value = 'run'
        client.call.side_effect = lambda path, *, query: {'run_id': 'run', 'items': []}

        def sleep(seconds):
            nonlocal now
            now += seconds

        def inject(run_id, scenario):
            client.on_send('/api/test/scenario', 'post')
            if len(sent) == fail_at:
                raise APIError('HTTP 409')
            client.on_sent('/api/test/scenario', 'post')
            sent.append((round(now - 3, 3), scenario))
            return {'run_id': run_id, 'scenario': scenario, 'applied_at': iso(BASE + now * 1000)}

        client.inject.side_effect = inject
        data = plan('x', 'mock', design='bidirectional')
        with TemporaryDirectory() as folder, patch('experiment.wait_status'), \
                patch('experiment.normal', return_value=True), \
                patch('experiment.time.monotonic', side_effect=lambda: now), \
                patch('experiment.now_ms', side_effect=lambda: int(now * 1000)):
            trial = execute(client, data, Path(folder) / 'd.json', data['schedule'][0], {}, 5, sleep=sleep)
        return trial, sent, now

    def test_steps_run_at_their_declared_times(self):
        trial, sent, now = self.run_steps()
        self.assertEqual(sent, [(0, 'FAULT_A'), (15, 'RECOVER_A'), (30, 'FAULT_B'), (45, 'RECOVER_B')])
        self.assertEqual([s['scenario'] for s in trial['steps']], [s for _, s in sent])
        self.assertEqual(now, 63)  # warm-up and one 60-second window
        self.assertEqual(problems(trial), [])
        self.assertEqual(sum(a['scope'] == 'trial' for a in trial['runner_http_attempts']), 4)

    def test_a_failed_step_ends_the_operations_but_keeps_the_trial(self):
        trial, sent, now = self.run_steps(fail_at=2)
        self.assertEqual(len(sent), 2)
        self.assertEqual((trial['injection_dispatch'], trial['runner_state'], now),
                         ('NOT_SENT', 'OBSERVATION_WINDOW_ENDED', 63))
        self.assertEqual(len(trial['steps']), 2)
        self.assertTrue(problems(trial))


class SequenceTest(unittest.TestCase):
    def test_complete_sequences(self):
        for design, onset in (('bidirectional', [2_130, 2_130]), ('blocked-recovery', [625])):
            result, bad = failed(design, *sequence(design))
            self.assertEqual((bad, result['verified'], result['issues']), (set(), True, []))
            self.assertEqual([c['confirmation_ms']['value'] for c in result['commands']], [30] * len(onset))
            self.assertEqual([c['onset_to_confirmation_ms']['value'] for c in result['commands']], onset)

    def test_revert_without_a_command(self):
        trial, rows = sequence('bidirectional')
        trial['telemetry'][20]['active_path'] = 'A'
        self.assertEqual(failed('bidirectional', trial, rows)[1], {'correct direction, and no switch without a command'})

    def test_switchback_command_on_recovery(self):
        trial, rows = sequence('bidirectional')
        rows += [{**row, 'command_id': 'cmd-x', 'timestamp_ms': row['timestamp_ms'] + 14_000}
                 for row in rows if row['command_id'] == 'cmd-1']
        self.assertIn('expected number of commands', failed('bidirectional', trial, rows)[1])

    def test_missing_second_command_counts_as_no_command(self):
        trial, rows = sequence('bidirectional')
        rows = [row for row in rows if row['command_id'] != 'cmd-2']
        result, bad = failed('bidirectional', trial, rows)
        self.assertIn('expected number of commands', bad)
        manifest = {**plan('x', 'mock', design='bidirectional')}
        group = supplementary.summarize(manifest, [result])['directions']['B->A']
        self.assertEqual((group['admitted'], group['outcomes']), (1, {'no_command': 1}))

    def test_late_confirmation_is_not_verified(self):
        trial, rows = sequence('bidirectional')
        rows.append({**next(r for r in rows if r['stage'] == 'COMMAND_SENT'), 'stage': 'CONTROL_TIMEOUT',
                     'timestamp_ms': BASE + 2_620})
        trial['controller_events']['items'].insert(0, {**trial['controller_events']['items'][0], 'event_id': 't',
                                                       'timestamp': iso(BASE + 2_620)})
        result, bad = failed('bidirectional', trial, rows)
        self.assertEqual(result['commands'][0]['outcome'], 'late_success')
        self.assertIn('every command confirmed in time', bad)

    def test_command_while_blocked(self):
        trial, rows = sequence('blocked-recovery')
        for row in rows:
            if row['command_id']:
                row['timestamp_ms'] -= 10_000
        self.assertIn('no command while BLOCKED', failed('blocked-recovery', trial, rows)[1])

    def test_missing_evidence_never_verifies(self):
        for design in DESIGNS:
            for key in ('telemetry', 'controller_events', 'steps'):
                trial, rows = sequence(design)
                del trial[key]
                self.assertFalse(failed(design, trial, rows)[0]['verified'], (design, key))
            trial, _ = sequence(design)
            self.assertFalse(failed(design, trial, [])[0]['verified'])


class FilesTest(unittest.TestCase):
    def test_report_and_separation_from_the_paired_analysis(self):
        with TemporaryDirectory() as name:
            folder = Path(name)
            trial, rows = sequence('bidirectional')
            for item in trial['controller_events']['items']:
                item['event_id'] = 'event-' + item['event_id']
            data = {**plan('x', 'live', design='bidirectional'), 'trials': [trial]}
            write_json(folder / 'd.json', data)
            write_json(folder / 'evidence.json', {'runs': {'run': CLOCK}})
            for source in ('device', 'controller'):
                (folder / f'{source}.jsonl').write_text(
                    ''.join(json.dumps(row) + '\n' for row in rows if row['source'] == source), encoding='utf-8')
            summary = supplementary.analyze(folder / 'd.json', folder, folder / 'out')
            self.assertEqual((summary['admitted'], summary['verified'], summary['measurement_status']),
                             (1, 1, {'in_window': 8}))
            self.assertIn('Admitted 1 of 10', (folder / 'out' / 'report.md').read_text(encoding='utf-8'))
            with self.assertRaises(FileExistsError):
                supplementary.analyze(folder / 'd.json', folder, folder / 'out')
            with self.assertRaisesRegex(ValueError, 'supplementary.py'):
                analysis.analyze(folder / 'd.json', folder / 'device.jsonl', folder / 'controller.jsonl', None,
                                 folder / 'paired')
            write_json(folder / 'p.json', plan('x', 'live'))
            with self.assertRaisesRegex(ValueError, 'not a supplementary design'):
                supplementary.analyze(folder / 'p.json', folder, folder / 'out2')

    def test_several_operations_never_give_a_complete_http_count(self):
        trial, _ = sequence('bidirectional')
        trial['injection_dispatch'] = 'ACKNOWLEDGED'
        attempts = [{'attempt_id': str(n), 'run_id': 'run', 'started_at_ms': BASE + n, 'sender': 'runner',
                     'receiver': 'controller', 'observation': 'sender', 'class': 'fault_injection', 'scope': 'trial'}
                    for n in range(4)]
        coverage = {'http_coverage': dict.fromkeys(('runner', 'device', 'controller', 'cse'), 'sender_complete')}
        self.assertFalse(http_counts(trial, coverage, attempts)['complete'])


if __name__ == '__main__':
    unittest.main()
