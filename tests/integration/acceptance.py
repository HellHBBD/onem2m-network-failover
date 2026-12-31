"""Execute public-API acceptance checks and report remaining evidence gaps."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from jsonschema import ValidationError

from api_client import APIError, add_target, api_diagnostic, client_from, normal, target_lock, wait_status
from mock_api import contract


SCENARIOS = {
    'F01': ('NORMAL', 'IDLE', 'A'), 'F02': ('TRANSIENT', 'IDLE', 'A'),
    'F03': ('PERSISTENT', 'SUCCESS', 'B'), 'F04': ('BOTH_BAD', 'BLOCKED', 'A'),
    'F05': ('STALE_BACKUP', 'BLOCKED', 'A'), 'F08': ('ACK_DROP', 'UNKNOWN', None),
    'F09': ('EXECUTION_FAIL', 'FAILED', 'A'), 'F10': ('RECOVERY', 'SUCCESS', 'B'),
    'F11': ('LINK_DOWN', 'SUCCESS', 'B'), 'F14': ('ACK_NOTIFY_DROP', 'SUCCESS', 'B'),
}
GAPS = {
    'F02': 'Controller consecutive-sample/admission trace',
    'F03': 'Authoritative matching ACK/State and exactly-one Device execution evidence',
    'F04': 'B-only recovery replay and interruption of the A streak',
    'F05': 'Controller evidence of B age at the eligibility check',
    'F06': 'Controlled duplicate, gap and out-of-order telemetry replay',
    'F07': 'Duplicate command replay and original ACK evidence',
    'F08': 'Monotonic timeout and retained-history reconciliation evidence',
    'F09': 'Matching FAILED ACK and new A/null State evidence',
    'F11': 'Controller evidence of three consecutive DOWN observations',
    'F12': 'A/B-coordinated isolated dependency outage',
    'F13': 'In-flight old-run and lifecycle response-loss hooks',
    'F14': 'Monotonic timeout followed by authoritative ACK/State recovery evidence',
    'F15': 'Contradictory authoritative ACK/State replay',
    'F16': 'Run once in each deployment mode to cover both branches',
    'F17': 'Boundary/clock/sequence-controlled replay',
    'F18': 'Controlled monotonic clock and CREATE/ACK crossing replay',
    'F19': 'A/B-coordinated cold/start/peer restart verification',
    'F20': 'Post-switch fault of the active path (FAULT_B); not automated by this CLI, see docs/development/demo-v3.md',
    'F21': 'Controlled stale, empty, 503 and timestamp-tie evidence on live deployment',
    'F22': 'B adapter replay at matched evaluation times, plus A retained-history evidence',
}


def require(value, message):
    if not value:
        raise APIError(message)


class EvidenceGap(RuntimeError):
    """The observed behavior lacks the evidence needed to pass the case."""


def history(client, run_id, resource, cap):
    data = client.call('/api/' + resource, query=f'?limit={cap}')
    require(data['run_id'] == run_id and len(data['items']) <= cap, 'Wrong run or history limit exceeded')
    return data['items']


def instant(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def abnormal(path):
    return path['status'] == 'DOWN' or path['latency_ms'] >= 100 or path['packet_loss_pct'] >= 10


def check_path_quality(samples, run_id, active, applied, end, scenario):
    covered = {}
    for sample in samples:
        taken = instant(sample['timestamp']).timestamp()
        # A sample at the same timestamp might have been recorded before the write took effect.
        if not applied < taken <= end:
            continue
        require(sample['run_id'] == run_id and sample['active_path'] == active,
                f'Unexpected telemetry Run or active path during {scenario}')
        usable = set()
        for name, path in sample['paths'].items():
            measured = instant(path['measured_at']).timestamp()
            if applied < measured <= taken and taken - measured <= 3:
                require(not abnormal(path), f'Path {name} was abnormal after {scenario} application')
                usable.add(name)
        if usable == {'A', 'B'}:
            covered[sample['sequence']] = taken
    sequences = sorted(covered)
    if (len(sequences) < 2 or covered[sequences[0]] - applied > 3 or end - covered[sequences[-1]] > 3
            or any(b != a + 1 or covered[b] - covered[a] > 3 for a, b in zip(sequences, sequences[1:]))):
        raise EvidenceGap(f'Insufficient fresh post-application A/B telemetry during {scenario}')
    return len(covered)


def check_transient(telemetry, applied_at):
    valid = []
    for sample in telemetry:
        taken = instant(sample['timestamp'])
        if taken < instant(applied_at):
            continue
        require(sample['active_path'] == 'A', 'Transient scenario switched observed telemetry to B')
        path = sample['paths']['A']
        age = (taken - instant(path['measured_at'])).total_seconds()
        if 0 <= age <= 3 and instant(path['measured_at']) >= instant(applied_at):
            valid.append((sample['sequence'], abnormal(path)))
    require(len(valid) >= 2 and valid[0][1] and not any(bad for _, bad in valid[1:])
            and valid[1][0] == valid[0][0] + 1,
            'TRANSIENT requires one valid abnormal A sample followed by recovery on the next sample')
    return valid[0][0]


def check_controller_timeout(path, run_id, command_id):
    """Require CONTROL_TIMEOUT, then CONTROL_CONFIRMED, in the Controller's append-only log (CONTRACT §7)."""
    decisions, unreadable = [], 0
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            try:
                row = json.loads(line)
                contract().validate('measurement', row)
            except (ValueError, ValidationError):
                unreadable += 1  # Not evidence for any command, but it may hide one.
                continue
            if (row['run_id'], row['command_id']) == (run_id, command_id) and row['stage'].startswith('CONTROL_'):
                decisions.append(row)
    stages = [row['stage'] for row in decisions]
    require('CONTROL_FAILED' not in stages, 'F14 Controller log records a failed decision')
    if 'CONTROL_CONFIRMED' not in stages:
        raise EvidenceGap('Controller log has no CONTROL_CONFIRMED for this Run and command')
    confirmed = stages.index('CONTROL_CONFIRMED')
    if unreadable and 'CONTROL_TIMEOUT' not in stages:
        raise EvidenceGap('Controller log has invalid records and no CONTROL_TIMEOUT for this command')
    require('CONTROL_TIMEOUT' in stages[:confirmed], 'F14 Controller log has no CONTROL_TIMEOUT before CONTROL_CONFIRMED')
    require('CONTROL_TIMEOUT' not in stages[confirmed:], 'F14 timeout follows confirmation in the Controller log')
    if decisions[confirmed - 1]['timestamp_ms'] > decisions[confirmed]['timestamp_ms']:
        raise EvidenceGap('Controller log timestamps contradict its record order')


