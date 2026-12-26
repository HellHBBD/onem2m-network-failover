"""Recorded facts about the local live deployment: processes, OM2M build, clocks and raw logs.

Everything here reads /proc and files on this host (Linux). It sends no HTTP request and never
changes a raw log. Problems raise DeploymentError; they are never replaced by a guess.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import mkdtemp
import threading
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from om2m.settings import ConfigError, load_env_file, load_settings  # noqa: E402

OFFICIAL_CORE_SHA256 = 'd830dab91137fc1f7e49bb48742c1e23de24552f849af1788c3fea681148edea'
SERVICES = {'cse': 'cse_base_url', 'controller': 'controller_url', 'device': 'device_url'}
# Raw logs captured per trial. cse is relative to the CSE copy, the service logs to runtime/platform,
# the others to runtime/measurements. The service logs are where a failed write of a record shows.
SERVICE_LOGS = {'device-log': 'device.log', 'controller-log': 'controller.log'}
RAW_LOGS = {'device': 'device.jsonl', 'controller': 'controller.jsonl', 'runs': 'runs.jsonl',
            'attempts-device': 'attempts-device.jsonl', 'attempts-controller': 'attempts-controller.jsonl',
            'cse': 'log.out', **SERVICE_LOGS}
SECRETS_FILE = ROOT / 'config' / 'secrets' / 'platform.env'
SECRET_NAMES = ('TEST_TOKEN', 'INTERNAL_TOKEN')


class DeploymentError(RuntimeError):
    pass


def digest(data):
    return sha256(data).hexdigest()


def check_public(content):
    """Refuse output that holds a personal path, a token or an identity made by nf.py env."""
    found = []
    if str(Path.home()) in content or re.search(r'/home/|/Users/', content):
        found.append('a personal path')
    if re.search(r'\b(admin|CDevice|CController|Viewer|notifier)-[0-9a-f]{24}', content):
        found.append('a role identity')
    saved = {}
    if SECRETS_FILE.exists():  # nf.py hands these to the services; this shell may not have them
        try:
            load_env_file(SECRETS_FILE, saved)
        except (ConfigError, UnicodeError):
            raise ValueError('cannot be checked: the local secrets file is unreadable') from None
    tokens = [values.get(name) for values in (os.environ, saved) for name in SECRET_NAMES]
    if any(value and value in content for value in tokens):
        found.append('a token')
    if found:
        raise ValueError('contains ' + ' and '.join(found))


# Processes --------------------------------------------------------------------------

def argv(pid):
    return [part.decode(errors='replace').strip() for part in
            Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0') if part.strip()]


def stat_fields(pid):
    # The command name may contain spaces, so split after its closing parenthesis.
    return Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()


def listeners(port):
    """PIDs of this user's processes listening on a TCP port, and whether anything listens."""
    inodes = set()
    for table in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            if fields[3] == '0A' and int(fields[1].rpartition(':')[2], 16) == port:
                inodes.add(f'socket:[{fields[9]}]')
    pids = set()
    for folder in Path('/proc').glob('[0-9]*/fd'):
        try:
            if any(os.readlink(fd) in inodes for fd in folder.iterdir()):
                pids.add(int(folder.parent.name))
        except OSError:
            continue  # ended, or owned by another user
    return pids, bool(inodes)


def ancestors(pid):
    found = set()
    while pid > 1:
        found.add(pid)
        try:
            pid = int(stat_fields(pid)[1])
        except OSError:
            break
    return found


def related_processes(root=ROOT, home=None):
    """Services and start commands that write to this checkout's logs or this CSE copy."""
    found = {}
    for folder in Path('/proc').glob('[0-9]*'):
        try:
            args, cwd = argv(folder.name), Path(os.readlink(folder / 'cwd'))
            comm = (folder / 'comm').read_text().strip()
        except OSError:
            continue
        if not args:
            continue
        if cwd == root and ('-m', 'device_agent') in zip(args, args[1:]):
            role = 'device'
        elif cwd == root and (comm == 'node-red' or comm.startswith('node') and any(
                a.endswith('controller/settings.js') for a in args)):
            role = 'controller'
        elif Path(args[0]).name.startswith('java') and cwd == (home or root / 'runtime' / 'om2m'):
            role = 'cse'
        elif cwd == root and any(a.endswith('nf.py') for a in args) and 'start' in args:
            role = 'start command'
        else:
            continue
        found[int(folder.name)] = role
    return found


def ports(settings):
    return {name: urlsplit(settings[key]).port or 80 for name, key in SERVICES.items()}


