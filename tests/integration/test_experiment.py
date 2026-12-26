"""Offline runner tests with synthetic clocks and a loopback client smoke test."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from acceptance import run_checks
from analysis_evidence import http_counts
from api_client import APIError, Client, FramedConnection
import deployment
from deployment import DeploymentError, OFFICIAL_CORE_SHA256, mark
import experiment
from experiment import Recorder, execute, finish, load_dataset, one_slot, plan, problems, slot_range, write_json
from mock_api import Handler, MockAPI, MockServer
from test_acceptance_transport import TOKEN, running


class RunnerTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'dataset.json'
        self.dataset = plan('synthetic experiment', 'mock')
        write_json(self.path, self.dataset, create=True)
        self.slot = self.dataset['schedule'][0]
        self.client = Mock()
        self.client.status.return_value = {'run_id': 'initial'}
        self.client.reset.return_value = 'new-run'
        self.client.call.return_value = {'run_id': 'new-run', 'items': []}

    def read(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def test_plan_order_and_exclusive_creation(self):
        schedule = self.dataset['schedule']
        self.assertEqual(len(schedule), 40)
        self.assertEqual(len({slot['trial_id'] for slot in schedule}), 40)
        for index in range(20):
            a, b = schedule[2 * index:2 * index + 2]
            self.assertEqual(a['pair_id'], b['pair_id'])
            self.assertEqual(a['scenario'], b['scenario'])
            self.assertEqual((a['condition'], b['condition']), ('polling', 'notification') if index % 2 == 0
                             else ('notification', 'polling'))
        with self.assertRaises(FileExistsError):
            write_json(self.path, {}, create=True)
        self.assertEqual(self.dataset, self.read())

    def test_setup_failure_excluded(self):
        self.client.reset.side_effect = APIError('reset failed')
        with self.assertRaisesRegex(APIError, 'reset failed'):
            execute(self.client, self.dataset, self.path, self.slot, {}, 5)
        self.client.inject.assert_not_called()
        self.assertEqual(len(self.read()['setup_failures']), 1)
        self.assertEqual(self.read()['trials'], [])

    def test_setup_reset_uncertainty_survives_persistence(self):
        for uncertain in (False, True):
            self.client.reset.side_effect = APIError('reset acknowledgement unavailable', uncertain=uncertain)
            with self.assertRaisesRegex(APIError, 'reset acknowledgement unavailable'):
                execute(self.client, self.dataset, self.path, self.slot, {}, 5)
        failures = self.read()['setup_failures']
        self.assertEqual([(row.get('operation'), row.get('uncertain')) for row in failures],
                         [('reset', False), ('reset', True)])
        self.assertEqual(failures[0]['reason'], failures[1]['reason'])
        self.assertEqual(self.read()['trials'], [])
        self.client.inject.assert_not_called()

    def test_expired_window_after_checkpoint_or_before_send(self):
        for delay in ('checkpoint', 'before-send', 'none'):
            with self.subTest(delay=delay):
                dataset = plan('expiry', 'mock')
                now = 0
                transmissions = []
                ready = {'run_id': 'new-run', 'control_status': 'IDLE', 'active_path': 'A',
                         'pending_command_id': None, 'last_command_id': None}
                self.client.status.side_effect = [{'run_id': 'initial'}, ready, ready]

                def persist(path, data):
                    nonlocal now
                    write_json(path, data)
                    if delay == 'checkpoint':
                        now = 61

                def inject(*_):
                    nonlocal now
                    if delay == 'before-send':
                        now = 60
                    self.client.on_send('/api/test/scenario', 'post')
                    transmissions.append(now)
                    self.client.on_sent('/api/test/scenario', 'post')
                    return {'run_id': 'new-run', 'scenario': 'PERSISTENT'}

                self.client.inject.reset_mock(side_effect=True)
                self.client.inject.side_effect = inject
                with patch('experiment.wait_status'), patch('experiment.normal', return_value=True), \
                        patch('experiment.time.monotonic', side_effect=lambda: now), \
                        patch('experiment.now_ms', side_effect=lambda: now * 1000), \
                        patch('experiment.write_json', side_effect=persist):
                    execute(self.client, dataset, self.path, self.slot, {}, 5, sleep=lambda _: None)
                trial, = self.read()['trials']
                self.assertEqual((trial['admitted_at_ms'], trial['window_end_ms']), (0, 60_000))
                if delay == 'none':
                    self.assertEqual(trial['injection_dispatch'], 'ACKNOWLEDGED')
                    self.assertEqual(transmissions, [0])
                else:
                    self.assertEqual(transmissions, [])
                    self.assertEqual(trial['injection_dispatch'], 'NOT_SENT')
                    self.assertIn('window expired', trial['injection_error'])
                    self.assertEqual(trial['runner_http_attempts'], [])
                    if delay == 'checkpoint':
                        self.client.inject.assert_not_called()

    def test_admission_precedes_failed_send_and_survives(self):
        initial = {'run_id': 'new-run', 'control_status': 'IDLE', 'active_path': 'A',
                   'pending_command_id': None, 'last_command_id': None}
        self.client.status.side_effect = [{'run_id': 'initial'}, initial, initial]

        def inject(*_):
            self.assertEqual(self.read()['trials'][0]['runner_state'], 'INTERRUPTED_OR_IN_PROGRESS')
            self.assertEqual(self.read()['trials'][0]['injection_dispatch'], 'INTENT')
            self.client.on_send('/api/test/scenario', 'post')
            self.client.on_sent('/api/test/scenario', 'post')
            raise APIError('injection response lost', uncertain=True)

        self.client.inject.side_effect = inject
        with patch('experiment.wait_status'), patch('experiment.normal', return_value=True):
            execute(self.client, self.dataset, self.path, self.slot, {}, 5, sleep=lambda _: None)
        trial, = self.read()['trials']
        self.assertEqual(trial['window_end_ms'] - trial['admitted_at_ms'], 60_000)
        self.assertEqual(trial['injection_error'], 'injection response lost')
        self.assertEqual(trial['injection_dispatch'], 'UNCERTAIN')
        self.assertEqual(len(trial['runner_http_attempts']), 1)
        self.assertEqual(trial['runner_state'], 'OBSERVATION_WINDOW_ENDED')

    def test_interrupt_keeps_record(self):
        self.client.status.side_effect = [{'run_id': 'initial'}, {'run_id': 'new-run'}]
        self.client.inject.side_effect = KeyboardInterrupt
        with patch('experiment.wait_status'), patch('experiment.normal', return_value=True):
            with self.assertRaises(KeyboardInterrupt):
                execute(self.client, self.dataset, self.path, self.slot, {}, 5, sleep=lambda _: None)
        trial, = self.read()['trials']
        self.assertEqual(trial['runner_state'], 'INTERRUPTED_OR_IN_PROGRESS')

    def test_killed_runner_preserves_applied_but_unacknowledged_dispatch(self):
        applied, release = Event(), Event()
        observed = []

        class WithheldReply(MockAPI):
            def write(self, route, body):
                result = super().write(route, body)
                if route == '/api/test/scenario':
                    observed.append(body)
                    applied.set()
                    release.wait(12)
                return result

        class DisposableReceiver(MockServer):
            def handle_error(self, request, address):
                if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
                    super().handle_error(request, address)

        env = {**os.environ, 'TEST_MODE': 'true', 'TEST_TOKEN': 'isolated-runner-fixture'}
        with DisposableReceiver(0, WithheldReply(test_mode=True, token=env['TEST_TOKEN'])) as server:
            url = f'http://127.0.0.1:{server.server_port}'
            cmd = [sys.executable, '-B', str(Path(__file__).with_name('experiment.py')), 'trial',
                   '--kind', 'mock', '--url', url, '--confirm-target', url, '--dataset', str(self.path),
                   '--slot', '1', '--timeout', '10']
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
            worker.start()
            try:
                with subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                    try:
                        self.assertTrue(applied.wait(9), f'Injection not applied; child status {child.poll()}')
                    finally:
                        if child.poll() is None:
                            child.kill()
                        child.wait(timeout=3)
                trial, = self.read()['trials']
                self.assertEqual(observed, [{'run_id': trial['run_id'], 'scenario': 'PERSISTENT'}])
                self.assertEqual(trial['runner_state'], 'INTERRUPTED_OR_IN_PROGRESS')
                self.assertEqual(trial['injection_dispatch'], 'INTENT')
                self.assertIsNone(trial['injection'])
                attempts = trial['runner_http_attempts']
                complete = {'http_coverage': dict.fromkeys(('runner', 'device', 'controller', 'cse'), 'sender_complete')}
                counts = http_counts(trial, complete, attempts)
                self.assertFalse(counts['complete'])
                self.assertIsNone(counts['count'])
                self.assertIsNone(counts['observed_lower_bound'])
                evidence = dict(attempt_id='independent', run_id=trial['run_id'], sender='runner',
                                receiver='controller', started_at_ms=trial['admitted_at_ms'],
                                scope='trial', observation='receiver', **{'class': 'fault_injection'})
                counts = http_counts(trial, complete, [evidence])
                self.assertEqual(counts['observed_lower_bound'], 1)
                self.assertFalse(counts['complete'])
                counts = http_counts(trial, complete, [dict(evidence, observation='sender')])
                self.assertEqual(counts['count'], 1)
                rerun = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(rerun.returncode, 0)
                self.assertIn('admitted slots cannot be rerun', rerun.stderr)
                self.assertEqual(len(observed), 1)
                self.assertEqual(self.read()['trials'], [trial])
            finally:
                release.set()
                server.shutdown()
                worker.join(timeout=3)

    def test_completed_injection_persists_acknowledgement_and_attempt(self):
        ready = {'run_id': 'new-run', 'control_status': 'IDLE', 'active_path': 'A',
                 'pending_command_id': None, 'last_command_id': None}
        self.client.status.side_effect = [{'run_id': 'initial'}, ready, ready]

        def acknowledged(*_):
            self.client.on_send('/api/test/scenario', 'post')
            self.client.on_sent('/api/test/scenario', 'post')
            return {'run_id': 'new-run', 'scenario': 'PERSISTENT'}

        self.client.inject.side_effect = acknowledged
        with patch('experiment.wait_status'), patch('experiment.normal', return_value=True):
            execute(self.client, self.dataset, self.path, self.slot, {}, 5, sleep=lambda _: None)
        trial, = self.read()['trials']
        self.assertEqual(trial['injection_dispatch'], 'ACKNOWLEDGED')
        self.assertEqual(trial['injection']['run_id'], 'new-run')
        self.assertEqual(sum(row['scope'] == 'trial' for row in trial['runner_http_attempts']), 1)


    def test_event_history_is_captured_only_after_the_window(self):
        ready = {'run_id': 'new-run', 'control_status': 'SUCCESS', 'active_path': 'B',
                 'pending_command_id': None, 'last_command_id': 'cmd'}
        event = {'run_id': 'new-run', 'event_id': 'synthetic-event', 'timestamp': '2026-01-01T00:00:00Z',
                 'type': 'ACK', 'message': 'Synthetic result transition', 'command_id': 'cmd'}
        for name, reply in (('captured', {'run_id': 'new-run', 'items': [event]}),
                            ('run-changed', {'run_id': 'later-run', 'items': []}),
                            ('unavailable', APIError('HTTP 503'))):
            with self.subTest(case=name):
                dataset, now = plan('events', 'mock'), 0

                def sleep(seconds):
                    nonlocal now
                    now += seconds

                def call(path, *, query):
                    self.assertEqual((path, query), ('/api/events', '?limit=200'))
                    self.assertGreaterEqual(now * 1000, dataset['trials'][0]['window_end_ms'])
                    if isinstance(reply, APIError):
                        raise reply
                    return reply

                self.client.status.side_effect = [{'run_id': 'initial'}, ready, ready]
                self.client.inject.side_effect = lambda *_: {'run_id': 'new-run', 'scenario': 'PERSISTENT'}
                self.client.call.side_effect = call
                with patch('experiment.wait_status'), patch('experiment.normal', return_value=True), \
                        patch('experiment.time.monotonic', side_effect=lambda: now), \
                        patch('experiment.now_ms', side_effect=lambda: int(now * 1000)):
                    execute(self.client, dataset, self.path, self.slot, {}, 5, sleep=sleep)
                trial, = self.read()['trials']
                if name == 'captured':
                    self.assertEqual(trial['controller_events'],
                                     {'requested_at_ms': trial['window_end_ms'], **reply})
                    self.assertNotIn('controller_events_error', trial)
                else:
                    self.assertNotIn('controller_events', trial)
                    self.assertTrue(trial['controller_events_error'])


class ClientSmoke(unittest.TestCase):
    def test_experiment_cli_reports_applied_reset_with_lost_acknowledgement(self):
        writes = []

        class ResetReplyLost(Handler):
            def send_payload(self, status, data, content_type, **kwargs):
                if self.command != 'POST':
                    return super().send_payload(status, data, content_type, **kwargs)
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('X-Dashboard-Mock', 'true')
                self.send_header('Content-Length', str(len(data) + 10))
                self.end_headers()
                self.wfile.write(data)

        class RecordingAPI(MockAPI):
            def write(self, path, body):
                writes.append(path)
                return super().write(path, body)

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'dataset.json'
            write_json(path, plan('reset response loss', 'mock'), create=True)
            api = RecordingAPI(test_mode=True, token=TOKEN)
            server = MockServer(0, api)
            server.RequestHandlerClass = ResetReplyLost
            before = api.timeline.run_id
            with running(server) as url:
                args = [sys.executable, '-B', str(Path(__file__).with_name('experiment.py')), 'trial',
                        '--kind', 'mock', '--url', url, '--confirm-target', url, '--dataset', str(path), '--slot', '1']
                result = subprocess.run(args, timeout=5, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn('reset:', result.stderr)
            self.assertIn('execution uncertain', result.stderr)
            self.assertIn('incomplete HTTP response body', result.stderr)
            self.assertNotIn(TOKEN, result.stderr)
            self.assertNotEqual(api.timeline.run_id, before)
            self.assertEqual(writes, ['/api/test/reset'])
            dataset = json.loads(path.read_text())
            self.assertEqual(dataset['trials'], [])
            failure, = dataset['setup_failures']
            self.assertEqual((failure['operation'], failure['uncertain']), ('reset', True))

    def test_connection_delay_cannot_dispatch_expired_injection(self):
        api = MockAPI(test_mode=True, token=TOKEN)
        now = 0
        connect = FramedConnection.connect

        def delayed(connection):
            nonlocal now
            connect(connection)
            if client.on_sent is not None:
                now = 61

        with TemporaryDirectory() as directory, running(MockServer(0, api)) as url:
            client = Client(url, 'mock', confirm=url)
            dataset = plan('connection delay', 'mock')
            path = Path(directory) / 'dataset.json'
            with patch('experiment.wait_status'), patch('experiment.normal', return_value=True), \
                    patch('experiment.time.monotonic', side_effect=lambda: now), \
                    patch.object(FramedConnection, 'connect', delayed):
                row = execute(client, dataset, path, dataset['schedule'][0], {}, 5, sleep=lambda _: None)
            self.assertEqual(row['injection_dispatch'], 'NOT_SENT')
            self.assertIn('window expired', row['injection_error'])
            self.assertFalse(any(r['scope'] == 'trial' for r in row['runner_http_attempts']))
            self.assertEqual(api.timeline.scenario, 'NORMAL')

    def test_loopback_target_auth_and_blocked_reporting(self):
        env = {'TEST_MODE': 'true', 'TEST_TOKEN': 'synthetic-runner-test'}
        with MockServer(0, MockAPI(test_mode=True, token=env['TEST_TOKEN'])) as server, patch.dict(os.environ, env):
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                client = Client(url, 'mock', confirm=url)
                original = client.status()['run_id']
                report = run_checks(client, ['F16', 'F21', 'F22'], 5)
                self.assertEqual([r['result'] for r in report['checks']], ['MOCK_PASS', 'MOCK_PASS', 'BLOCKED'])
                self.assertEqual(client.status()['run_id'], original)
                self.assertNotIn(env['TEST_TOKEN'], json.dumps(report))
                with self.assertRaises(APIError):
                    Client(url, 'mock').reset(original)
                with self.assertRaises(APIError):
                    Client(url, 'live').status()
                with self.assertRaises(ValueError):
                    Client('http://192.0.2.1:1880', 'live')
                run_id = client.reset(original)
                self.assertNotEqual(run_id, original)
                self.assertEqual(client.inject(run_id, 'PERSISTENT')['run_id'], run_id)
            finally:
                server.shutdown()
                thread.join(timeout=3)


class LiveRunnerTest(unittest.TestCase):
    """Admission checks and record capture with a synthetic deployment."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.log = self.home / 'log.out'
        self.log.write_text('before\n')
        self.paths = {'cse': self.log, 'runs': self.home / 'runs.jsonl',
                      **{name: self.home / file for name, file in deployment.SERVICE_LOGS.items()}}
        for name in ('runs', *deployment.SERVICE_LOGS):
            self.paths[name].touch()
        self.facts = {'revision': {'commit': 'a' * 40, 'modified': False}, 'settings_sha256': 'b',
                      'settings': {'cse_base_url': 'http://127.0.0.1:8080/x', 'controller_url': 'http://127.0.0.1:1880',
                                   'device_url': 'http://127.0.0.1:8001'},
                      'om2m': {'sha256': OFFICIAL_CORE_SHA256}, 'processes': {'cse': [1, 2]}}
        self.args = Mock(kind='live', action='trial', slot=1, observe=5, dataset=self.home / 'live.json',
                         cse_home=self.home)
        self.dataset = plan('live fixture', 'live')
        self.dataset['raw_log_mark'] = mark(self.paths)
        self.setup_file = self.home / 'setup.json'
        self.attestation = {'condition': 'polling', 'dashboard_refresh_off': True, **dict.fromkeys(
            ('platform_validation', 'mode_and_subscriptions', 'software_revision', 'config_revision',
             'environment', 'clock_quality', 'measurement_sources'), 'recorded')}
        self.setup_file.write_text(json.dumps(self.attestation))
        self.client = Mock(port=1880, authorized=True)
        ready = {'run_id': 'new-run', 'control_status': 'IDLE', 'active_path': 'A',
                 'pending_command_id': None, 'last_command_id': None}
        self.client.status.side_effect = [{'run_id': 'initial'}, *[ready] * 5]
        self.client.reset.return_value = 'new-run'
        self.client.call.return_value = {'run_id': 'new-run', 'items': []}
        self.inspect = patch('experiment.deployment.inspect', side_effect=lambda: (self.facts, self.home)).start()
        patch('experiment.deployment.raw_paths', return_value=self.paths).start()
        self.mode = patch('experiment.deployment.run_mode', return_value='polling').start()
        patch('experiment.wait_status').start()
        patch('experiment.normal', return_value=True).start()
        patch.dict(os.environ, {'TEST_MODE': 'true', 'TEST_TOKEN': 'test', 'TELEMETRY_ACQUISITION_MODE': 'polling'}).start()
        self.addCleanup(patch.stopall)

    def run_one(self):
        # execute() binds its defaults at definition, so shorten the window and the waits here.
        short = lambda *args, **kw: execute(*args, **kw, sleep=lambda _: None, window_ms=50)
        with patch('experiment.execute', side_effect=short):
            return one_slot(self.args, self.client, self.dataset, self.setup_file)

    def refused(self, reason):
        with self.assertRaisesRegex((APIError, DeploymentError, ValueError), reason):
            self.run_one()
        saved = json.loads(self.args.dataset.read_text())
        self.assertEqual(saved['trials'], [])
        self.assertRegex(saved['setup_failures'][-1]['reason'], reason)
        self.client.inject.assert_not_called()

    def test_trial_records_deployment_clock_and_new_log_bytes(self):
        self.client.inject.side_effect = lambda *_: self.log.write_text('before\nduring\n')
        trial = self.run_one()
        self.assertEqual(problems(trial), [])
        self.assertEqual(trial['deployment']['om2m']['sha256'], OFFICIAL_CORE_SHA256)
        self.assertEqual(trial['deployment_after']['processes'], self.facts['processes'])
        self.assertGreaterEqual(len(trial['clock_samples']), 1)
        self.assertEqual((self.home / 'live.records' / 'T01' / 'log.out').read_text(), 'during\n')
        self.assertEqual(self.dataset['raw_log_mark'], mark(self.paths))

    def test_refusals_before_admission(self):
        self.inspect.side_effect = DeploymentError('not the official OM2M 1.4.1 build')
        self.refused('not the official')
        self.inspect.side_effect = lambda: (self.facts, self.home)
        self.facts['revision']['modified'] = True
        self.refused('uncommitted changes')
        self.facts['revision']['modified'] = False
        self.client.port = 1999
        self.refused('not the Controller')
        self.client.port = 1880
        self.setup_file.write_text(json.dumps({**self.attestation, 'environment': '/home/someone'}))
        self.refused('personal path')

    def test_wrong_controller_mode_is_a_setup_failure(self):
        self.mode.return_value = 'notification'
        self.refused('runs in notification mode')

    def test_changed_deployment_is_refused(self):
        self.dataset['trials'].append({'deployment': {**self.facts, 'settings_sha256': 'other'}})
        with self.assertRaisesRegex(DeploymentError, 'differs from the first admitted trial: settings_sha256'):
            Recorder(self.dataset, self.args.dataset)

    def test_interrupted_trial_is_finished_once_and_not_replaced(self):
        self.client.inject.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_one()
        time.sleep(0.06)
        saved = load_dataset(self.args)
        self.assertNotIn('raw_records', saved['trials'][0])
        self.args.slot = 2
        with self.assertRaisesRegex(APIError, 'run the finish command first'):
            one_slot(self.args, self.client, saved, self.setup_file)
        self.args.slot = 1
        with self.assertRaisesRegex(APIError, 'cannot be rerun'):
            one_slot(self.args, self.client, saved, self.setup_file)
        with patch('experiment.SETTLE_S', 0):
            trial = finish(self.args, self.client)
        self.assertEqual(trial['runner_state'], 'INTERRUPTED_OR_IN_PROGRESS')
        self.assertIn('controller_events', trial)
        self.assertIn('raw_records', load_dataset(self.args)['trials'][0])
        with self.assertRaisesRegex(APIError, 'already saved'):
            finish(self.args, self.client)

    # Interruptions --------------------------------------------------------------------

    def interrupt(self, target, *, when='before', nth=1, error=None):
        """Patch a function to press Ctrl+C (or fail) before or after its nth call."""
        module, name = target
        original, calls = getattr(module, name), 0

        def wrapped(*args, **kw):
            nonlocal calls
            calls += 1
            if calls == nth and when == 'before':
                self.press(error)
            result = original(*args, **kw)
            if calls == nth and when == 'after':
                self.press(error)
            return result
        return patch.object(module, name, wrapped)

    @staticmethod
    def press(error=None):
        if error:
            raise error
        signal.raise_signal(signal.SIGINT)

    def run_deployment(self, slot=1):
        """run_slot() with a stand-in for nf.py start; returns the process it started."""
        self.args.slot = slot
        self.args.action = 'run'
        self.args.url = 'http://127.0.0.1:1880'
        self.args.setup = self.setup_file
        self.args.controller_cmd = 'none'
        if not self.args.dataset.exists():
            write_json(self.args.dataset, self.dataset, create=True)
        started = []
        script = ("import signal, sys, time; signal.signal(signal.SIGINT, lambda *_: sys.exit(0)); "
                  "print('\\nready: run_id=x', flush=True); time.sleep(60)")

        class Start(subprocess.Popen):
            def __init__(self, command, **kw):
                super().__init__([sys.executable, '-c', script], **kw)
                started.append(self)

        def cleanup():
            for process in started:
                process.kill()
                process.wait()
        self.addCleanup(cleanup)
        condition = self.dataset['schedule'][slot - 1]['condition']
        self.mode.return_value = condition
        run_id = f'run-{slot}'
        ready = {'run_id': run_id, 'control_status': 'IDLE', 'active_path': 'A',
                 'pending_command_id': None, 'last_command_id': None}
        self.client.status.side_effect = [{'run_id': 'initial'}, *[ready] * 9]
        self.client.reset.return_value = run_id

        def inject(*_):
            with self.log.open('a') as log:
                log.write(f'during {slot}\n')
            return {'run_id': run_id}
        self.client.inject.side_effect = inject
        self.client.call.side_effect = lambda *_, **__: {'run_id': run_id, 'items': []}

        def short(*args, **kw):
            return execute(*args, **kw, sleep=self.sleep, window_ms=50)

        original = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            with patch('experiment.execute', side_effect=short), \
                    patch('experiment.subprocess.Popen', Start), \
                    patch('experiment.slot_setup', return_value=self.setup_file), \
                    patch('experiment.deployment.check_stopped', return_value=self.facts), \
                    patch('experiment.readiness_metadata', return_value=self.attestation), \
                    experiment.interrupts.installed():
                experiment.run_slot(self.args, self.client)
                experiment.interrupts.release()
        finally:
            signal.signal(signal.SIGINT, original)
            self.process = started[0] if started else None

    @staticmethod
    def sleep(seconds):
        time.sleep(min(seconds, 0.06))

    def recover_and_continue(self, *, records='during 1\n'):
        """finish once, without manual edits, then run the next slot."""
        saved = json.loads(self.args.dataset.read_text())  # never truncated
        self.assertEqual(len(saved['trials']), 1)
        time.sleep(0.06)
        with patch('experiment.SETTLE_S', 0):
            trial = finish(self.args, self.client)
        self.assertEqual(problems(trial), [])
        folder = self.home / 'live.records'
        self.assertEqual((folder / 'T01' / 'log.out').read_text(), records)
        self.run_deployment(slot=2)
        self.assertEqual((folder / 'T02' / 'log.out').read_text(), 'during 2\n')
        self.assertEqual(self.process.poll(), 0)
        self.assertEqual(len(json.loads(self.args.dataset.read_text())['trials']), 2)
        return trial

    def assert_kept(self):
        self.assertIsNone(self.process.poll(), 'the services must keep running')
        self.assertFalse(json.loads(self.args.dataset.read_text())['trials'][0].get('raw_records'))

    def test_interruption_at_each_step_is_recoverable(self):
        module = deployment
        after_window = (experiment, 'read_outcome')
        cases = {
            'end of the window': (after_window, {}),
            'after the event history': (after_window, {'when': 'after'}),
            'before the copy': ((module, 'capture'), {}),
            'during the copy': ((module, 'read_since'), {'when': 'after', 'nth': 2}),
            'before the rename': ((os, 'rename'), {}),
            'after the rename': ((os, 'rename'), {'when': 'after'}),
            'after the capture': ((module, 'capture'), {'when': 'after'}),
        }
        for name, (target, how) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                with self.interrupt(target, **how), self.assertRaises(KeyboardInterrupt):
                    self.run_deployment()
                self.assert_kept()
                trial = self.recover_and_continue()
                self.assertEqual(trial['runner_state'], 'OBSERVATION_WINDOW_ENDED')
                self.assertGreaterEqual(trial['clock_samples'][-1][0], trial['window_end_ms'])
                self.assertEqual(trial['deployment_after']['processes'], self.facts['processes'])

    def test_failed_copy_or_save_keeps_the_services(self):
        full = OSError(28, 'No space left on device')
        for name, target, nth in (('copy', (os, 'fdopen'), 1), ('directory', (deployment, 'mkdtemp'), 1)):
            with self.subTest(case=name):
                self.setUp()
                with self.interrupt(target, nth=nth, error=full), self.assertRaises(OSError):
                    self.run_deployment()
                self.assert_kept()
                self.recover_and_continue()
        with self.subTest(case='dataset'):
            self.setUp()
            original = write_json

            def failing(path, data, **kw):
                if data['trials'] and 'raw_records' in data['trials'][-1]:
                    raise full
                return original(path, data, **kw)
            with patch('experiment.write_json', failing), self.assertRaises(OSError):
                self.run_deployment()
            self.assert_kept()
            self.recover_and_continue()
            aside, = (self.home / 'live.records').glob('T01.partial-*')
            self.assertEqual((aside / 'log.out').read_text(), 'during 1\n')

    def test_folder_left_by_a_killed_runner(self):
        for content in (None, 'par'):  # C-1: an empty or incomplete T01 that the dataset does not know
            with self.subTest(content=content):
                self.setUp()
                with self.interrupt((experiment, 'collect')), self.assertRaises(KeyboardInterrupt):
                    self.run_deployment()
                folder = self.home / 'live.records' / 'T01'
                folder.mkdir()
                if content:
                    (folder / 'log.out').write_text(content)
                self.recover_and_continue()
                aside, = folder.parent.glob('T01.partial-*')
                self.assertEqual([file.read_text() for file in aside.iterdir()], [content] if content else [])

    def test_interruption_while_the_dataset_is_saved(self):
        # Saves that contain the trial: admission, injection, before the capture, records, session.
        for when in ('before', 'after'):
            for nth in (1, 2, 3, 4, 5):
                for step in ('fsync', 'replace'):
                    with self.subTest(when=when, save=nth, step=step):
                        self.setUp()
                        original, saves = write_json, 0

                        def saving(path, data, **kw):
                            nonlocal saves
                            saves += bool(data['trials'])
                            if saves != nth or pressed:
                                return original(path, data, **kw)
                            pressed.append(True)
                            with self.interrupt((os, step), when=when):
                                return original(path, data, **kw)
                        pressed = []
                        with patch('experiment.write_json', saving), self.assertRaises(KeyboardInterrupt):
                            self.run_deployment()
                        trial, = json.loads(self.args.dataset.read_text())['trials']
                        self.assertTrue(trial['clock_samples'])
                        if 'raw_records' in trial:
                            self.assertEqual(self.process.poll(), 0, 'nothing may keep running')
                            self.run_deployment(slot=2)
                        else:
                            self.assert_kept()
                            time.sleep(0.06)
                            self.recover_and_continue(records='' if nth == 1 else 'during 1\n')

    def test_mark_and_records_are_saved_together(self):
        # Ctrl+C between the two assignments used to save the new mark alone; finish then lost the records.
        class Watched(dict):
            def __setitem__(inner, key, value):
                super().__setitem__(key, value)
                if key == 'raw_log_mark':
                    self.press()
        self.dataset = Watched(self.dataset)
        write_json(self.args.dataset, self.dataset, create=True)
        with patch('experiment.load_dataset', return_value=self.dataset), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        saved = json.loads(self.args.dataset.read_text())
        self.assertEqual(saved['trials'][0]['raw_records']['logs']['cse']['bytes'], len('during 1\n'))
        self.assertEqual(saved['raw_log_mark'], mark(self.paths))

    def test_observations_are_saved_before_the_capture(self):
        # A killed runner saves nothing more, so the dataset must already hold what finish cannot recreate.
        seen = []

        def killed(*_):
            seen.append(json.loads(self.args.dataset.read_text())['trials'][0])
            raise KeyboardInterrupt
        with patch('experiment.collect', killed), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        trial, = seen
        self.assertEqual(trial['runner_state'], 'OBSERVATION_WINDOW_ENDED')
        self.assertIn('controller_events', trial)
        self.assertTrue(trial['clock_samples'])

    def test_repeated_ctrl_c(self):
        original = experiment.save_trial

        def again(*args):
            self.press()
            original(*args)
            self.press()
        with self.interrupt((experiment, 'collect')), patch('experiment.save_trial', again), \
                self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        self.assert_kept()
        self.recover_and_continue()

    def test_ctrl_c_while_the_deployment_stops(self):
        with self.interrupt((experiment, 'unrecorded')), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        self.assertEqual(self.process.poll(), 0)
        saved = json.loads(self.args.dataset.read_text())
        self.assertIn('raw_records', saved['trials'][0])
        self.assertEqual(len(saved['sessions']), 1)

    def test_ctrl_c_before_admission_stops_the_services(self):
        with self.interrupt((experiment, 'one_slot')), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        self.assertEqual(self.process.wait(5), 0)
        self.assertEqual(json.loads(self.args.dataset.read_text())['trials'], [])
        self.run_deployment()

    def test_interrupted_finish_can_be_repeated(self):
        with self.interrupt((experiment, 'collect')), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        time.sleep(0.06)
        for target, when in (((deployment, 'read_since'), 'after'), ((os, 'rename'), 'after'),
                             ((experiment, 'write_json'), 'before')):
            with self.interrupt(target, when=when, error=KeyboardInterrupt()), patch('experiment.SETTLE_S', 0), \
                    self.assertRaises(KeyboardInterrupt):
                finish(self.args, self.client)
        self.recover_and_continue()

    def test_finish_waits_for_the_last_records(self):
        with self.interrupt((experiment, 'read_outcome')), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        saved = json.loads(self.args.dataset.read_text())
        saved['trials'][0]['window_end_ms'] = experiment.now_ms() + 100
        write_json(self.args.dataset, saved)
        with self.assertRaisesRegex(APIError, 'has not ended'):
            finish(self.args, self.client)
        time.sleep(0.11)
        with patch('experiment.SETTLE_S', 0.3):
            trial = finish(self.args, self.client)
        self.assertGreaterEqual(trial['raw_records']['captured_at_ms'], trial['window_end_ms'] + 299)

    def test_finish_after_the_services_are_gone(self):
        with self.interrupt((experiment, 'read_outcome')), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        time.sleep(0.06)
        samples = json.loads(self.args.dataset.read_text())['trials'][0]['clock_samples']
        self.inspect.side_effect = DeploymentError('cse: no service listens on port 8080')
        self.client.status.side_effect = APIError('connection refused')
        self.client.call.side_effect = APIError('connection refused')
        self.paths['runs'].unlink()
        with patch('experiment.SETTLE_S', 0):
            trial = finish(self.args, self.client)
        self.assertEqual(trial['clock_samples'], samples)
        self.assertNotIn('controller_events', trial)
        self.assertRegex('; '.join(problems(trial)), 'refused.*no service listens.*raw log runs: missing')
        self.assertEqual((self.home / 'live.records' / 'T01' / 'log.out').read_text(), 'during 1\n')
        self.inspect.side_effect = lambda: (self.facts, self.home)
        self.paths['runs'].touch()
        self.run_deployment(slot=2)

    def test_finish_reads_the_running_copy_and_drops_old_errors(self):
        with self.interrupt((experiment, 'collect')), self.assertRaises(KeyboardInterrupt):
            self.run_deployment()
        saved = json.loads(self.args.dataset.read_text())
        saved['trials'][0].pop('controller_events')
        saved['trials'][0]['controller_events_error'] = 'timeout'
        write_json(self.args.dataset, saved)
        self.args.cse_home = self.home / 'another'
        time.sleep(0.06)
        with patch('experiment.SETTLE_S', 0), \
                patch('experiment.deployment.raw_paths', return_value=self.paths) as raw_paths:
            self.assertEqual(problems(finish(self.args, self.client)), [])
        raw_paths.assert_called_once_with(self.home)

    def test_slot_range(self):
        self.assertEqual(list(slot_range('3')), [3])
        self.assertEqual(list(slot_range('1-3')), [1, 2, 3])
        for value in ('0-2', '4-3', '39-41'):
            with self.assertRaises(Exception):
                slot_range(value)


if __name__ == '__main__':
    unittest.main()