def check_late_reconciliation(kind, events, issued, command_id, unknown_id, unknown_updated_at, success_seen_at,
                              run_id=None, controller_log=None):
    # The success read is an upper bound, not a substitute for the Controller's monotonic decision.
    require(success_seen_at - issued.timestamp() > 5, 'F14 observed premature SUCCESS before timeout')
    if unknown_id is not None:
        require(unknown_id == command_id, 'UNKNOWN and subsequent SUCCESS refer to different commands')
    if kind == 'mock':
        # These messages are defined by our mock Timeline. Production ACK projections do not
        # guarantee these labels or encode authoritative reconciliation in free-form text.
        ack = [r for r in events if r['type'] == 'ACK' and r['command_id'] == command_id]
        timeout = [instant(r['timestamp']) for r in ack if r['message'] == 'CONTROL_TIMEOUT: confirmation evidence missing']
        late = [instant(r['timestamp']) for r in ack
                if r['message'] == 'SUCCESS: late confirmation via retained ACK and state']
        ordinary = [instant(r['timestamp']) for r in ack if r['message'] == 'SUCCESS: ACK and state confirmed']
        require(not any(r['message'] == 'FAILED: ACK and A state confirmed' for r in ack),
                'F14 retained a conflicting failed decision')
        require(not any((t - issued).total_seconds() <= 5 for t in timeout + late + ordinary),
                 'F14 observed premature timeout or SUCCESS')
        require(not ordinary or not (late or timeout or unknown_id is not None),
                'F14 retained ordinary SUCCESS instead of late reconciliation')
        if timeout and late:
            # All timeout observations must precede the first late decision.
            # Repeated observations within either phase do not imply a transition.
            require(max(timeout) <= min(late), 'F14 timeout follows confirmation')
        if late and unknown_updated_at is not None:
            # updated_at dates the snapshot, not its retrieval or the transition into UNKNOWN.
            first_success = min(late)
            require(unknown_updated_at <= first_success, 'F14 UNKNOWN snapshot was updated after retained late SUCCESS')
            if unknown_updated_at == first_success:
                raise EvidenceGap('F14 UNKNOWN snapshot and retained late SUCCESS share a timestamp; order is unknown')
        if timeout and late:
            if max(timeout) == min(late):
                raise EvidenceGap('F14 timeout and late SUCCESS share a timestamp; order is unknown')
            return 'mock_event_history'
    if controller_log is not None:
        check_controller_timeout(controller_log, run_id, command_id)
        return 'controller_measurements'
    if unknown_id is not None:
        return 'sampled_status'
    raise EvidenceGap('Timeout before SUCCESS was not established; authoritative Controller evidence is needed')


