"""Offline runner tests with synthetic clocks and a loopback client smoke test."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

from acceptance import run_checks
from analysis_evidence import http_counts
from api_client import APIError, Client
from experiment import execute, plan, write_json
from mock_api import MockAPI, MockServer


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


class ClientSmoke(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
