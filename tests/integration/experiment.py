"""Predeclare 20 paired trials, or a supplementary dataset, and execute one selected slot at a time."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shlex
import signal
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

from analysis_evidence import EVENTS_CAP
from api_client import APIError, add_target, api_diagnostic, client_from, normal, target_lock, wait_status
import deployment
from deployment import DeploymentError


WINDOW_MS = 60_000
SCRIPT = 'PERSISTENT'
# Supplementary datasets: Notification only, fixed operation times after admission, never compared
# with the paired trials. Each gap is longer than detection (3 samples) + the 5 s deadline + the
# 3 reconciliation rounds, so one operation never overlaps the control result of the previous one.
DESIGNS = {
    'bidirectional': {'trials': 10, 'script': 'A_B_A', 'steps': [
        {'at_ms': 0, 'scenario': 'FAULT_A'}, {'at_ms': 15_000, 'scenario': 'RECOVER_A'},
        {'at_ms': 30_000, 'scenario': 'FAULT_B'}, {'at_ms': 45_000, 'scenario': 'RECOVER_B'}]},
    'blocked-recovery': {'trials': 5, 'script': 'BLOCKED_RECOVERY', 'steps': [
        {'at_ms': 0, 'scenario': 'FAULT_ALL'}, {'at_ms': 20_000, 'scenario': 'RECOVER_B'}]},
}
ATTESTATIONS = ('platform_validation', 'mode_and_subscriptions', 'software_revision',
                'config_revision', 'environment', 'clock_quality', 'measurement_sources')
FIXED_FACTORS = ('software_revision', 'config_revision', 'environment')
FIXED_DEPLOYMENT = ('revision', 'om2m', 'settings_sha256')
SETTLE_S = 2  # lets records of requests sent just before the window ended reach the logs
START_TIMEOUT_S = 240
STOP_TIMEOUT_S = 90


def now_ms():
    return time.time_ns() // 1_000_000


class Interrupts:
    """Ctrl+C stops the work once; repeated ones cannot stop the saving and cleanup that follow."""

    def __init__(self):
        self.held = self.pending = self.raised = False

    def handle(self, *_):
        if self.raised or self.pending:
            os.write(2, b'Already stopping; please wait.\n')
        elif self.held:
            self.pending = True
        else:
            self.raised = True
            raise KeyboardInterrupt

    def hold(self):
        self.held = True

    def release(self):
        self.held = False
        if self.pending:
            self.pending, self.raised = False, True
            raise KeyboardInterrupt

    @contextmanager
    def installed(self):
        self.__init__()
        previous = signal.getsignal(signal.SIGINT)
        if previous is signal.default_int_handler:  # keep an inherited "ignore"
            signal.signal(signal.SIGINT, self.handle)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)


interrupts = Interrupts()


def plan(experiment_id, kind, *, rehearsal=False, design=None):
    if design:
        chosen = DESIGNS[design]
        slots = [{'trial_id': f'S{n:02}', 'pair_id': f'S{n:02}', 'order': n, 'condition': 'notification',
                  'scenario': chosen['script'], 'seed': None} for n in range(1, chosen['trials'] + 1)]
        return {'experiment_id': experiment_id, 'evidence_kind': 'synthetic' if kind == 'mock' else 'live',
                'purpose': 'rehearsal' if rehearsal else 'formal',
                'protocol': {'design': design, 'window_ms': WINDOW_MS, 'warmup_ms': 3000,
                             'script': chosen['script'], 'steps': chosen['steps']},
                'schedule': slots, 'trials': [], 'setup_failures': []}
    slots = []
    for pair in range(1, 21):
        conditions = ('polling', 'notification') if pair % 2 else ('notification', 'polling')
        for condition in conditions:
            slots.append({'trial_id': f'T{len(slots) + 1:02}', 'pair_id': f'P{pair:02}',
                          'order': len(slots) + 1, 'condition': condition,
                          'scenario': SCRIPT, 'seed': None})
    return {'experiment_id': experiment_id, 'evidence_kind': 'synthetic' if kind == 'mock' else 'live',
            'purpose': 'rehearsal' if rehearsal else 'formal',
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
        deployment.sync_directory(path.parent)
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


def records_folder(path):
    return path.with_name(path.stem + '.records')


class Recorder:
    """Machine-recorded facts for one live trial, beside the operator's attestation."""

    def __init__(self, dataset, path):
        self.dataset, self.path = dataset, path
        self.facts, home = deployment.inspect()
        if dataset['purpose'] == 'formal' and self.facts['revision']['modified']:
            raise DeploymentError('the checkout has uncommitted changes; a formal trial needs a committed revision')
        if dataset['trials']:
            reference = dataset['trials'][0]['deployment']
            changed = [key for key in FIXED_DEPLOYMENT if self.facts[key] != reference[key]]
            if changed:
                raise DeploymentError('the deployment differs from the first admitted trial: ' + ', '.join(changed))
        self.paths = deployment.raw_paths(home)
        self.start = deployment.mark(self.paths)
        self.clock = deployment.ClockWatch()

    def check_run(self, run_id, condition):
        mode = deployment.run_mode(self.paths['runs'], run_id)
        if mode != condition:
            raise DeploymentError(f'the Controller runs in {mode} mode, but this slot needs {condition}')