def scenario_check(client, case, seconds, controller_log=None):
    start = client.status()
    run_id = client.reset(start['run_id'])
    wait_status(client, run_id, normal, seconds)
    scenario, state, active = SCENARIOS[case]
    if case == 'F10':
        client.inject(run_id, 'PERSISTENT')
        previous = wait_status(client, run_id, lambda s: s['control_status'] == 'SUCCESS', seconds)
    else:
        previous = None
    injection = client.inject(run_id, scenario)
    observed = {}
    sampled = []
    if case in ('F01', 'F02', 'F10'):
        # Observe beyond three telemetry periods; final IDLE alone misses brief false alarms.
        deadline = time.monotonic() + min(seconds, 5)
        while time.monotonic() < deadline:
            status = client.status()
            require(status['run_id'] == run_id and status['control_status'] == state
                    and status['active_path'] == active, 'Unexpected control or path transition')
            if status['latest_telemetry'] is not None:
                sampled.append(status['latest_telemetry'])
            time.sleep(0.25)
        quality_end = time.time()
    if case == 'F14':
        unknown_updated_at = None

        def resolved(status):
            nonlocal unknown_updated_at
            require(status['control_status'] != 'FAILED', 'F14 command failed instead of reconciling')
            if status['control_status'] == 'UNKNOWN':
                pending = status['pending_command_id']
                require(observed.setdefault('unknown_command_id', pending) == pending,
                        'Different commands observed in UNKNOWN')
                if client.kind == 'mock':
                    updated_at = instant(status['updated_at'])
                    unknown_updated_at = max(unknown_updated_at or updated_at, updated_at)
            return status['control_status'] == 'SUCCESS'

        status = wait_status(client, run_id, resolved, seconds)
        success_seen_at = time.time()
    else:
        status = wait_status(client, run_id, lambda s: s['control_status'] == state, seconds)
    require(active is None or status['active_path'] == active, 'Unexpected observed path')
    events = history(client, run_id, 'events', 200)
    telemetry = history(client, run_id, 'telemetry', 60)
    commands = [row for row in events if row['type'] == 'COMMAND']
    if case in ('F01', 'F02', 'F04', 'F05'):
        require(not commands, 'Unexpected command')
        if case == 'F02':
            observed['abnormal_sequence'] = check_transient(telemetry, injection['applied_at'])
    else:
        if case == 'F14' and not commands:
            raise EvidenceGap('No projected COMMAND establishes attribution to the tested scenario')
        require(len(commands) == 1 and commands[0]['command_id'], 'Expected exactly one projected command')
        command_id = commands[0]['command_id']
        if not any(r['type'] == 'ACK' and r['command_id'] == command_id for r in events):
            if case == 'F14':
                raise EvidenceGap('No correlated control transition in event history')
            raise APIError('No correlated control transition in event history')
        if state == 'SUCCESS':
            require(status['last_command_id'] == command_id, 'Applied command does not match')
        if state == 'UNKNOWN':
            require(status['pending_command_id'] == command_id, 'Unknown command does not match')
        if case == 'F14':
            # Contract §7 uses comparable same-host UTC clocks for Device and Controller timestamps.
            issued, applied = instant(commands[0]['timestamp']), instant(injection['applied_at'])
            require(issued >= applied, 'F14 command was issued before scenario application')
            if issued == applied:
                raise EvidenceGap('F14 command and scenario application have the same timestamp; order is unknown')
            observed['timeout_evidence'] = check_late_reconciliation(
                client.kind, events, issued, command_id, observed.get('unknown_command_id'),
                unknown_updated_at, success_seen_at, run_id, controller_log)
    if case in ('F04', 'F05'):
        require(any(r['type'] == 'ALARM' for r in events), 'No blocked alarm')
    if case == 'F01':
        require(not any(r['type'] == 'ALARM' for r in events), 'False alarm in NORMAL')
    if previous is not None:
        require(status['last_command_id'] == previous['last_command_id'], 'Recovery changed applied command')
    if case in ('F01', 'F10'):
        observed['healthy_samples'] = check_path_quality(
            [*sampled, *telemetry], run_id, active, instant(injection['applied_at']).timestamp(), quality_end, scenario)
    return {**observed, 'run_id': run_id, 'control_status': state, 'active_path': status['active_path'],
            'samples': len(telemetry), 'events': len(events), 'command_id': status['last_command_id']
            or status['pending_command_id'] or (commands[0]['command_id'] if commands else None)}


