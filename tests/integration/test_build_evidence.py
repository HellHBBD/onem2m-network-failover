"""Evidence builder and deployment checks, on synthetic records only."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import analyze
from build_evidence import build
import deployment
from deployment import DeploymentError, OFFICIAL_CORE_SHA256, capture, core_bundle, digest, mark, require_official
from experiment import plan

START = 1_800_000_000_000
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
            'cse': ''.join(cse)})
        facts = {'revision': {'commit': 'a' * 40, 'modified': False}, 'settings_sha256': 'b' * 64,
                 'settings': SETTINGS, 'om2m': {'bundle': 'core.jar', 'sha256': OFFICIAL_CORE_SHA256},
                 'processes': {'cse': [1, 1], 'controller': [2, 1], 'device': [3, 1]}}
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
        self.assert_missing(self.result(), 'device', '60 TELEMETRY_SENT measurement.* but 50 recorded')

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

    def test_private_text_is_refused(self):
        self.write()
        for text in ('/home/someone/x', 'CDevice-' + 'a' * 24):
            self.dataset['trials'][0]['setup'] = {'environment': text}
            self.path.write_text(json.dumps(self.dataset))
            with self.assertRaisesRegex(ValueError, 'dataset: contains'):
                build(self.path)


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
