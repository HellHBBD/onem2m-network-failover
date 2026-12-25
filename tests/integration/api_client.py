"""Controlled, same-host client for the public Dashboard and test API."""
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPConnection, HTTPException, HTTPResponse, IncompleteRead
from ipaddress import ip_address
import json
import math
import os
import socket
from threading import Timer
import time
from urllib.parse import urlsplit

from jsonschema import ValidationError

from mock_api import contract


class APIError(RuntimeError):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


def api_diagnostic(error):
    if error.uncertain:
        return f'{error}; execution uncertain: the write may already have executed. Verify the target before retrying.'
    return str(error)


class InvalidChunkDelimiter(HTTPException):
    pass


class FramedResponse(HTTPResponse):
    def _get_chunk_left(self):
        # HTTPResponse normally discards these two bytes without checking them.
        if self.chunk_left == 0:
            if self._safe_read(2) != b'\r\n':
                raise InvalidChunkDelimiter
            self.chunk_left = None  # Delimiter consumed; let the stdlib read the next chunk.
        return super()._get_chunk_left()

    def _read_and_discard_trailer(self):
        # The stdlib tolerates EOF before the final chunk trailer terminator.
        # A state-changing acknowledgement must not accept that shortcut.
        for _ in range(101):
            line = self.fp.readline(65537)
            if line == b'\r\n':
                return
            if len(line) > 65536 or not line.endswith(b'\r\n'):
                raise IncompleteRead(b'')
        raise HTTPException('Too many trailer lines')


class FramedConnection(HTTPConnection):
    response_class = FramedResponse


