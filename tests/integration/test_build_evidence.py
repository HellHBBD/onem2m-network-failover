"""Evidence builder and deployment checks, on synthetic records only."""
import json
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import analyze
import build_evidence
from build_evidence import build
import deployment
from deployment import DeploymentError, OFFICIAL_CORE_SHA256, capture, core_bundle, digest, mark, require_official
from experiment import plan

START = 1_800_000_000_000
ROOT = Path(__file__).resolve().parents[2]
SETTINGS = {'controller_url': 'http://127.0.0.1:1880', 'device_url': 'http://127.0.0.1:8001'}
FILES = deployment.RAW_LOGS


def stamp(ms):
    from datetime import datetime, timezone
    at = datetime.fromtimestamp(ms // 1000, timezone.utc)
    return at.strftime('%Y-%m-%d %H:%M:%S') + f',{ms % 1000:03}'


class Fixture(unittest.TestCase):
    """Two admitted trials whose logs agree; each test then damages one thing."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'live.json'
        self.dataset = plan('builder fixture', 'live', rehearsal=True)
        self.logs = []
        for slot in self.dataset['schedule'][:2]:
            self.add_trial(slot)

    def add_trial(self, slot):
        index = len(self.logs)
        begin, run = START + 200_000 * index, f'run-{index + 1}'
        attempts = {'device': [], 'controller': []}
        measures = {'device': [], 'controller': []}
        cse = []

        def send(actor, at, receiver, kind, method, target, scope='trial', run_id=run):
            attempts[actor].append({'attempt_id': f'{run}-{actor}-{len(attempts[actor])}', 'run_id': run_id,
                'started_at_ms': at, 'sender': actor, 'receiver': receiver, 'observation': 'sender',
                'class': kind, 'scope': scope, 'method': method, 'target': target})

        def notify(at, url):
            cse.append(f'[{stamp(at)} INFO] - org.eclipse.om2m.core.notifier.Notifier \nSending notify request to: {url}\n'
                       f'[{stamp(at)} INFO] - org.eclipse.om2m.binding.http.RestHttpClient \n'
                       f'Request to be send: POST {url} HTTP/1.1\n')

        def measure(source, stage, at, event=None, command=None):
            measures[source].append({'run_id': run, 'event_id': event, 'command_id': command, 'source': source,
                                     'stage': stage, 'timestamp_ms': at, 'outcome': 'OK'})

        for url in ('http://127.0.0.1:1880/notify/ack', 'http://127.0.0.1:8001/notify/commands'):
            notify(begin - 10_000, url)  # subscription verification
        send('device', begin - 9_500, 'cse', 'command_ack_state', 'POST', 'Network_Device/state', 'startup')
        for second in range(-5, 65):
            at = begin + 1000 * second
            measure('device', 'TELEMETRY_SENT', at, f'{run}-e{second}')
            if second == 1:
                measure('device', 'FAULT_INJECTED', at, f'{run}-e{second}')
            send('device', at, 'cse', 'telemetry_publication', 'POST', 'Network_Device/telemetry')
            if slot['condition'] == 'notification':
                notify(at + 5, 'http://127.0.0.1:1880/notify/telemetry')
            send('controller', at + 10, 'device', 'peer_readiness', 'GET', '/healthz')
        trigger = f'{run}-e3'
        for name, source, stage, at in (('d', 'controller', 'TELEMETRY_ACQUIRED', 3020),
                ('d', 'controller', 'FAULT_DETECTED', 3021), ('c', 'controller', 'COMMAND_SENT', 3030),
                ('c', 'device', 'COMMAND_EXECUTED', 3050), ('c', 'controller', 'CONTROL_CONFIRMED', 3090)):
            measure(source, stage, begin + at, trigger, 'cmd' if name == 'c' else None)
        send('controller', begin + 3031, 'cse', 'command_ack_state', 'POST', 'Network_Controller/commands')
        notify(begin + 3035, 'http://127.0.0.1:8001/notify/commands')
        send('device', begin + 3055, 'cse', 'command_ack_state', 'POST', 'Network_Device/acknowledgements')
        notify(begin + 3060, 'http://127.0.0.1:1880/notify/ack')
        send('controller', begin + 100, 'device', 'fault_injection', 'POST', '/internal/test/scenario')

        lines = lambda rows: ''.join(json.dumps(row) + '\n' for row in rows)
        self.logs.append({'device': lines(measures['device']), 'controller': lines(measures['controller']),
            'runs': lines([{'run_id': run, 'started_at_ms': begin - 9_000, 'acquisition_mode': slot['condition']}]),
            'attempts-device': lines(attempts['device']), 'attempts-controller': lines(attempts['controller']),
            'cse': ''.join(cse), 'device-log': 'INFO device_agent listening\n',
            'controller-log': '[info] Server now running\n'})
        facts = {'revision': {'commit': 'a' * 40, 'modified': False}, 'settings_sha256': 'b' * 64,
                 'settings': SETTINGS, 'om2m': {'bundle': 'core.jar', 'sha256': OFFICIAL_CORE_SHA256},
                 'processes': {'cse': [1, 1], 'controller': [2, 1], 'device': [3, 1]},
                 'service_logs': {'controller': True, 'device': True}}
        runner = {'attempt_id': f'{run}-inject', 'run_id': run, 'started_at_ms': begin + 1, 'sender': 'runner',
                  'receiver': 'controller', 'observation': 'sender', 'class': 'fault_injection', 'scope': 'trial'}
        when = f'{stamp(begin + 3090)[:10]}T{stamp(begin + 3090)[11:19]}.090Z'
        self.dataset['trials'].append({**slot, 'run_id': run, 'admitted_at_ms': begin, 'window_end_ms': begin + 60_000,
            'runner_state': 'OBSERVATION_WINDOW_ENDED', 'injection_dispatch': 'ACKNOWLEDGED',
            'runner_http_attempts': [runner], 'deployment': facts, 'deployment_after': json.loads(json.dumps(facts)),
            'clock_samples': [[begin - 5000 + 1000 * n, 7_000_000 + n % 3, 2] for n in range(70)],
            'controller_events': {'requested_at_ms': begin + 60_001, 'run_id': run, 'items': [
                {'run_id': run, 'event_id': 'x', 'type': 'ACK', 'message': 'CONTROL_RESULT: SUCCESS',
                 'command_id': 'cmd', 'timestamp': when}]}})

    def write(self):
        for trial, logs in zip(self.dataset['trials'], self.logs):
            folder = self.path.with_name('live.records') / trial['trial_id']
            folder.mkdir(parents=True, exist_ok=True)
            rows = {}
            for name, content in logs.items():
                data = content.encode()
                (folder / FILES[name]).write_bytes(data)
                rows[name] = {'file': FILES[name], 'bytes': len(data), 'sha256': digest(data)}
            trial['raw_records'] = {'captured_at_ms': trial['window_end_ms'] + 2000, 'logs': rows}

    def result(self, *, write=True):
        """Build and analyse; return the analysed first trial (Polling) and second (Notification)."""
        if write:
            self.write()
        self.path.write_text(json.dumps(self.dataset))
        files, _ = build(self.path)
        out = self.path.with_name('built')
        out.mkdir()
        for name, content in files.items():
            (out / name).write_bytes(content)
        analyze(self.path, out / 'device.jsonl', out / 'controller.jsonl', out / 'evidence.json', out / 'report')
        self.report = (out / 'report' / 'report.md').read_text()
        self.evidence = json.loads(files['evidence.json'])
        return json.loads((out / 'report' / 'trials.json').read_text())['trials']

    def replace_line(self, name, old, new, trial=0):
        self.assertIn(old, self.logs[trial][name])
        self.logs[trial][name] = self.logs[trial][name].replace(old, new, 1)

    def assert_missing(self, trials, actor, reason, status='partial'):
        first, second = trials
        self.assertIsNone(first['http']['count'])
        self.assertEqual(first['http']['coverage'][actor], status)
        self.assertRegex(' '.join(first['issues']), reason)
        self.assertIn(first['issues'][0], self.report)
        self.assertIsNotNone(second['http']['count'], 'a gap in one trial must not affect another')


class BuildTest(Fixture):
    def test_counts_every_request_once_inside_the_window(self):
        first, second = self.result()
        # Device: 60 telemetry + 1 ACK. Controller: 60 probes + scenario + command. CSE: 2, plus
        # one telemetry notification per sample in Notification mode. Runner: 1.
        self.assertEqual(first['http']['count'], 61 + 62 + 2 + 1)
        self.assertEqual(second['http']['count'], 61 + 62 + 62 + 1)
        self.assertEqual([t['outcome'] for t in (first, second)], ['timely_success'] * 2)
        self.assertEqual(first['metrics']['confirmation_ms']['value'], 60)
        self.assertEqual(first['issues'], [])
        scopes = [row['scope'] for row in self.evidence['http_attempts'] if row['sender'] == 'cse']
        self.assertEqual(scopes.count('subscription'), 4)
        self.assertIn('Rehearsal data', self.report)
        self.assertIn('REHEARSAL_ONLY', self.report)

    def test_boundaries_use_the_start_time_of_the_request(self):
        begin = self.dataset['trials'][1]['admitted_at_ms']
        rows = [json.loads(line) for line in self.logs[1]['attempts-device'].splitlines()]
        inside = [row for row in rows if begin <= row['started_at_ms'] < begin + 60_000]
        self.assertEqual((inside[0]['started_at_ms'], len(inside)), (begin, 61))
        _, second = self.result()
        self.assertEqual(second['http']['sender_by_class']['telemetry_publication'], 60)
        self.assertEqual(second['http']['sender_by_class']['notification_delivery'], 62)
        # A sample created before the window whose notification starts inside belongs by its own time.
        self.setUp()
        late = f'[{stamp(begin - 995)} INFO]'
        self.logs[1]['cse'] = self.logs[1]['cse'].replace(late, f'[{stamp(begin)} INFO]')
        _, second = self.result()
        self.assertEqual(second['http']['sender_by_class']['notification_delivery'], 63)
        self.assertIsNotNone(second['http']['count'])

    def test_retry_is_a_separate_attempt(self):
        row = json.loads(next(x for x in self.logs[0]['attempts-device'].splitlines() if 'acknowledgements' in x))
        row.update(attempt_id='retry', started_at_ms=row['started_at_ms'] + 40)
        self.logs[0]['attempts-device'] += json.dumps(row) + '\n'
        first, _ = self.result()
        self.assertEqual(first['http']['count'], 127)

    def test_missing_log(self):
        self.write()
        self.dataset['trials'][0]['raw_records']['logs']['attempts-device'] = {'error': 'missing'}
        self.assert_missing(self.result(write=False), 'device', 'raw log attempts-device: missing', 'missing')

    def test_missing_cse_log_is_not_zero(self):
        self.write()
        self.dataset['trials'][0]['raw_records']['logs']['cse'] = {'error': 'rotated more than once'}
        trials = self.result(write=False)
        self.assertNotIn('notification_delivery', trials[0]['http']['sender_by_class'])
        self.assert_missing(trials, 'cse', 'rotated more than once', 'missing')

    def test_file_truncated_after_capture(self):
        self.write()
        path = self.path.with_name('live.records') / 'T01' / FILES['attempts-controller']
        path.write_bytes(path.read_bytes()[:-400])
        self.assert_missing(self.result(write=False), 'controller', 'changed or truncated', 'missing')

    def test_truncated_line_and_lost_rows(self):
        self.logs[0]['attempts-controller'] = self.logs[0]['attempts-controller'][:-20]
        self.assert_missing(self.result(), 'controller', 'unreadable record')
        self.setUp()
        lines = self.logs[0]['attempts-device'].splitlines(keepends=True)
        self.logs[0]['attempts-device'] = ''.join(lines[:20] + lines[30:])
        self.assert_missing(self.result(), 'device', '10 TELEMETRY_SENT measurement.s. without a recorded request')

    def test_duplicated_and_conflicting_rows(self):
        line = self.logs[0]['attempts-device'].splitlines(keepends=True)[30]
        self.logs[0]['attempts-device'] += line
        trials = self.result()
        self.assert_missing(trials, 'device', '1 duplicated attempt')
        self.assertEqual(trials[0]['http']['observed_lower_bound'], 126)
        self.setUp()
        self.logs[0]['attempts-device'] += line.replace('telemetry_publication', 'other')
        self.assert_missing(self.result(), 'device', 'conflicting records')

    def test_mixed_deployments(self):
        begin = self.dataset['trials'][0]['admitted_at_ms']
        foreign = json.loads(self.logs[0]['attempts-controller'].splitlines()[20])
        foreign.update(attempt_id='foreign', run_id='run-foreign', started_at_ms=begin + 500)
        self.logs[0]['attempts-controller'] += json.dumps(foreign) + '\n'
        trials = self.result()
        self.assert_missing(trials, 'controller', 'belong to another run')
        self.assertEqual(len(trials[0]['http']['unattributed_attempts']), 1)

    def test_other_run_starting_inside_the_window(self):
        begin = self.dataset['trials'][0]['admitted_at_ms']
        foreign = json.loads(self.logs[0]['attempts-device'].splitlines()[0])
        foreign.update(attempt_id='foreign', started_at_ms=begin + 500, run_id='run-foreign')
        self.assertEqual(foreign['scope'], 'startup')
        self.logs[0]['attempts-device'] += json.dumps(foreign) + '\n'
        self.assert_missing(self.result(), 'device', 'belong to another run')

    def test_unexplained_notification_and_target(self):
        begin = self.dataset['trials'][0]['admitted_at_ms']
        for url, reason in (('http://127.0.0.1:1880/notify/ack', 'belong to another run or to none'),
                            ('http://127.0.0.1:9999/notify/ack', 'unexpected target')):
            with self.subTest(url=url):
                self.setUp()
                self.logs[0]['cse'] += (f'[{stamp(begin + 30_000)} INFO] - org.eclipse.om2m.core.notifier.Notifier \n'
                    f'Sending notify request to: {url}\n[{stamp(begin + 30_000)} INFO] - '
                    f'org.eclipse.om2m.binding.http.RestHttpClient \nRequest to be send: POST {url} HTTP/1.1\n')
                self.assert_missing(self.result(), 'cse', reason)

    def test_cse_log_without_its_request_lines(self):
        self.logs[0]['cse'] = self.logs[0]['cse'].replace('Request to be send', 'x')
        self.assert_missing(self.result(), 'cse', 'announced but not matched')
        self.setUp()
        self.logs[0]['cse'] = ''
        self.assert_missing(self.result(), 'cse', 'no /notify/ack request is logged')

    def test_wrong_mode_is_reported(self):
        self.replace_line('runs', 'polling', 'notification')
        first, _ = self.result()
        self.assertRegex(' '.join(first['issues']), 'acquisition mode')

    def test_clock_attestations(self):
        samples = self.dataset['trials'][0]['clock_samples']
        cases = {'no clock samples': None, 'do not cover': samples[:40], 'no sample for more than': samples[:10] + samples[30:],
                 'moved 2000': [[at, offset + 2_000_000 * (n > 30), e] for n, (at, offset, e) in enumerate(samples)]}
        for reason, value in cases.items():
            with self.subTest(reason=reason):
                self.setUp()
                self.dataset['trials'][0]['clock_samples'] = value
                first, second = self.result()
                self.assertEqual(first['clock'], dict.fromkeys(('device', 'controller', 'cross_process'), False)
                                 if 'moved' in reason else {})
                self.assertIsNone(first['metrics']['confirmation_ms']['value'])
                self.assertRegex(' '.join(first['issues']), reason)
                self.assertTrue(all(second['clock'].values()))

    def test_restarted_or_unconfirmed_services(self):
        for after, reason in (({'error': 'cse: no service listens on port 8080'}, 'no service listens'), (None, 'not recorded'),
                              ({**self.dataset['trials'][0]['deployment'], 'processes': {'cse': [9, 9]}}, 'restarted')):
            with self.subTest(reason=reason):
                self.setUp()
                self.dataset['trials'][0]['deployment_after'] = after
                trials = self.result()
                self.assert_missing(trials, 'cse', reason)
                self.assertEqual(trials[0]['clock'], {})

    def test_wrong_or_missing_build_stops_everything(self):
        for key in ('deployment', 'deployment_after'):
            for value in ({'bundle': 'x', 'sha256': 'c' * 64}, None):
                with self.subTest(key=key, value=value):
                    self.setUp()
                    self.dataset['trials'][1][key]['om2m'] = value
                    self.write()
                    self.path.write_text(json.dumps(self.dataset))
                    before = {p: p.read_bytes() for p in self.path.parent.rglob('*') if p.is_file()}
                    with self.assertRaisesRegex(ValueError, 'T02: OM2M core bundle .*' + (
                            'not the official' if value else 'not recorded')):
                        build(self.path)
                    self.assertEqual(before, {p: p.read_bytes() for p in self.path.parent.rglob('*') if p.is_file()})

    def test_interrupted_trial_is_kept(self):
        trial = self.dataset['trials'][0]
        trial.update(runner_state='INTERRUPTED_OR_IN_PROGRESS', injection_dispatch='INTENT')
        self.write()
        for key in ('raw_records', 'deployment_after', 'clock_samples', 'controller_events'):
            trial.pop(key)
        trials = self.result(write=False)
        self.assertEqual(trials[0]['outcome'], 'other_unresolved')
        self.assert_missing(trials, 'device', 'not captured', 'missing')

    def test_partial_captures_are_not_read(self):
        clean = self.result()
        for name in ('T01.partial-a', 'T02.partial-b'):
            folder = self.path.with_name('live.records') / name
            folder.mkdir()
            for file in FILES.values():
                (folder / file).write_text('{"run_id": "foreign"}\ntruncat')
        (self.path.with_name('built')).rename(self.path.with_name('built-clean'))
        self.assertEqual(self.result(write=False), clean)

    def drop(self, name, select, count=1, trial=0):
        """Remove rows as a writer whose write failed would: the captured file and its hash still agree."""
        begin = self.dataset['trials'][trial]['admitted_at_ms']
        lines = self.logs[trial][name].splitlines(keepends=True)
        chosen = [n for n, line in enumerate(lines) if select(json.loads(line), begin)][:count]
        self.assertTrue(chosen)
        self.logs[trial][name] = ''.join(line for n, line in enumerate(lines) if n not in chosen)
        return len(chosen)

    def add_polling_retrievals(self):
        rows = [json.loads(line) for line in self.logs[0]['attempts-controller'].splitlines()]
        template = rows[0]
        rows += [{**template, 'attempt_id': f'poll-{n}', 'method': 'GET', 'receiver': 'cse', 'class': 'polling_retrieval',
                  'target': 'Network_Device/telemetry/la', 'scope': 'trial', 'run_id': 'run-1',
                  'started_at_ms': self.dataset['trials'][0]['admitted_at_ms'] + 1000 * n + 500} for n in range(20)]
        self.logs[0]['attempts-controller'] = ''.join(json.dumps(row) + '\n' for row in rows)

    def test_lost_rows_with_a_reported_write_failure(self):
        """The reviewer's cases: without the service log each would be a lower count marked complete."""
        in_window = lambda row, begin: begin <= row['started_at_ms'] < begin + 60_000
        cases = {
            '1 polling retrieval': (lambda r, b: r.get('class') == 'polling_retrieval', 1),
            '10 polling retrievals': (lambda r, b: r.get('class') == 'polling_retrieval', 10),
            'all peer readiness': (lambda r, b: r.get('class') == 'peer_readiness', 999),
        }
        message = '[error] [controller] attempt record not written: ENOSPC: no space left on device, write\n'
        for name, (select, count) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.add_polling_retrievals()
                lost = self.drop('attempts-controller', lambda r, b: in_window(r, b) and select(r, b), count)
                self.logs[0]['controller-log'] += message * lost
                self.assert_missing(self.result(), 'controller', f'reports {lost} unrecorded request')

    def test_one_lost_telemetry_request_in_mid_window(self):
        mid = lambda r, b: r.get('class') == 'telemetry_publication' and r['started_at_ms'] == b + 30_000
        # Found by the two records disagreeing, with or without a reported failure.
        self.drop('attempts-device', mid)
        self.assert_missing(self.result(), 'device', '1 TELEMETRY_SENT measurement.s. without a recorded request')
        self.setUp()
        self.drop('attempts-device', mid)
        self.logs[0]['device-log'] += '2026-01-01 00:00:00,000 ERROR device_agent HTTP attempt not recorded: OSError\n'
        self.assert_missing(self.result(), 'device', 'reports 1 unrecorded request')
        # A lost measurement is the reverse case.
        self.setUp()
        self.drop('device', lambda r, b: r['stage'] == 'TELEMETRY_SENT' and r['timestamp_ms'] == b + 30_000)
        self.assert_missing(self.result(), 'device', 'without a TELEMETRY_SENT measurement')

    def test_pairs_across_the_edges_of_the_window(self):
        begin = self.dataset['trials'][0]['admitted_at_ms']
        for edge in (begin, begin + 60_000):
            row = f'"stage": "TELEMETRY_SENT", "timestamp_ms": {edge}'
            self.replace_line('device', row, f'"stage": "TELEMETRY_SENT", "timestamp_ms": {edge - 2}')
        first, _ = self.result()
        self.assertEqual(first['issues'], [])

    def test_one_loss_at_an_edge_is_not_hidden(self):
        for offset in (0, 59_000):
            with self.subTest(offset=offset):
                self.setUp()
                self.drop('attempts-device', lambda r, b: r.get('class') == 'telemetry_publication'
                          and r['started_at_ms'] == b + offset)
                self.assert_missing(self.result(), 'device', 'without a recorded request')

    def test_service_log_is_required(self):
        for case in ('not captured', 'unreadable', 'not the output of the service'):
            with self.subTest(case=case):
                self.setUp()
                self.write()
                trial = self.dataset['trials'][0]
                if case == 'not captured':
                    del trial['raw_records']['logs']['device-log']
                elif case == 'unreadable':
                    trial['raw_records']['logs']['device-log'] = {'error': 'PermissionError'}
                else:
                    trial['deployment']['service_logs']['device'] = False
                self.assert_missing(self.result(write=False), 'device', 'service log')

    def test_lost_measurement_in_the_service_log_is_reported(self):
        self.logs[0]['controller-log'] += '[error] [controller] measurement not written: ENOSPC\n'
        self.logs[1]['device-log'] += 'ERROR device_agent measurement COMMAND_EXECUTED not written: OSError\n'
        first, second = self.result()
        self.assertRegex(' '.join(first['issues']), 'controller service log reports 1 unwritten')
        self.assertRegex(' '.join(second['issues']), 'device service log reports 1 unwritten')

    def test_service_log_content_is_not_shared(self):
        self.logs[0]['controller-log'] += 'Viewer-0123456789abcdef01234567 attempt record not written: x\n'
        self.result()
        shared = b''.join(p.read_bytes() for p in (self.path.parent / 'built').rglob('*') if p.is_file())
        self.assertNotIn(b'Viewer-0123', shared)

    def test_revision_or_settings_changed_during_the_trial(self):
        for key, value in (('revision', {'commit': 'f' * 40, 'modified': False}), ('settings_sha256', 'e' * 64)):
            with self.subTest(key=key):
                self.setUp()
                self.dataset['trials'][1]['deployment_after'][key] = value
                _, second = self.result()
                self.assertRegex(' '.join(second['issues']), f'{key} changed')

    def test_a_noisy_clock_sample_does_not_hide_a_step(self):
        samples = self.dataset['trials'][0]['clock_samples']
        stepped = [[at, offset + 50_000 * (n > 30), error] for n, (at, offset, error) in enumerate(samples)]
        stepped[10][2] = 30_000
        noisy = [list(row) for row in samples]
        noisy[10][2] = 1_001
        for value, reason, flags in ((stepped, 'moved 50', False), (noisy, 'uncertain by more than 1000 us', None)):
            with self.subTest(reason=reason):
                self.setUp()
                self.dataset['trials'][0]['clock_samples'] = value
                first, second = self.result()
                self.assertEqual(first['clock'], {} if flags is None else
                                 dict.fromkeys(('device', 'controller', 'cross_process'), flags))
                self.assertRegex(' '.join(first['issues']), reason)
                self.assertTrue(all(second['clock'].values()))

    def test_unreadable_or_invalid_measurements_are_reported(self):
        damage = {'FAULT_DETECTED': lambda line: line[:-20] + '\n', 'CONTROL_CONFIRMED': lambda line: '{broken\n',
                  'TELEMETRY_ACQUIRED': lambda line: line.replace('"timestamp_ms"', '"time"')}
        for stage, change in damage.items():
            with self.subTest(stage=stage):
                self.setUp()
                line, = [x for x in self.logs[0]['controller'].splitlines(keepends=True) if stage in x]
                self.replace_line('controller', line, change(line))
                first, second = self.result()
                self.assertRegex(' '.join(first['issues']), 'raw log controller: 1 unreadable or invalid')
                self.assertEqual(second['issues'], [])

    def test_missing_event_history_is_reported(self):
        del self.dataset['trials'][0]['controller_events']
        first, _ = self.result()
        self.assertRegex(' '.join(first['issues']), 'no Controller event history')

    def test_create_without_its_notification_is_reported(self):
        begin = self.dataset['trials'][1]['admitted_at_ms']
        url = 'http://127.0.0.1:1880/notify/telemetry'
        entry = (f'[{stamp(begin + 30_005)} INFO] - org.eclipse.om2m.core.notifier.Notifier \nSending notify request to: {url}\n'
                 f'[{stamp(begin + 30_005)} INFO] - org.eclipse.om2m.binding.http.RestHttpClient \nRequest to be send: POST {url} HTTP/1.1\n')
        self.replace_line('cse', entry, '', trial=1)
        _, second = self.result()
        self.assertIsNone(second['http']['count'])
        self.assertRegex(' '.join(second['issues']), '1 telemetry CREATE.s. without a logged notification')
        # The Device's own note of a failed publish explains it.
        (self.path.with_name('built')).rename(self.path.with_name('built-lost'))
        self.logs[1]['device-log'] += 'WARNING device_agent telemetry 31 not published: TIMEOUT\n'
        _, second = self.result()
        self.assertIsNotNone(second['http']['count'])

    def test_saved_tokens_are_refused(self):
        secret = self.path.with_name('platform.env')
        value = 'synthetic-internal-value'
        secret.write_text(f'# synthetic\nINTERNAL_TOKEN={value}\n')
        with patch.object(deployment, 'SECRETS_FILE', secret, create=True), patch.dict(os.environ, clear=False):
            os.environ.pop('INTERNAL_TOKEN', None)
            with self.assertRaisesRegex(ValueError, 'contains a token') as caught:
                deployment.check_public(f'x {value} y')
            self.assertNotIn(value, str(caught.exception))
            deployment.check_public('harmless')
            secret.write_text('not a settings line\n')
            with self.assertRaisesRegex(ValueError, 'secrets file is unreadable'):
                deployment.check_public('harmless')

    def test_private_text_is_refused(self):
        self.write()
        for text in ('/home/someone/x', 'CDevice-' + 'a' * 24):
            self.dataset['trials'][0]['setup'] = {'environment': text}
            self.path.write_text(json.dumps(self.dataset))
            with self.assertRaisesRegex(ValueError, 'dataset: contains'):
                build(self.path)


class WriterMessages(unittest.TestCase):
    """Make the real writers of A and B fail; a changed message must fail here, not pass unnoticed."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)  # a folder cannot be opened for writing

    def count(self, output, actor, kind):
        return build_evidence.write_failures(output.encode())[actor][kind]

    def test_device_writers(self):
        from device_agent.attempts import AttemptLog
        from device_agent.measurements import MeasurementLog
        from om2m.client import OM2MClient
        with self.assertLogs(level='WARNING') as logs:
            AttemptLog(self.folder).record({'attempt_id': 'a', 'started_at_ms': 1, 'method': 'GET', 'target': 'x'}, 'cse')
            MeasurementLog(self.folder).record(run_id='r', stage='TELEMETRY_SENT', timestamp_ms=1)
            client = OM2MClient.__new__(OM2MClient)
            client._on_request = lambda _: 1 / 0
            client._report('ri', 'GET', 'op', 'path')
        output = '\n'.join(logs.output)
        self.assertEqual(self.count(output, 'device', 'HTTP attempt'), 2)
        self.assertEqual(self.count(output, 'device', 'measurement'), 1)

    def test_controller_writers(self):
        script = ("const {createJournal}=require('./controller/lib/journal');"
                  "createJournal({dir: process.argv[1]})('attempt', {});")
        # A folder below a regular file cannot be created on any system. The null device is no such
        # file on Windows, where Node.js can create a folder with its name.
        with TemporaryDirectory() as folder:
            file = Path(folder) / 'file'
            file.write_bytes(b'')
            journal = subprocess.run(['node', '-e', script, str(file)], cwd=ROOT, capture_output=True,
                                     encoding='utf-8', check=True, timeout=30)
            self.assertEqual((list(Path(folder).iterdir()), file.read_bytes()), ([file], b''))
        self.assertEqual(self.count(journal.stderr, 'controller', 'HTTP attempt'), 1)
        # The Controller core prints its measurement failure itself; the text is checked in its source.
        source = (ROOT / 'controller' / 'lib' / 'core.js').read_text()
        message, = re.findall(r'this\.log\.error\(`(measurement[^`$]*)\$\{e\.message\}`\)', source)
        self.assertEqual(self.count(message, 'controller', 'measurement'), 1)

    def test_unpublished_telemetry_message(self):
        source = (ROOT / 'device_agent' / 'agent.py').read_text()
        message, = re.findall(r'log\.warning\("(telemetry %s not published: %s)"', source)
        self.assertRegex(message % (7, 'TIMEOUT'), build_evidence.TELEMETRY_UNSENT)


class DeploymentTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()

    def test_core_bundle(self):
        (self.home / 'plugins').mkdir()
        (self.home / 'configuration').mkdir()
        config = self.home / 'configuration' / 'config.ini'
        config.write_text('osgi.bundles=other')
        with self.assertRaisesRegex(DeploymentError, 'has 0'):
            core_bundle(self.home)
        jar = self.home / 'plugins' / 'org.eclipse.om2m.core_1.1.0.lab.jar'
        jar.write_bytes(b'lab build')
        (self.home / 'plugins' / 'org.eclipse.om2m.core.service_1.jar').touch()
        with self.assertRaisesRegex(DeploymentError, 'does not load'):
            core_bundle(self.home)
        config.write_text(f'osgi.bundles={jar.name}@3\\:start')
        with self.assertRaisesRegex(DeploymentError, 'not the official OM2M 1.4.1 build'):
            require_official(core_bundle(self.home))
        (self.home / 'plugins' / 'org.eclipse.om2m.core_2.jar').touch()
        with self.assertRaisesRegex(DeploymentError, 'has 2'):
            core_bundle(self.home)

    def test_port_in_use_refuses_a_start(self):
        with socket.create_server(('127.0.0.1', 0)) as server:
            port = server.getsockname()[1]
            self.assertEqual(deployment.listeners(port), ({os.getpid()}, True))
            settings = {'cse_base_url': f'http://127.0.0.1:{port}/x', 'controller_url': 'http://127.0.0.1:1',
                        'device_url': 'http://127.0.0.1:2'}
            with patch('deployment.settings_in_use', return_value=settings), \
                    patch('deployment.related_processes', return_value={}), \
                    self.assertRaisesRegex(DeploymentError, f'port {port}'):
                deployment.check_stopped(self.home)

    def test_process_that_shares_the_logs_is_found(self):
        (self.home / 'device_agent.py').write_text('print("up", flush=True)\nimport time\ntime.sleep(60)\n')
        process = subprocess.Popen([sys.executable, '-m', 'device_agent'], cwd=self.home, stdout=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        process.stdout.readline()
        self.assertEqual(deployment.related_processes(self.home), {process.pid: 'device'})
        self.assertEqual(deployment.related_processes(self.home / 'other'), {})

    def test_capture_is_exact_and_follows_one_rotation(self):
        log = self.home / 'log.out'
        paths = {'cse': log}
        log.write_bytes(b'old\n')
        start = mark(paths)
        with log.open('ab') as stream:
            stream.write(b'one\n')
        log.rename(self.home / 'log.out.1')
        log.write_bytes(b'two\n')
        rows, end = capture(paths, [start], self.home / 'T01')
        self.assertEqual((self.home / 'T01' / 'log.out').read_bytes(), b'one\ntwo\n')
        self.assertEqual((rows['cse']['sha256'], end), (digest(b'one\ntwo\n'), mark(paths)))
        # A folder left by an unrecorded capture is kept under another name, never overwritten.
        capture(paths, [end], self.home / 'T01')
        aside, = self.home.glob('T01.partial-*')
        self.assertEqual((aside / 'log.out').read_bytes(), b'one\ntwo\n')
        self.assertEqual((self.home / 'T01' / 'log.out').read_bytes(), b'')
        # Truncated in place, then replaced: the older mark is unusable, the trial's own still works.
        log.write_bytes(b'')
        self.assertIn('truncated', capture(paths, [end], self.home / 'T02')[0]['cse']['error'])
        log.write_bytes(b'three\n')
        rows, _ = capture(paths, [{'cse': [1, 5]}, {'cse': [log.stat().st_ino, 0]}], self.home / 'T03')
        self.assertIn('not included', rows['cse']['note'])
        log.unlink()
        self.assertIn('missing', capture(paths, [end], self.home / 'T04')[0]['cse']['error'])

    def test_service_logs_are_captured_from_the_launch_folder(self):
        paths = deployment.raw_paths(self.home)
        for actor in ('device', 'controller'):
            self.assertEqual(paths[f'{actor}-log'], deployment.ROOT / 'runtime' / 'platform' / f'{actor}.log')
        folder = self.home / 'runtime' / 'platform'
        folder.mkdir(parents=True)
        with patch.object(deployment, 'ROOT', self.home), open(folder / 'device.log', 'ab') as log:
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], stderr=log)
            try:
                self.assertTrue(deployment.writes_to_log(child.pid, 'device'))
                self.assertFalse(deployment.writes_to_log(os.getpid(), 'device'))
            finally:
                child.kill()
                child.wait()

    def test_run_mode(self):
        path = self.home / 'runs.jsonl'
        with self.assertRaisesRegex(DeploymentError, 'missing'):
            deployment.run_mode(path, 'r')
        path.write_text('{"run_id":"r","acquisition_mode":"polling"}\n')
        self.assertEqual(deployment.run_mode(path, 'r'), 'polling')
        with self.assertRaisesRegex(DeploymentError, '0 times'):
            deployment.run_mode(path, 'other')

    def test_clock_samples_are_stable(self):
        with deployment.ClockWatch(0.01) as watch:
            pass
        self.assertGreaterEqual(len(watch.samples), 2)
        self.assertLess(max(s['offset_us'] for s in watch.samples) - min(s['offset_us'] for s in watch.samples), 1000)


if __name__ == '__main__':
    unittest.main()