def auth_check(client):
    before = client.status()['run_id']
    disabled = os.getenv('TEST_MODE') == 'false'
    expected = 403 if disabled else 401
    code = 'TEST_DISABLED' if disabled else 'UNAUTHORIZED'
    for path, body in (('/api/test/reset', {}),
                       ('/api/test/scenario', {'run_id': before, 'scenario': 'NORMAL'})):
        require(client.call(path, body=body, expected=expected, unauthenticated=True,
                            disabled=disabled)['error']['code'] == code, 'Unexpected test authorization code')
        require(client.call(path, body=body, expected=expected, unauthenticated=True, invalid_token=True,
                            disabled=disabled)['error']['code'] == code, 'Unexpected invalid-token response')
    if not disabled:
        body = {'run_id': f'nonexistent-{uuid4().hex}', 'scenario': 'NORMAL'}
        require(client.call('/api/test/scenario', body=body, expected=409)['error']['code'] == 'CONFLICT',
                'Expected ready-run conflict')
    require(client.status()['run_id'] == before, 'Authorization probe changed the run')
    return {'authorization_branch': code, 'run_id': before}


def read_check(client):
    run_id = client.status()['run_id']
    for route, cap in (('telemetry', 600), ('events', 200)):
        history(client, run_id, route, 1)
        for query in ('?limit=0', '?limit=1.5', '?limit=1&limit=2', f'?limit={cap + 1}'):
            require(client.call('/api/' + route, query=query, expected=400)['error']['code']
                    == 'INVALID_REQUEST', 'Incorrect invalid limit response')
    return {'run_id': run_id}


def run_checks(client, cases, seconds, controller_log=None):
    results = []
    for case in cases:
        report = {'id': case, 'remaining_evidence': GAPS.get(case)}
        try:
            if case in SCENARIOS:
                report['observation'] = scenario_check(client, case, seconds, controller_log)
            elif case == 'F16':
                report['observation'] = auth_check(client)
            elif case == 'F21':
                report['observation'] = read_check(client)
            if 'observation' not in report:
                report['result'] = 'BLOCKED'
            elif client.kind == 'mock':
                report['result'] = 'MOCK_PASS'
            elif report['observation'].get('timeout_evidence') == 'controller_measurements':
                report.update(result='PASS', remaining_evidence=None)
            else:
                report['result'] = 'PARTIAL' if case in GAPS else 'PASS'
        except EvidenceGap as exc:
            report.update(result='PARTIAL', reason=str(exc))
        except APIError as exc:
            report.update(result='FAIL', reason=api_diagnostic(exc), uncertain=exc.uncertain)
        results.append(report)
    return {'target_kind': client.kind, 'checks': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_target(parser)
    parser.add_argument('--observe', type=int, default=20, choices=range(5, 61), metavar='5–60')
    action = parser.add_mutually_exclusive_group(required=True)
    cases = [f'F{i:02d}' for i in range(1, 23)]
    action.add_argument('--cases', nargs='+', choices=['all', *cases])
    action.add_argument('--reset', action='store_true')
    action.add_argument('--inject', choices=sorted({row[0] for row in SCENARIOS.values()}))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--controller-measurements', type=Path,
                        help='live Controller measurement JSONL, read-only; timeout evidence for F14')
    args = parser.parse_args()
    if args.controller_measurements and args.kind == 'mock':
        parser.error('--controller-measurements applies to live targets; the mock writes no measurement log')
    try:
        client = client_from(args)
        with target_lock(client):
            before = client.status()  # validates readiness and distinguishes the mock before any write
            if args.reset:
                data = {'run_id': client.reset(before['run_id'])}
            elif args.inject:
                data = client.inject(before['run_id'], args.inject)
            else:
                data = run_checks(client, cases if 'all' in args.cases else args.cases, args.observe,
                                  args.controller_measurements)
        text = json.dumps(data, indent=2) + '\n'
        if args.output:
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(text)
        print(text, end='')
        states = {r['result'] for r in data.get('checks', [])}
        return 1 if 'FAIL' in states else 2 if states & {'PARTIAL', 'BLOCKED'} else 0
    except APIError as exc:
        parser.exit(1, f'{api_diagnostic(exc)}\n')
    except (ValueError, OSError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