def collect(dataset, path, trial, paths):
    """After the window: is it still the same deployment, and which records did it leave?"""
    try:
        facts, _ = deployment.inspect()
        trial['deployment_after'] = {key: facts[key] for key in (*FIXED_DEPLOYMENT, 'processes')}
    except DeploymentError as exc:
        trial['deployment_after'] = {'error': str(exc)}
    captured = now_ms()
    records, ends = deployment.capture(paths, [dataset['raw_log_mark'], trial['raw_log_start']],
                                       records_folder(path) / trial['trial_id'])
    # Together: the new mark without the records would make finish skip this trial's records.
    interrupts.hold()
    dataset['raw_log_mark'] = ends
    trial['raw_records'] = {'captured_at_ms': captured, 'logs': records}
    interrupts.release()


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
    data = {key: data[key] for key in ('condition', 'dashboard_refresh_off', *ATTESTATIONS)}
    deployment.check_public(json.dumps(data))
    return data


def read_outcome(client, trial):
    """Post-window reads, kept apart from the measured window."""
    run_id = trial['run_id']
    for key in ('diagnostic_error', 'controller_events_error'):
        trial.pop(key, None)  # of an earlier, interrupted read
    # Diagnostic only; acceptance is determined by measurement and correlated Controller evidence.
    try:
        status = client.status()
        if status['run_id'] != run_id:
            raise APIError('Run changed before diagnostic read')
        trial['post_window_diagnostic'] = {key: status[key] for key in
            ('active_path', 'control_status', 'pending_command_id', 'last_command_id')}
        trial['command_id'] = status['pending_command_id'] or status['last_command_id']
    except APIError as exc:
        trial['diagnostic_error'] = str(exc)
    if 'steps' in trial:  # which path carried traffic at each sample, as the Device reported it
        trial.pop('telemetry_error', None)
        try:
            telemetry = client.call('/api/telemetry', query='?limit=600')
            if telemetry['run_id'] != run_id:
                raise APIError('Run changed before the telemetry history was read')
            trial['telemetry'] = telemetry['items']
        except APIError as exc:
            trial['telemetry_error'] = str(exc)
    # §5 projects §9 transitions as ACK events; the analysis derives revocations from them.
    requested = now_ms()
    try:
        events = client.call('/api/events', query=f'?limit={EVENTS_CAP}')
        if events['run_id'] != run_id:
            raise APIError('Run changed before the event history was read')
        trial['controller_events'] = {'requested_at_ms': requested, **events}
    except APIError as exc:
        trial['controller_events_error'] = str(exc)