def settings_in_use():
    try:
        return load_settings({'ONEM2M_SETTINGS_FILE': os.getenv('ONEM2M_SETTINGS_FILE')
                              or 'config/settings.local.json'})
    except ConfigError as exc:
        raise DeploymentError(f'settings: {exc}') from None


def core_bundle(home):
    """Hash the org.eclipse.om2m.core bundle that this CSE copy is configured to load."""
    jars = sorted((home / 'plugins').glob('org.eclipse.om2m.core_*.jar'))
    if len(jars) != 1:
        raise DeploymentError(f'the CSE copy has {len(jars)} org.eclipse.om2m.core bundles; expected one')
    try:
        config = (home / 'configuration' / 'config.ini').read_text(encoding='utf-8', errors='replace')
        content = jars[0].read_bytes()
    except OSError as exc:
        raise DeploymentError(f'cannot read the CSE copy: {type(exc).__name__}') from None
    if jars[0].name not in config:
        raise DeploymentError('config.ini of the CSE copy does not load its org.eclipse.om2m.core bundle')
    return {'bundle': jars[0].name, 'sha256': digest(content)}


def require_official(bundle):
    if bundle['sha256'] != OFFICIAL_CORE_SHA256:
        raise DeploymentError(f"not the official OM2M 1.4.1 build: {bundle['bundle']} has SHA-256 "
                              f"{bundle['sha256']}. Prepare a new copy as om2m/README.md describes")
    return bundle


def git(*args):
    try:
        return subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, text=True,
                              check=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise DeploymentError('cannot read the Git revision of this checkout') from None


def revision():
    return {'commit': git('rev-parse', 'HEAD'),
            'modified': bool(git('status', '--porcelain', '--untracked-files=no'))}


def check_stopped(home):
    """Before a start: nothing else may use this checkout's ports, logs or CSE copy."""
    settings = settings_in_use()
    busy = [f'port {port} ({name})' for name, port in ports(settings).items() if listeners(port)[1]]
    busy += [f'{role} process {pid}' for pid, role in sorted(related_processes(home=home.resolve()).items())]
    if busy:
        raise DeploymentError('another deployment uses the same ports or logs: ' + ', '.join(busy))
    return {'revision': revision(), 'om2m': require_official(core_bundle(home.resolve()))}


def writes_to_log(pid, name):
    """Whether the service's error output is the log that is captured; else failures would not be seen."""
    try:
        return os.path.samefile(f'/proc/{pid}/fd/2', ROOT / 'runtime' / 'platform' / SERVICE_LOGS[f'{name}-log'])
    except OSError:
        return False


def inspect():
    """Identify the one deployment behind the configured ports; refuse anything ambiguous."""
    settings = settings_in_use()
    pids = {}
    for name, port in ports(settings).items():
        owners, open_port = listeners(port)
        if len(owners) != 1:
            raise DeploymentError(f'{name}: ' + ('no service listens' if not open_port else
                                  'no single readable process listens') + f' on port {port}')
        pids[name] = owners.pop()
    try:
        folders = {name: Path(os.readlink(f'/proc/{pid}/cwd')) for name, pid in pids.items()}
        started = {name: int(stat_fields(pid)[19]) for name, pid in pids.items()}
    except OSError:
        raise DeploymentError('a service ended during the check') from None
    for name in ('controller', 'device'):
        if folders[name] != ROOT:
            raise DeploymentError(f'the {name} on the configured port runs from another folder, '
                                  'so its logs are not the ones of this checkout')
    home = folders['cse']
    own = set().union(*(ancestors(pid) for pid in pids.values()))
    others = {pid: role for pid, role in related_processes(home=home).items() if pid not in own}
    if others:
        raise DeploymentError('another deployment uses the same logs: ' + ', '.join(
            f'{role} process {pid}' for pid, role in sorted(others.items())))
    public = {key: value for key, value in settings.items() if key != 'bind_host'}
    return {'revision': revision(), 'om2m': require_official(core_bundle(home)), 'settings': public,
            'settings_sha256': digest(json.dumps(settings, sort_keys=True).encode()),
            'kernel': platform.release(), 'python': platform.python_version(),
            'service_logs': {name: writes_to_log(pids[name], name) for name in ('controller', 'device')},
            # PID and kernel start tick: equal values later mean that the service never restarted.
            'processes': {name: [pids[name], started[name]] for name in sorted(pids)}}, home


# Clocks -----------------------------------------------------------------------------

