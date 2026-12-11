"""Local transport framing and observable scenario regressions."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from acceptance import run_checks
from api_client import APIError, Client
from mock_api import Handler, MockAPI, MockServer


TOKEN = 'isolated-acceptance-fixture'


@contextmanager
def running(server):
    with server, patch.dict('os.environ', TEST_MODE='true', TEST_TOKEN=TOKEN):
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join(timeout=3)


class ResponseFramingTest(unittest.TestCase):
    def request(self, kind, *, inject=False):
        seen, release = [], Event()
        path = '/api/test/scenario' if inject else '/api/test/reset'
        reply = ({'run_id': 'old', 'scenario': 'PERSISTENT', 'applied_at': '2026-01-01T01:00:00Z'}
                 if inject else {'run_id': 'new', 'ready': True})
        payload = json.dumps(reply).encode()
        chunk = f'{len(payload):x}\r\n'.encode() + payload

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                seen.append(self.path)
                self.send_response(307 if kind == 'redirect' else 200)
                self.send_header('Content-Type', 'application/json')
                wire = payload
                if kind == 'redirect':
                    self.send_header('Location', '/other-operation')
                elif kind in ('chunked', 'missing_chunk', 'missing_trailer_end', 'bad_delimiter'):
                    self.send_header('Transfer-Encoding', 'chunked')
                    wire = chunk + {'chunked': b'\r\n0\r\nX-Test: ok\r\n\r\n', 'missing_chunk': b'\r\n',
                                    'missing_trailer_end': b'\r\n0\r\n', 'bad_delimiter': b'XX0\r\n\r\n'}[kind]
                elif kind != 'close_delimited':
                    size = len(payload) + (10 if kind == 'short_length' else 0)
                    if kind == 'oversized':
                        wire = payload + b' ' * 2_000_000
                        size = len(wire)
                    self.send_header('Content-Length', str(size))
                self.end_headers()
                if kind == 'timeout':
                    release.wait(2)
                try:
                    self.wfile.write(wire)
                except OSError:
                    pass

        with running(ThreadingHTTPServer(('127.0.0.1', 0), Receiver)) as url:
            client = Client(url, 'live', timeout=.25 if kind == 'timeout' else 2, confirm=url)
            def write():
                return client.inject('old', 'PERSISTENT') if inject else client.reset('old')

            try:
                if kind in ('complete_length', 'chunked', 'close_delimited'):
                    self.assertEqual(write(), reply if inject else 'new')
                else:
                    detail = {'redirect': 'HTTP 307', 'oversized': 'size or time limit',
                              'timeout': 'transport|deadline|incomplete',
                              'bad_delimiter': 'invalid chunk delimiter'}.get(kind, 'incomplete HTTP')
                    with self.assertRaisesRegex(APIError, detail) as error:
                        write()
                    self.assertTrue(error.exception.uncertain)
                    self.assertNotIn(TOKEN, str(error.exception))
                self.assertEqual(seen, [path])
            finally:
                release.set()

    def test_complete_framing_controls(self):
        for kind in ('complete_length', 'chunked', 'close_delimited'):
            with self.subTest(kind=kind):
                self.request(kind)

    def test_truncated_framing_is_uncertain_and_never_retried(self):
        for kind in ('short_length', 'missing_chunk', 'missing_trailer_end'):
            with self.subTest(kind=kind):
                self.request(kind)

    def test_invalid_chunk_delimiter_rejects_reset_and_injection(self):
        for inject in (False, True):
            with self.subTest(inject=inject):
                self.request('bad_delimiter', inject=inject)
                self.request('chunked', inject=inject)

    def test_existing_size_deadline_and_redirect_limits(self):
        for kind in ('oversized', 'timeout', 'redirect'):
            with self.subTest(kind=kind):
                self.request(kind)

    def test_connect_failure_is_known_pre_dispatch(self):
        url = 'http://127.0.0.1:1880'
        with patch.dict('os.environ', TEST_MODE='true', TEST_TOKEN=TOKEN), \
                patch('api_client.FramedConnection.connect', side_effect=OSError):
            with self.assertRaises(APIError) as error:
                Client(url, 'live', timeout=1, confirm=url).reset('old')
            self.assertFalse(error.exception.uncertain)


class WriteOutcomeTest(unittest.TestCase):
    def test_reset_diagnostics_and_case_report_keep_uncertainty(self):
        writes = []
        truncate = True

        class Receiver(Handler):
            def send_payload(self, status, data, content_type, **kwargs):
                if self.command == 'POST' and truncate:
                    self.send_response(status)
                    self.send_header('Content-Type', content_type)
                    self.send_header('X-Dashboard-Mock', 'true')
                    self.send_header('Content-Length', str(len(data) + 10))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    super().send_payload(status, data, content_type, **kwargs)

        class RecordingAPI(MockAPI):
            def write(self, path, body):
                writes.append(path)
                return super().write(path, body)

        api = RecordingAPI(test_mode=True, token=TOKEN)
        server = MockServer(0, api)
        server.RequestHandlerClass = Receiver
        with running(server) as url:
            args = [sys.executable, '-B', str(Path(__file__).with_name('acceptance.py')),
                    '--url', url, '--kind', 'mock', '--confirm-target', url, '--reset']
            before = api.timeline.run_id
            result = subprocess.run(args, timeout=5, capture_output=True, text=True)
            self.assertNotEqual(api.timeline.run_id, before)
            self.assertEqual(writes, ['/api/test/reset'])
            self.assertEqual(result.returncode, 1)
            self.assertIn('execution uncertain', result.stderr)
            self.assertIn('may already have executed', result.stderr)
            self.assertIn('incomplete HTTP response body', result.stderr)
            self.assertNotIn(TOKEN, result.stderr)

            client = Client(url, 'mock', confirm=url)
            row, = run_checks(client, ['F14'], 5)['checks']
            self.assertEqual(row['result'], 'FAIL')
            self.assertIs(row['uncertain'], True)
            self.assertIn('incomplete HTTP response body', row['reason'])
            self.assertEqual(writes, ['/api/test/reset'] * 2)

            with patch.dict('os.environ', TEST_MODE='false'):
                result = subprocess.run(args, timeout=5, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn('explicit TEST_MODE', result.stderr)
                self.assertNotIn('execution uncertain', result.stderr)
                row, = run_checks(client, ['F14'], 5)['checks']
                self.assertIs(row['uncertain'], False)
                self.assertEqual(writes, ['/api/test/reset'] * 2)

            truncate = False
            result = subprocess.run(args, timeout=5, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'run_id': api.timeline.run_id})
            self.assertEqual(writes, ['/api/test/reset'] * 3)


class ScenarioOracleTest(unittest.TestCase):
    def exercise(self, case, substitute=None):
        class ScenarioAPI(MockAPI):
            def write(self, route, body):
                if substitute and 'scenario' in body:
                    result = super().write(route, {**body, 'scenario': substitute})
                    return {**result, 'scenario': body['scenario']}
                return super().write(route, body)

        with running(MockServer(0, ScenarioAPI(test_mode=True, token=TOKEN))) as url:
            row, = run_checks(Client(url, 'mock', timeout=1, confirm=url), [case], 15)['checks']
        return row

    def test_f02_requires_abnormal_then_recovery(self):
        wrong = self.exercise('F02', 'NORMAL')
        self.assertEqual(wrong['result'], 'FAIL')
        self.assertIn('valid abnormal A sample', wrong['reason'])
        valid = self.exercise('F02')
        self.assertEqual(valid['result'], 'MOCK_PASS', valid)
        self.assertGreater(valid['observation']['abnormal_sequence'], 0)

    def test_f14_requires_unknown_then_matching_success(self):
        wrong = self.exercise('F14', 'PERSISTENT')
        self.assertEqual(wrong['result'], 'FAIL')
        self.assertIn('without an observed UNKNOWN', wrong['reason'])
        valid = self.exercise('F14')
        self.assertEqual(valid['result'], 'MOCK_PASS', valid)
        self.assertEqual(valid['observation']['unknown_command_id'], valid['observation']['command_id'])
        self.assertIn('Monotonic', valid['remaining_evidence'])

    def test_f14_requires_scenario_specific_command_history(self):
        for mode, expected, reason in (
            ('earlier', 'FAIL', 'issued before scenario application'),
            ('missing', 'PARTIAL', 'No projected COMMAND'),
            ('tied', 'PARTIAL', 'same timestamp'),
            ('wrong-run', 'FAIL', 'Wrong run'),
            ('wrong-command', 'FAIL', 'different commands'),
        ):
            with self.subTest(mode=mode):
                # Advance the same mock Timeline as the retained probe, without wall-clock sleeps.
                now, wall = 0.0, time.time()

                def sleep(seconds):
                    nonlocal now
                    now += seconds

                class ScenarioAPI(MockAPI):
                    def write(self, path, body):
                        if mode == 'earlier' and body.get('scenario') == 'ACK_NOTIFY_DROP':
                            super().write(path, body)
                            sleep(3.3)
                        result = super().write(path, body)
                        if 'applied_at' in result:
                            self.applied_at = result['applied_at']
                        return result

                    def read(self, path, limit):
                        row = super().read(path, limit)
                        if path == '/api/status' and mode == 'wrong-command' and row['control_status'] == 'UNKNOWN':
                            row['pending_command_id'] = 'previous-command'
                        if path == '/api/events':
                            row['items'] = [dict(item) for item in row['items']]
                            if mode == 'wrong-run':
                                row['run_id'] = 'previous-run'
                            for item in row['items']:
                                if item['type'] == 'COMMAND' and mode == 'tied':
                                    item['timestamp'] = self.applied_at
                                if mode == 'wrong-run':
                                    item['run_id'] = 'previous-run'
                            if mode == 'missing':
                                row['items'] = [item for item in row['items'] if item['type'] != 'COMMAND']
                        return row

                clock = SimpleNamespace(monotonic=lambda: now, time=lambda: wall + now, sleep=sleep)
                api = ScenarioAPI(test_mode=True, token=TOKEN, clock=lambda: round(now * 1000))
                with running(MockServer(0, api)) as url, patch('api_client.time', clock), patch('acceptance.time', clock):
                    row, = run_checks(Client(url, 'mock', timeout=5, confirm=url), ['F14'], 15)['checks']
                self.assertEqual(row['result'], expected, row)
                self.assertIn(reason, row['reason'])