class Client:
    def __init__(self, origin, kind, timeout=5, confirm=None, on_send=None):
        u = urlsplit(origin)
        try:
            local = ip_address(u.hostname or '').is_loopback
        except ValueError:
            local = False
        if (u.scheme != 'http' or not local or u.username is not None or u.password is not None
                or u.path or u.query or u.fragment or u.port is None or origin != f'http://{u.netloc}'):
            raise ValueError('Use an explicit numeric loopback HTTP origin with a port and no path')
        if kind not in ('mock', 'live') or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('Invalid target kind or timeout')
        self.host, self.port, self.kind, self.timeout = u.hostname, u.port, kind, timeout
        self.authorized = confirm == origin
        self.on_send = on_send
        self.on_sent = None

    def call(self, path, *, query='', body=None, expected=200, unauthenticated=False,
             invalid_token=False, disabled=False):
        method = 'get' if body is None else 'post'
        if path not in contract().api['paths'] or method not in contract().api['paths'][path]:
            raise APIError('Undocumented API operation')
        headers = {'Accept': 'application/json'}
        payload = None
        if method == 'post':
            if not self.authorized or os.getenv('TEST_MODE') != ('false' if disabled else 'true'):
                raise APIError('Test write requires matching --confirm-target and explicit TEST_MODE')
            if (disabled or invalid_token) and not (unauthenticated and expected in (401, 403)):
                raise APIError('Disabled mode permits only the unauthenticated 403 probe')
            token = os.getenv('TEST_TOKEN')
            if not unauthenticated:
                if not token or not token.isascii() or not all(33 <= ord(c) <= 126 for c in token):
                    raise APIError('Set a valid TEST_TOKEN in the environment')
                headers['X-Test-Token'] = token
            elif invalid_token:
                from uuid import uuid4
                headers['X-Test-Token'] = 'invalid-' + uuid4().hex
            headers['Content-Type'] = 'application/json'
            payload = json.dumps(body).encode()
        connection = FramedConnection(self.host, self.port, timeout=self.timeout)
        timer = None
        response = None
        dispatched = False
        deadline = time.monotonic() + self.timeout
        try:
            connection.connect()
            sock = connection.sock

            def expire():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = Timer(max(0, deadline - time.monotonic()), expire)
            timer.start()
            if self.on_send:
                self.on_send(path, method)
            dispatched = method == 'post'
            connection.request(method.upper(), path + query, payload, headers)
            if self.on_sent:
                self.on_sent(path, method)
            response = connection.getresponse()
            mock = response.getheader('X-Dashboard-Mock') == 'true'
            if mock != (self.kind == 'mock'):
                raise APIError('Target kind does not match the response marker')
            if response.status != expected:
                raise APIError(f'{method.upper()} {path}: HTTP {response.status}, expected {expected}')
            if response.headers.get_content_type() != 'application/json':
                raise APIError(f'{path}: expected JSON response')
            chunks, size = [], 0
            while chunk := response.read(65536):
                size += len(chunk)
                if size > 2_000_000 or time.monotonic() > deadline:
                    raise APIError(f'{path}: response exceeded size or time limit')
                chunks.append(chunk)
            if response.length not in (None, 0):
                raise APIError(f'{path}: incomplete HTTP response body')
            if time.monotonic() > deadline:
                raise APIError(f'{path}: request deadline reached')
            value = json.loads(b''.join(chunks))
            contract().validate_response(path, method, expected, value)
            return value
        except APIError as exc:
            exc.uncertain = dispatched
            raise
        except InvalidChunkDelimiter:
            raise APIError(f'{path}: invalid chunk delimiter', uncertain=dispatched) from None
        except IncompleteRead:
            raise APIError(f'{path}: incomplete HTTP response body', uncertain=dispatched) from None
        except (OSError, HTTPException, ValueError, ValidationError, KeyError):
            raise APIError(f'{method.upper()} {path}: transport or invalid contract response',
                           uncertain=dispatched) from None
        finally:
            if timer is not None:
                timer.cancel()
            if response is not None:
                response.close()
            connection.close()

    def status(self):
        return self.call('/api/status')

    def reset(self, previous):
        result = self.call('/api/test/reset', body={})
        if result['run_id'] == previous:
            raise APIError('Reset reused the previous Run ID', uncertain=True)
        return result['run_id']

    def inject(self, run_id, scenario):
        body = {'run_id': run_id, 'scenario': scenario}
        contract().validate('scenario-request', body)
        result = self.call('/api/test/scenario', body=body)
        if any(result[k] != v for k, v in body.items()):
            raise APIError('Scenario acknowledgement does not match the request', uncertain=True)
        return result


def age_ms(stamp):
    return time.time() * 1000 - datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() * 1000


def healthy(path):
    return (0 <= age_ms(path['measured_at']) <= 3000 and path['status'] == 'UP'
            and path['latency_ms'] < 100 and path['packet_loss_pct'] < 10)


def normal(status):
    return (status['active_path'] == 'A' and status['control_status'] == 'IDLE'
            and status['latest_telemetry'] is not None
            and 0 <= age_ms(status['latest_telemetry']['timestamp']) <= 3000
            and all(map(healthy, status['latest_telemetry']['paths'].values())))


def wait_status(client, run_id, predicate, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        status = client.status()
        if status['run_id'] != run_id:
            raise APIError('Run changed during observation')
        if predicate(status):
            return status
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    raise APIError('Observation deadline reached')


@contextmanager
def target_lock(client):
    # Linux abstract socket: the lock vanishes even if the process is killed.
    with socket.socket(socket.AF_UNIX) as lock:
        try:
            lock.bind(f'\0onem2m-contributor-c-{client.port}')
        except OSError:
            raise APIError('Another Contributor C operation holds the target lock') from None
        yield


def add_target(parser):
    parser.add_argument('--url', required=True)
    parser.add_argument('--kind', choices=('mock', 'live'), required=True)
    parser.add_argument('--confirm-target', help='Repeat the approved origin exactly to allow writes')
    parser.add_argument('--timeout', type=float, default=5)


def client_from(args, **kw):
    return Client(args.url, args.kind, args.timeout, confirm=args.confirm_target, **kw)