def execute(client, dataset, path, slot, setup, observe, *, sleep=time.sleep, window_ms=WINDOW_MS, recorder=None):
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
        if recorder:
            operation = 'deployment'
            try:
                recorder.check_run(run_id, slot['condition'])
            except DeploymentError as exc:
                raise APIError(str(exc)) from None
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
    steps = dataset['protocol'].get('steps')
    if steps:
        trial['steps'] = []  # the acknowledged ones; a missing one shows where the sequence stopped
    if recorder:
        trial.update(deployment=recorder.facts, raw_log_start=recorder.start)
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
            for step in steps or ({'at_ms': 0, 'scenario': SCRIPT},):
                if step['at_ms']:
                    sleep(max(0, deadline - window_ms / 1000 + step['at_ms'] / 1000 - time.monotonic()))
                    trial['injection_dispatch'] = 'INTENT'
                    checkpoint()
                trial['injection'] = client.inject(run_id, step['scenario'])
                trial['injection_dispatch'] = 'ACKNOWLEDGED'
                if steps:
                    trial['steps'].append({**step, 'applied_at': trial['injection']['applied_at']})
                    checkpoint()
        except APIError as exc:  # any operations after a failed one are not sent
            trial['injection_error'] = str(exc)
            trial['injection_dispatch'] = 'UNCERTAIN' if exc.uncertain else 'NOT_SENT'
        checkpoint()
        sleep(max(0, deadline - time.monotonic()))
        # Silence during the measured window. The runner sends no trial request after it, so an
        # interruption from here on does not make its part of the HTTP count incomplete.
        trial['runner_state'] = 'OBSERVATION_WINDOW_ENDED'
        read_outcome(client, trial)
        if recorder:
            sleep(SETTLE_S)
            save_trial(dataset, path, trial, recorder)  # finish cannot recreate the clock samples
            collect(dataset, path, trial, recorder.paths)
    finally:
        client.on_send = None
        client.on_sent = None
        save_trial(dataset, path, trial, recorder)
    return trial


def save_trial(dataset, path, trial, recorder):
    if recorder:
        trial['clock_samples'] = [[row[key] for key in ('at_ms', 'offset_us', 'error_us')]
                                  for row in recorder.clock.samples]
    trial['recorded_at_ms'] = now_ms()
    write_json(path, dataset)


def load_dataset(args):
    dataset = json.loads(args.dataset.read_text(encoding='utf-8'))
    declared = plan(dataset['experiment_id'], args.kind, design=dataset['protocol'].get('design'))
    if any(dataset[key] != declared[key] for key in ('evidence_kind', 'schedule', 'protocol')):
        raise APIError('Dataset does not match this target kind or its declared protocol')
    if args.kind == 'live' and (dataset.get('purpose') not in ('formal', 'rehearsal')
                                or not set(deployment.SERVICE_LOGS) <= set(dataset.get('raw_log_mark', ()))):
        raise APIError('Live dataset has no purpose or raw log mark; declare it with this version of plan')
    return dataset


def select(dataset, number):
    if number > len(dataset['schedule']):
        raise APIError(f"This dataset declares only {len(dataset['schedule'])} slots")
    if number != len(dataset['trials']) + 1:
        raise APIError('Select the next unadmitted slot explicitly; admitted slots cannot be rerun')
    if dataset['trials'] and now_ms() < dataset['trials'][-1]['window_end_ms']:
        raise APIError('The previous admitted window has not ended; do not reset or change modes yet')
    if dataset['evidence_kind'] == 'live' and dataset['trials'] and 'raw_records' not in dataset['trials'][-1]:
        raise APIError('The previous admitted trial has no captured records; run the finish command first')
    return dataset['schedule'][number - 1]


