"""Predeclare 20 paired trials and execute one explicitly selected slot at a time."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

from analysis_evidence import EVENTS_CAP
from api_client import APIError, add_target, api_diagnostic, client_from, normal, target_lock, wait_status


WINDOW_MS = 60_000
SCRIPT = 'PERSISTENT'
ATTESTATIONS = ('platform_validation', 'mode_and_subscriptions', 'software_revision',
                'config_revision', 'environment', 'clock_quality', 'measurement_sources')
FIXED_FACTORS = ('software_revision', 'config_revision', 'environment')


def now_ms():
    return time.time_ns() // 1_000_000


def plan(experiment_id, kind):
    slots = []
    for pair in range(1, 21):
        conditions = ('polling', 'notification') if pair % 2 else ('notification', 'polling')
        for condition in conditions:
            slots.append({'trial_id': f'T{len(slots) + 1:02}', 'pair_id': f'P{pair:02}',
                          'order': len(slots) + 1, 'condition': condition,
                          'scenario': SCRIPT, 'seed': None})
    return {'experiment_id': experiment_id, 'evidence_kind': 'synthetic' if kind == 'mock' else 'live',
            'protocol': {'window_ms': WINDOW_MS, 'warmup_ms': 3000, 'script': SCRIPT},
            'schedule': slots, 'trials': [], 'setup_failures': []}


def write_json(path, data, *, create=False):
    # Same-directory atomic publication, with an exclusive link for initial creation.
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            json.dump(data, out, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        if create:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


@contextmanager
def dataset_lock(path):
    with socket.socket(socket.AF_UNIX) as lock:
        suffix = sha256(os.fsencode(path.resolve())).hexdigest()
        try:
            lock.bind(f'\0onem2m-c-dataset-{suffix}')
        except OSError:
            raise APIError('Dataset is already locked') from None
        yield


def readiness_metadata(kind, condition, path):
    if kind == 'mock':
        return {'condition': condition, 'environment': 'synthetic mock; not a real acquisition adapter'}
    if path is None:
        raise APIError('Live execution requires sanitized A/B deployment evidence via --setup')
    data = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or data.get('condition') != condition
            or os.getenv('TELEMETRY_ACQUISITION_MODE', 'notification') != condition
            or data.get('dashboard_refresh_off') is not True
            or any(not isinstance(data.get(key), str) or not data[key].strip() for key in ATTESTATIONS)):
        raise APIError('Deployment attestation is incomplete or the mode does not match the selected slot')
    return {key: data[key] for key in ('condition', 'dashboard_refresh_off', *ATTESTATIONS)}


def execute(client, dataset, path, slot, setup, observe, *, sleep=time.sleep, window_ms=WINDOW_MS):
    checkpoint = lambda: write_json(path, dataset)
    setup_attempts = []

    def record(target, run_id, scope, kind, started=None):
        target.append({'attempt_id': uuid4().hex, 'run_id': run_id, 'observation': 'sender',
                       'started_at_ms': now_ms() if started is None else started,
                       'sender': 'runner', 'receiver': 'controller',
                       'class': kind, 'scope': scope})

    client.on_send = lambda path, _: record(setup_attempts, None,
                                           'reset' if path.endswith('/reset') else 'pre_admission_probe',
                                           'peer_readiness')
    operation = 'status'
    try:
        initial = client.status()
        operation = 'reset'
        run_id = client.reset(initial['run_id'])
        if any(row['run_id'] == run_id for row in dataset['trials']):
            raise APIError('Reset returned a Run ID already admitted to this experiment')
        operation = 'readiness'
        wait_status(client, run_id, normal, observe)
        sleep(dataset['protocol']['warmup_ms'] / 1000)
        initial = client.status()
        if initial['run_id'] != run_id or not normal(initial):
            raise APIError('Initial A / IDLE and healthy paths not sustained after warm-up')
    except APIError as exc:
        dataset['setup_failures'].append({**slot, 'at_ms': now_ms(), 'reason': str(exc), 'setup': setup,
                                          'operation': operation, 'uncertain': exc.uncertain,
                                          'runner_http_attempts': setup_attempts})
        checkpoint()
        raise APIError(f'{operation}: {exc}', uncertain=exc.uncertain) from exc
    finally:
        client.on_send = None

    admitted = now_ms()
    deadline = time.monotonic() + window_ms / 1000
    trial = {**slot, 'run_id': run_id, 'admitted_at_ms': admitted, 'window_end_ms': admitted + window_ms,
             'setup': setup, 'runner_state': 'INTERRUPTED_OR_IN_PROGRESS', 'command_id': None,
             'injection': None, 'injection_dispatch': 'INTENT', 'runner_http_attempts': setup_attempts}
    dataset['trials'].append(trial)
    checkpoint()  # Before attempting injection, including connection establishment.

    started = None

    def require_open_window():
        if time.monotonic() >= deadline:
            raise APIError('Observation window expired before injection dispatch')

    def attempt(path, method):
        nonlocal started
        if path == '/api/test/scenario' and method == 'post':
            started = now_ms()
            require_open_window()  # Client calls this after connect, immediately before request().

    def sent(path, method):
        if path == '/api/test/scenario' and method == 'post':
            record(trial['runner_http_attempts'], run_id, 'trial', 'fault_injection', started)

    client.on_send = attempt
    client.on_sent = sent
    try:
        try:
            require_open_window()  # Admission checkpoint may have consumed the window.
            trial['injection'] = client.inject(run_id, SCRIPT)
            trial['injection_dispatch'] = 'ACKNOWLEDGED'
        except APIError as exc:
            trial['injection_error'] = str(exc)
            trial['injection_dispatch'] = 'UNCERTAIN' if exc.uncertain else 'NOT_SENT'
        checkpoint()
        sleep(max(0, deadline - time.monotonic()))
        # Silence during the measured window. This post-window status read is diagnostic only;
        # acceptance is determined by measurement and correlated Controller evidence.
        try:
            status = client.status()
            if status['run_id'] != run_id:
                raise APIError('Run changed before diagnostic read')
            trial['post_window_diagnostic'] = {key: status[key] for key in
                ('active_path', 'control_status', 'pending_command_id', 'last_command_id')}
            trial['command_id'] = status['pending_command_id'] or status['last_command_id']
        except APIError as exc:
            trial['diagnostic_error'] = str(exc)
        # §5 projects §9 transitions as ACK events; the analysis derives revocations from them.
        requested = now_ms()
        try:
            events = client.call('/api/events', query=f'?limit={EVENTS_CAP}')
            if events['run_id'] != run_id:
                raise APIError('Run changed before the event history was read')
            trial['controller_events'] = {'requested_at_ms': requested, **events}
        except APIError as exc:
            trial['controller_events_error'] = str(exc)
        trial['runner_state'] = 'OBSERVATION_WINDOW_ENDED'
    finally:
        client.on_send = None
        client.on_sent = None
        trial['recorded_at_ms'] = now_ms()
        checkpoint()
    return trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    declare = actions.add_parser('plan', help='Offline dry-run; print schedule or create a new dataset')
    declare.add_argument('--experiment-id', required=True)
    declare.add_argument('--kind', choices=('mock', 'live'), required=True)
    declare.add_argument('--dataset', type=Path)
    for mode in ('preflight', 'trial'):
        sub = actions.add_parser(mode)
        add_target(sub)
        sub.add_argument('--dataset', required=True, type=Path)
        sub.add_argument('--slot', required=True, type=int, choices=range(1, 41), metavar='1–40')
        sub.add_argument('--setup', type=Path, help='Sanitized operator attestation for the current deployment')
        if mode == 'trial':
            sub.add_argument('--observe', type=int, default=20, choices=range(5, 61), metavar='5–60')
    args = parser.parse_args()
    try:
        if args.action == 'plan':
            dataset = plan(args.experiment_id, args.kind)
            if args.dataset:
                write_json(args.dataset, dataset, create=True)
            print(json.dumps(dataset, indent=2))
            return 0
        client = client_from(args)
        with dataset_lock(args.dataset), target_lock(client):
            dataset = json.loads(args.dataset.read_text(encoding='utf-8'))
            declared = plan(dataset['experiment_id'], args.kind)
            if any(dataset[key] != declared[key] for key in ('evidence_kind', 'schedule', 'protocol')):
                raise APIError('Dataset does not match this target kind or paired protocol')
            if args.slot != len(dataset['trials']) + 1:
                raise APIError('Select the next unadmitted slot explicitly; admitted slots cannot be rerun')
            if dataset['trials'] and now_ms() < dataset['trials'][-1]['window_end_ms']:
                raise APIError('The previous admitted window has not ended; do not reset or change modes yet')
            slot = dataset['schedule'][args.slot - 1]
            try:
                setup = readiness_metadata(args.kind, slot['condition'], args.setup)
                if args.kind == 'live' and dataset['trials']:
                    reference = dataset['trials'][0]['setup']
                    changed = [name for name in FIXED_FACTORS if setup[name] != reference[name]]
                    if changed:
                        raise APIError('Fixed experimental factors changed: ' + ', '.join(changed))
            except APIError as exc:
                if args.action == 'trial':
                    dataset['setup_failures'].append({**slot, 'at_ms': now_ms(), 'reason': str(exc)})
                    write_json(args.dataset, dataset)
                raise
            if args.action == 'preflight':
                status = client.status()
                print(json.dumps({'target_kind': args.kind, 'slot': slot, 'ready_run_id': status['run_id'],
                                  'currently_normal': normal(status), 'mode_setup': setup}, indent=2))
                return 0
            if not client.authorized or os.getenv('TEST_MODE') != 'true' or not os.getenv('TEST_TOKEN'):
                raise APIError('Trial requires --confirm-target, TEST_MODE=true and TEST_TOKEN')
            trial = execute(client, dataset, args.dataset, slot, setup, args.observe)
            print(json.dumps(trial, indent=2))
            return 1 if any(trial.get(key) for key in
                            ('injection_error', 'diagnostic_error', 'controller_events_error')) else 0
    except APIError as exc:
        parser.exit(1, f'{api_diagnostic(exc)}\n')
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f'{exc}\n')
    except KeyboardInterrupt:
        parser.exit(130, 'Interrupted. Any admitted trial stays in the dataset.\n')


if __name__ == '__main__':
    raise SystemExit(main())
