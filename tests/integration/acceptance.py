"""Execute public-API acceptance checks and report remaining evidence gaps."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from api_client import APIError, add_target, client_from, normal, target_lock, wait_status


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
    'F20': 'B-only post-switch fault hook (no documented scenario selects this)',
    'F21': 'Controlled stale, empty, 503 and timestamp-tie evidence on live deployment',
    'F22': 'B adapter replay at matched evaluation times, plus A retained-history evidence',
}


def require(value, message):
    if not value:
        raise APIError(message)


class EvidenceGap(RuntimeError):
    """The observed behavior lacks the evidence needed to pass the case."""


def api_diagnostic(error):
    if error.uncertain:
        return f'{error}; execution uncertain: the write may already have executed. Verify the target before retrying.'
    return str(error)


def history(client, run_id, resource, cap):
    data = client.call('/api/' + resource, query=f'?limit={cap}')
    require(data['run_id'] == run_id and len(data['items']) <= cap, 'Wrong run or history limit exceeded')
    return data['items']


def instant(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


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
            bad = path['status'] == 'DOWN' or path['latency_ms'] >= 100 or path['packet_loss_pct'] >= 10
            valid.append((sample['sequence'], bad))
    require(len(valid) >= 2 and valid[0][1] and not any(bad for _, bad in valid[1:])
            and valid[1][0] == valid[0][0] + 1,
            'TRANSIENT requires one valid abnormal A sample followed by recovery on the next sample')
    return valid[0][0]


def scenario_check(client, case, seconds):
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
    if case in ('F01', 'F02', 'F10'):
        # Observe beyond three telemetry periods; final IDLE alone misses brief false alarms.
        deadline = time.monotonic() + min(seconds, 5)
        while time.monotonic() < deadline:
            status = client.status()
            require(status['run_id'] == run_id and status['control_status'] == state
                    and status['active_path'] == active, 'Unexpected control or path transition')
            time.sleep(0.25)
    if case == 'F14':
        def unresolved(status):
            require(status['control_status'] not in ('SUCCESS', 'FAILED'),
                    'Command resolved without an observed UNKNOWN transition')
            return status['control_status'] == 'UNKNOWN'

        deadline = time.monotonic() + seconds
        unknown = wait_status(client, run_id, unresolved, seconds)
        observed['unknown_command_id'] = unknown['pending_command_id']
        status = wait_status(client, run_id, lambda s: s['control_status'] == state,
                             max(0, deadline - time.monotonic()))
        require(status['last_command_id'] == observed['unknown_command_id'],
                'UNKNOWN and subsequent SUCCESS refer to different commands')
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
        require(any(r['type'] == 'ACK' and r['command_id'] == command_id for r in events),
                'No correlated control transition in event history')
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
    if case in ('F04', 'F05'):
        require(any(r['type'] == 'ALARM' for r in events), 'No blocked alarm')
    if case == 'F01':
        require(not any(r['type'] == 'ALARM' for r in events), 'False alarm in NORMAL')
        require(normal(status), 'Conditions did not remain normal')
    if previous is not None:
        require(status['last_command_id'] == previous['last_command_id'], 'Recovery changed applied command')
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


def run_checks(client, cases, seconds):
    results = []
    for case in cases:
        report = {'id': case, 'remaining_evidence': GAPS.get(case)}
        try:
            if case in SCENARIOS:
                report['observation'] = scenario_check(client, case, seconds)
            elif case == 'F16':
                report['observation'] = auth_check(client)
            elif case == 'F21':
                report['observation'] = read_check(client)
            if 'observation' not in report:
                report['result'] = 'BLOCKED'
            elif client.kind == 'mock':
                report['result'] = 'MOCK_PASS'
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
    args = parser.parse_args()
    try:
        client = client_from(args)
        with target_lock(client):
            before = client.status()  # validates readiness and distinguishes the mock before any write
            if args.reset:
                data = {'run_id': client.reset(before['run_id'])}
            elif args.inject:
                data = client.inject(before['run_id'], args.inject)
            else:
                data = run_checks(client, cases if 'all' in args.cases else args.cases, args.observe)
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