class ClockWatch:
    """Record wall minus monotonic time once per second.

    Linux slews both clocks together, so their difference changes only when the wall clock is
    stepped or the host was suspended.
    """

    def __init__(self, interval=1.0):
        self.interval, self.samples = interval, []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def sample():
        best = None
        for _ in range(5):  # keep the reading least disturbed by the scheduler
            before, wall, after = time.monotonic_ns(), time.time_ns(), time.monotonic_ns()
            if best is None or after - before < best[0]:
                best = (after - before, wall, wall - (before + after) // 2)
        return {'at_ms': best[1] // 1_000_000, 'offset_us': best[2] // 1000, 'error_us': best[0] // 1000 + 1}

    def _run(self):
        while not self._stop.is_set():
            self.samples.append(self.sample())
            self._stop.wait(self.interval)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *error):
        self._stop.set()
        self._thread.join()
        self.samples.append(self.sample())


# Raw logs -----------------------------------------------------------------------------

def raw_paths(home):
    folders = {'cse': home, **{name: ROOT / 'runtime' / 'platform' for name in SERVICE_LOGS}}
    return {name: folders.get(name, ROOT / 'runtime' / 'measurements') / file for name, file in RAW_LOGS.items()}


def mark(paths):
    """Current end of each log: [inode, size], or null while the file does not exist."""
    result = {}
    for name, path in paths.items():
        try:
            info = path.stat()
            result[name] = [info.st_ino, info.st_size]
        except FileNotFoundError:
            result[name] = None
    return result


def read_since(path, start):
    """Bytes appended after a mark and the new mark, following OM2M's one rotation to <name>.1."""
    try:
        with path.open('rb') as stream:
            inode, size = os.fstat(stream.fileno()).st_ino, os.fstat(stream.fileno()).st_size
            if start is None or inode == start[0]:
                offset = start[1] if start else 0
                if size < offset:
                    raise DeploymentError('truncated since the last mark')
                stream.seek(offset)
                data = stream.read()
                return data, [inode, offset + len(data)]
            current = stream.read()
        rotated = path.with_name(path.name + '.1')
        with rotated.open('rb') as stream:
            info = os.fstat(stream.fileno())
            if info.st_ino != start[0] or info.st_size < start[1]:
                raise DeploymentError('replaced or rotated more than once since the last mark')
            stream.seek(start[1])
            return stream.read() + current, [inode, len(current)]
    except FileNotFoundError:
        raise DeploymentError('missing, or replaced since the last mark') from None


def sync_directory(path):
    directory = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def capture(paths, starts, folder):
    """Copy the bytes each log gained into a new folder, unchanged, with their SHA-256.

    The copy is made in <name>.partial-* and renamed when complete, so an interruption never
    leaves an incomplete <name>. An existing <name> is a capture that the dataset never recorded
    (callers refuse recorded trials); it is kept as another <name>.partial-*. Nothing reads those.

    ``starts`` lists marks to try in order: the end of the previous capture, so that startup
    traffic is included, then the start of this trial. Also returns the marks for the next one.
    """
    folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    # mkdtemp creates private folders, which the confidential log.out needs.
    unfinished = lambda: Path(mkdtemp(prefix=f'{folder.name}.partial-', dir=folder.parent))
    if folder.exists():
        os.rename(folder, unfinished())  # replaces only the empty folder just created
    partial = unfinished()
    result, ends = {}, mark(paths)
    for name, path in paths.items():
        error = None
        for index, start in enumerate(starts):
            try:
                data, ends[name] = read_since(path, start[name])
            except (OSError, DeploymentError) as exc:
                error = str(exc) if isinstance(exc, DeploymentError) else type(exc).__name__
                continue
            with os.fdopen(os.open(partial / RAW_LOGS[name], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            result[name] = {'file': RAW_LOGS[name], 'bytes': len(data), 'sha256': digest(data)}
            if index:
                result[name]['note'] = f'records before this trial are not included: {error}'
            break
        else:
            result[name] = {'error': error}
    sync_directory(partial)
    os.rename(partial, folder)
    sync_directory(folder.parent)
    return result, ends


def run_mode(path, run_id):
    """Acquisition mode the Controller recorded for a run."""
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
        modes = [row['acquisition_mode'] for row in map(json.loads, lines) if row['run_id'] == run_id]
    except (OSError, ValueError, KeyError, TypeError):
        raise DeploymentError('the Controller run record is missing or unreadable') from None
    if len(modes) != 1:
        raise DeploymentError(f'the Controller recorded this run {len(modes)} times; expected once')
    return modes[0]