def one_slot(args, client, dataset, setup_path):
    """Preflight or trial for the selected slot on the running deployment."""
    slot = select(dataset, args.slot)
    recorder = None
    try:
        setup = readiness_metadata(args.kind, slot['condition'], setup_path)
        if args.kind == 'live':
            if dataset['trials']:
                reference = dataset['trials'][0]['setup']
                changed = [name for name in FIXED_FACTORS if setup[name] != reference[name]]
                if changed:
                    raise APIError('Fixed experimental factors changed: ' + ', '.join(changed))
            recorder = Recorder(dataset, args.dataset)
            if client.port != deployment.ports(recorder.facts['settings'])['controller']:
                raise APIError('--url is not the Controller of this checkout')
    except (APIError, DeploymentError, ValueError) as exc:
        if args.action != 'preflight':
            dataset['setup_failures'].append({**slot, 'at_ms': now_ms(), 'reason': str(exc)})
            write_json(args.dataset, dataset)
        raise
    if args.action == 'preflight':
        status = client.status()
        if recorder:
            recorder.check_run(status['run_id'], slot['condition'])
        print(json.dumps({'target_kind': args.kind, 'slot': slot, 'ready_run_id': status['run_id'],
                          'currently_normal': normal(status), 'mode_setup': setup,
                          'deployment': recorder and recorder.facts}, indent=2))
        return None
    if not client.authorized or os.getenv('TEST_MODE') != 'true' or not os.getenv('TEST_TOKEN'):
        raise APIError('Trial requires --confirm-target, TEST_MODE=true and TEST_TOKEN')
    if recorder is None:
        return execute(client, dataset, args.dataset, slot, setup, args.observe)
    admitted = len(dataset['trials'])
    try:
        with recorder.clock:
            return execute(client, dataset, args.dataset, slot, setup, args.observe, recorder=recorder)
    except BaseException:
        # The interruption may have hit the last save, and the clock has one more sample now.
        if len(dataset['trials']) > admitted:
            save_trial(dataset, args.dataset, dataset['trials'][-1], recorder)
        raise


def problems(trial):
    found = [f'{key}: {trial[key]}' for key in ('injection_error', 'diagnostic_error', 'controller_events_error', 'telemetry_error')
             if trial.get(key)]
    if 'error' in trial.get('deployment_after', {}):
        found.append('deployment after the window: ' + trial['deployment_after']['error'])
    found += [f"raw log {name}: {row['error']}" for name, row in trial.get('raw_records', {}).get('logs', {}).items()
              if 'error' in row]
    return found


def slot_setup(args, condition, facts):
    """Complete the operator's shared attestation with what this command checked itself."""
    data = json.loads(args.setup.read_text(encoding='utf-8'))
    data.update(condition=condition, software_revision=facts['revision']['commit'],
                config_revision=deployment.digest(json.dumps(deployment.settings_in_use(), sort_keys=True).encode()),
                mode_and_subscriptions=f'nf.py start verified the subscriptions of {condition} mode')
    target = records_folder(args.dataset) / f'setup-{args.slot:02}-{now_ms()}.json'
    write_json(target, data, create=True)
    return target


def unrecorded(path):
    """Whether the saved dataset still lacks the records of its last admitted trial."""
    try:
        trials = json.loads(path.read_text(encoding='utf-8'))['trials']
    except (OSError, ValueError):
        return True  # unknown, so stop nothing
    return bool(trials) and 'raw_records' not in trials[-1]


def finish_command(args):
    return shlex.join([sys.executable, 'tests/integration/experiment.py', 'finish', '--kind', 'live', '--url', args.url,
                       '--dataset', str(args.dataset), '--slot', str(args.slot), '--cse-home', str(args.cse_home)])


