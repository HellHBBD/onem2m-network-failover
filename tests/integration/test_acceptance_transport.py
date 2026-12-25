"""Local transport framing and observable scenario regressions."""

from contextlib import contextmanager
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from acceptance import history, instant, run_checks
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
    def controlled_case(self, case, mode, kind='mock', controller_log=None):
        """Run one case against the mock; controller_log(events) yields synthetic measurement rows."""
        now, wall = 0.0, time.time()

        def sleep(seconds):
            nonlocal now
            now += seconds

        class ScenarioAPI(MockAPI):
            hide_telemetry = False
            first_unknown = None

            def write(self, path, body):
                scenario = body.get('scenario')
                if mode == 'missing' and scenario == {'F01': 'NORMAL', 'F10': 'RECOVERY'}[case]:
                    self.hide_telemetry = True
                replacement = {'ignored': ('RECOVERY', 'PERSISTENT'), 'transient': ('NORMAL', 'TRANSIENT')}.get(mode)
                if replacement and scenario == replacement[0]:
                    result = super().write(path, {**body, 'scenario': replacement[1]})
                    return {**result, 'scenario': scenario}
                return super().write(path, body)

            def read(self, path, limit):
                result = super().read(path, limit)
                if path == '/api/status' and mode.startswith('rapid'):
                    # Replace the pending reconciliation time before the timeout fires.
                    actions = self.timeline.actions
                    if len(actions) == 2 and actions[0][2] == 'UNKNOWN':
                        actions[1] = (actions[0][0] + 9, 'ack', 'SUCCESS')
                if path == '/api/status' and mode == 'sampled-stale' and result['control_status'] == 'UNKNOWN':
                    if self.first_unknown is None:
                        self.first_unknown = dict(result)
                    return dict(self.first_unknown)
                if path == '/api/status' and mode == 'failback' and self.timeline.scenario == 'RECOVERY':
                    result.update(active_path='A', control_status='IDLE', last_command_id=None)
                if path == '/api/status' and self.hide_telemetry:
                    result['latest_telemetry'] = None
                if path == '/api/telemetry' and self.hide_telemetry:
                    result['items'] = []
                if path == '/api/events' and mode == 'extra-command':
                    row = next(item for item in result['items'] if item['type'] == 'COMMAND')
                    result['items'].insert(1, {**row, 'event_id': row['event_id'] + '-extra', 'command_id': 'extra'})
                if path == '/api/events' and mode in ('no-timeout', 'rapid-no-timeout', 'reversed'):
                    result['items'] = [dict(item) for item in result['items']]
                    timeout = next(item for item in result['items'] if 'CONTROL_TIMEOUT' in item['message'])
                    if mode.endswith('no-timeout'):
                        result['items'].remove(timeout)
                    else:
                        result['items'][-1]['timestamp'], timeout['timestamp'] = timeout['timestamp'], result['items'][-1]['timestamp']
                        result['items'].sort(key=lambda item: (item['timestamp'], item['event_id']))
                if path == '/api/events' and mode in ('sampled-contradiction', 'sampled-stale', 'sampled-tie'):
                    # Keep the ordinary status timeline, but project an earlier retained SUCCESS.
                    items = result['items'] = [dict(item) for item in result['items']]
                    command = next(item for item in items if item['type'] == 'COMMAND')
                    success = next(item for item in items if item['message'].startswith('SUCCESS:'))
                    offset = 6000 if mode == 'sampled-tie' else 5010
                    at = instant(command['timestamp']) + timedelta(milliseconds=offset)
                    success['timestamp'] = at.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
                    items.sort(key=lambda item: (item['timestamp'], item['event_id']))
                if path == '/api/events' and mode in ('rapid-failed', 'rapid-renewed-timeout', 'rapid-tied',
                                                       'rapid-repeated', 'rapid-unrelated', 'rapid-ordinary-success'):
                    items = result['items'] = [dict(item) for item in result['items']]
                    timeout = next(item for item in items if item['message'].startswith('CONTROL_TIMEOUT:'))
                    success = next(item for item in items if item['message'].startswith('SUCCESS:'))
                    if mode == 'rapid-tied':
                        success['timestamp'] = timeout['timestamp']
                    elif mode == 'rapid-ordinary-success':
                        success['message'] = 'SUCCESS: ACK and state confirmed'
                    else:
                        extra = dict(timeout, event_id=timeout['event_id'] + '-extra')
                        if mode == 'rapid-renewed-timeout':
                            # The poll sees both reconciliation and this later retained observation.
                            extra['timestamp'] = self.timeline.stamp(self.clock())
                        elif mode in ('rapid-failed', 'rapid-unrelated'):
                            extra['message'] = 'FAILED: ACK and A state confirmed'
                            at = instant(timeout['timestamp']) + timedelta(milliseconds=4)
                            extra['timestamp'] = at.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
                            if mode == 'rapid-unrelated':
                                extra['command_id'] = 'unrelated-command'
                        items.append(extra)
                    items.sort(key=lambda item: (item['timestamp'], item['event_id']))
                return result

        clock = SimpleNamespace(monotonic=lambda: now, time=lambda: wall + now, sleep=sleep)
        api = ScenarioAPI(test_mode=True, token=TOKEN, clock=lambda: round(now * 1000))
        server = MockServer(0, api)
        if kind == 'live':
            class UnmarkedReceiver(Handler):
                def send_header(self, keyword, value):
                    if keyword != 'X-Dashboard-Mock':
                        super().send_header(keyword, value)

            server.RequestHandlerClass = UnmarkedReceiver
        with TemporaryDirectory() as directory, running(server) as url, \
                patch('api_client.time', clock), patch('acceptance.time', clock):
            log = None
            if controller_log:
                log = Path(directory) / 'controller.jsonl'

                def written(client, run_id, resource, cap):
                    # Stand in for the Controller's append-only log once the scenario has resolved.
                    items = history(client, run_id, resource, cap)
                    if resource == 'events':
                        log.write_text(''.join(f'{line}\n' for line in controller_log(items)), encoding='utf-8')
                    return items

                with patch('acceptance.history', written):
                    row, = run_checks(Client(url, kind, timeout=5, confirm=url), [case], 15, log)['checks']
            else:
                row, = run_checks(Client(url, kind, timeout=5, confirm=url), [case], 15)['checks']
        return row

    def test_live_f14_uses_controller_timeout_then_confirmation(self):
        def log(*stages, **changes):
            def rows(events):
                command = next(item for item in events if item['type'] == 'COMMAND')
                sent = round(instant(command['timestamp']).timestamp() * 1000)
                for stage, offset in stages:
                    yield json.dumps({
                        'run_id': command['run_id'], 'event_id': 'synthetic-trigger',
                        'command_id': command['command_id'], 'source': 'controller', 'stage': stage,
                        'timestamp_ms': sent + offset, 'outcome':
                        {'CONTROL_TIMEOUT': 'TIMEOUT', 'CONTROL_FAILED': 'FAILED'}.get(stage, 'OK'), **changes})
            return rows

        timeout, confirmed = ('CONTROL_TIMEOUT', 5001), ('CONTROL_CONFIRMED', 5010)
        for name, records, expected, reason in (
            ('ordered', log(timeout, confirmed), 'PASS', None),
            ('same-millisecond', log(timeout, ('CONTROL_CONFIRMED', 5001)), 'PASS', None),
            ('no-timeout', log(confirmed), 'FAIL', 'no CONTROL_TIMEOUT before'),
            ('reversed', log(confirmed, timeout), 'FAIL', 'no CONTROL_TIMEOUT before'),
            ('renewed-timeout', log(timeout, confirmed, timeout), 'FAIL', 'timeout follows confirmation'),
            ('failed', log(timeout, ('CONTROL_FAILED', 5010)), 'FAIL', 'failed decision'),
            ('clock-step', log(timeout, ('CONTROL_CONFIRMED', 4000)), 'PARTIAL', 'contradict its record order'),
            ('unconfirmed', log(timeout), 'PARTIAL', 'no CONTROL_CONFIRMED'),
            ('other-run', log(timeout, confirmed, run_id='other-run'), 'PARTIAL', 'no CONTROL_CONFIRMED'),
            ('other-command', log(timeout, confirmed, command_id='other'), 'PARTIAL', 'no CONTROL_CONFIRMED'),
            ('unreadable', lambda events: ['{', *log(confirmed)(events)], 'PARTIAL', 'invalid records'),
        ):
            with self.subTest(case=name):
                row = self.controlled_case('F14', 'rapid', kind='live', controller_log=records)
                self.assertEqual(row['result'], expected, row)
                self.assertNotIn('unknown_command_id', row.get('observation', {}))  # UNKNOWN fell between polls.
                if reason:
                    self.assertIn(reason, row['reason'])
                else:
                    self.assertEqual(row['observation']['timeout_evidence'], 'controller_measurements')
                    self.assertIsNone(row['remaining_evidence'])
        sampled = self.controlled_case('F14', 'valid', kind='live')
        self.assertEqual((sampled['result'], sampled['observation']['timeout_evidence']), ('PARTIAL', 'sampled_status'))

    def test_f10_requires_observed_recovery_without_additional_switch(self):
        for mode, expected in (('valid', 'MOCK_PASS'), ('ignored', 'FAIL'), ('missing', 'PARTIAL'),
                               ('failback', 'FAIL'), ('extra-command', 'FAIL')):
            with self.subTest(mode=mode):
                row = self.controlled_case('F10', mode)
                self.assertEqual(row['result'], expected, row)
                if mode == 'failback':
                    self.assertIn('Unexpected control or path transition', row['reason'])
        row = self.controlled_case('F10', 'valid', kind='live')
        self.assertEqual(row['result'], 'PASS', row)

    def test_f01_checks_intermediate_telemetry(self):
        for mode, expected in (('valid', 'MOCK_PASS'), ('transient', 'FAIL'), ('missing', 'PARTIAL')):
            with self.subTest(mode=mode):
                row = self.controlled_case('F01', mode)
                self.assertEqual(row['result'], expected, row)

    def test_f14_rapid_reconciliation_and_retained_timeout(self):
        for mode, expected in (('rapid', 'MOCK_PASS'), ('no-timeout', 'MOCK_PASS'), ('reversed', 'FAIL')):
            with self.subTest(mode=mode):
                row = self.controlled_case('F14', mode)
                self.assertEqual(row['result'], expected, row)
        row = self.controlled_case('F14', 'rapid-no-timeout')
        self.assertEqual(row['result'], 'PARTIAL', row)
        row = self.controlled_case('F14', 'rapid', kind='live')
        self.assertEqual(row['result'], 'PARTIAL', row)
        self.assertIn('authoritative Controller evidence', row['reason'])

    def test_f14_checks_complete_mock_decision_history(self):
        for mode, expected, reason in (
            ('rapid-failed', 'FAIL', 'failed decision'),
            ('rapid-renewed-timeout', 'FAIL', 'timeout follows confirmation'),
            ('rapid-ordinary-success', 'FAIL', 'ordinary SUCCESS'),
            ('rapid-tied', 'PARTIAL', 'order is unknown'),
            ('rapid-repeated', 'MOCK_PASS', None),
            ('rapid-unrelated', 'MOCK_PASS', None),
        ):
            with self.subTest(mode=mode):
                row = self.controlled_case('F14', mode)
                self.assertEqual(row['result'], expected, row)
                if reason:
                    self.assertIn(reason, row['reason'])

    def test_f14_reconciles_sampled_unknown_with_retained_success(self):
        for mode, expected, reason in (
            ('valid', 'MOCK_PASS', None),
            ('rapid', 'MOCK_PASS', None),
            ('sampled-stale', 'MOCK_PASS', None),
            ('sampled-contradiction', 'FAIL', 'UNKNOWN snapshot was updated after retained late SUCCESS'),
            ('sampled-tie', 'PARTIAL', 'UNKNOWN snapshot and retained late SUCCESS share a timestamp'),
        ):
            with self.subTest(mode=mode):
                row = self.controlled_case('F14', mode)
                self.assertEqual(row['result'], expected, row)
                if reason:
                    self.assertIn(reason, row['reason'])
                else:
                    self.assertEqual(row['observation']['timeout_evidence'], 'mock_event_history')
                    self.assertEqual('unknown_command_id' in row['observation'], mode != 'rapid')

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
        self.assertIn('premature SUCCESS', wrong['reason'])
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