def run_slot(args, client):
    """Start a fresh deployment in the slot's mode, run its trial, and stop the deployment."""
    begun = now_ms()
    dataset = load_dataset(args)
    slot = select(dataset, args.slot)
    facts = deployment.check_stopped(args.cse_home)
    folder = records_folder(args.dataset)
    folder.mkdir(mode=0o700, exist_ok=True)
    os.environ.update(TEST_MODE='true', TELEMETRY_ACQUISITION_MODE=slot['condition'])
    setup = slot_setup(args, slot['condition'], facts)
    log = folder / f'start-{args.slot:02}-{begun}.log'
    python = shlex.quote(sys.executable)
    trial = ready = None
    interrupts.hold()  # until the try block below can stop what is started here
    with open(log, 'xb') as output:
        # Its own session: Ctrl+C here must not stop the services inside an admitted window.
        process = subprocess.Popen(
            [sys.executable, '-u', 'scripts/nf.py', 'start', '--cse-home', str(args.cse_home.resolve()),
             '--device-cmd', f'{python} -m device_agent', '--controller-cmd', args.controller_cmd],
            cwd=deployment.ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True)
    try:
        interrupts.release()
        deadline = time.monotonic() + START_TIMEOUT_S
        while b'\nready: run_id=' not in log.read_bytes():
            if process.poll() is not None or time.monotonic() > deadline:
                lines = log.read_text(encoding='utf-8', errors='replace').strip().splitlines()
                reason = 'nf.py start failed: ' + next((x for x in reversed(lines) if x.startswith('error:')), 'timeout')
                dataset['setup_failures'].append({**slot, 'at_ms': now_ms(), 'reason': reason, 'operation': 'start'})
                write_json(args.dataset, dataset)
                raise DeploymentError(reason)
            time.sleep(0.2)
        ready = now_ms()
        trial = one_slot(args, client, dataset, setup)
        interrupts.hold()  # the caller releases it, once the deployment is stopped
    finally:
        interrupts.hold()
        if unrecorded(args.dataset):
            # Whatever ended the trial: its records are complete only while the services still run.
            print(f'The services were not stopped, because the records of slot {args.slot} are not saved yet. '
                  f'When its 60-second window is over, run:\n  {finish_command(args)}\n'
                  'and then: python scripts/nf.py stop', file=sys.stderr)
        else:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            try:
                process.wait(STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                raise DeploymentError('nf.py start did not stop; run nf.py stop') from None
    dataset.setdefault('sessions', []).append({'trial_id': slot['trial_id'], 'begun_at_ms': begun,
        'ready_at_ms': ready, 'admitted_at_ms': trial['admitted_at_ms'], 'recorded_at_ms': trial['recorded_at_ms'],
        'stopped_at_ms': now_ms()})
    write_json(args.dataset, dataset)
    deployment.check_stopped(args.cse_home)  # a leftover service would mix into the next trial
    return trial


def finish(args, client):
    """Collect what an interrupted admitted trial left behind. Its slot stays used."""
    dataset = load_dataset(args)
    if args.slot != len(dataset['trials']):
        raise APIError('finish applies only to the last admitted trial')
    if 'raw_records' in dataset['trials'][-1]:
        raise APIError('The records of this trial are already saved. If its services still run, stop them with '
                       'nf.py stop, then continue with the next slot')
    trial = dataset['trials'][-1]
    if now_ms() < trial['window_end_ms']:
        raise APIError('The admitted window has not ended; leave the deployment untouched and try again later')
    time.sleep(max(0, trial['window_end_ms'] / 1000 + SETTLE_S - time.time()))
    if 'controller_events' not in trial:
        read_outcome(client, trial)
    home = args.cse_home.resolve()
    try:
        facts, running = deployment.inspect()
        if facts['processes'] == trial['deployment']['processes']:
            home = running  # still the deployment of this trial, whatever --cse-home says
    except DeploymentError:
        pass  # collect records the reason
    collect(dataset, args.dataset, trial, deployment.raw_paths(home))
    write_json(args.dataset, dataset)
    return trial


def slot_range(text):
    first, _, last = text.partition('-')
    numbers = range(int(first), int(last or first) + 1)
    if not numbers or numbers[0] < 1 or numbers[-1] > 40:
        raise argparse.ArgumentTypeError('use N or N-M within 1-40')
    return numbers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    declare = actions.add_parser('plan', help='Offline dry-run; print schedule or create a new dataset')
    declare.add_argument('--experiment-id', required=True)
    declare.add_argument('--kind', choices=('mock', 'live'), required=True)
    declare.add_argument('--rehearsal', action='store_true', help='Label the dataset and every report as a rehearsal')
    declare.add_argument('--design', choices=DESIGNS, help='A supplementary dataset instead of the 20 pairs')
    declare.add_argument('--dataset', type=Path)
    check = actions.add_parser('check', help='Before a start: official OM2M copy, free ports, no other deployment')
    subs = {}
    for name, text in (('preflight', 'Read-only check of the running deployment'),
                       ('trial', 'Run one slot on the running deployment'),
                       ('run', 'For each slot: start a fresh deployment, run the trial, stop it'),
                       ('finish', 'Collect the records of an interrupted admitted trial')):
        sub = subs[name] = actions.add_parser(name, help=text)
        add_target(sub)
        sub.add_argument('--dataset', required=True, type=Path)
        if name == 'run':
            sub.add_argument('--slots', required=True, type=slot_range, metavar='N-M')
            sub.add_argument('--controller-cmd', default='node-red --settings controller/settings.js')
        else:
            sub.add_argument('--slot', required=True, type=int, choices=range(1, 41), metavar='1–40')
        if name != 'finish':
            sub.add_argument('--setup', type=Path, help='Sanitized operator attestation for the deployment')
        if name in ('trial', 'run'):
            sub.add_argument('--observe', type=int, default=20, choices=range(5, 61), metavar='5–60')
    for sub in (declare, check, subs['run'], subs['finish']):
        sub.add_argument('--cse-home', type=Path, default=deployment.ROOT / 'runtime' / 'om2m',
                         help='CSE copy made by nf.py prepare-cse (default: runtime/om2m)')
    args = parser.parse_args()
    try:
        if args.action == 'plan':
            dataset = plan(args.experiment_id, args.kind, rehearsal=args.rehearsal, design=args.design)
            if args.kind == 'live':
                # Older records stay out of the captures that follow.
                dataset['raw_log_mark'] = deployment.mark(deployment.raw_paths(args.cse_home.resolve()))
            if args.dataset:
                write_json(args.dataset, dataset, create=True)
            print(json.dumps(dataset, indent=2))
            return 0
        if args.action == 'check':
            print(json.dumps(deployment.check_stopped(args.cse_home), indent=2))
            return 0
        client = client_from(args)
        if args.action in ('run', 'finish') and args.kind != 'live':
            raise APIError(f'{args.action} is for live deployments only')
        with dataset_lock(args.dataset), target_lock(client), interrupts.installed():
            if args.action == 'run':
                if args.setup is None or not client.authorized:
                    raise APIError('run requires --setup and --confirm-target')
                os.environ.setdefault('TEST_TOKEN', secrets.token_urlsafe(32))
                for args.slot in args.slots:
                    trial = run_slot(args, client)
                    found = problems(trial)
                    print(f"slot {args.slot} {trial['condition']}: {trial['run_id']} "
                          + ('; '.join(found) or 'recorded'), flush=True)
                    if found:
                        parser.exit(1, 'Stopped: the trial stays in the dataset. Fix the cause, then continue '
                                       'with the next slot.\n')
                    interrupts.release()  # a Ctrl+C while the slot was being stopped takes effect here
                return 0
            if args.action == 'finish':
                trial = finish(args, client)
                print('The records are saved. Next: python scripts/nf.py stop, then the next slot.', file=sys.stderr)
            else:
                trial = one_slot(args, client, load_dataset(args), args.setup)
                if trial is None:
                    return 0
            print(json.dumps(trial, indent=2))
            return 1 if problems(trial) else 0
    except APIError as exc:
        parser.exit(1, f'{api_diagnostic(exc)}\n')
    except (DeploymentError, ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, f'{exc}\n')
    except KeyboardInterrupt:
        parser.exit(130, 'Interrupted. Any admitted trial stays in the dataset.\n')


if __name__ == '__main__':
    raise SystemExit(main())
