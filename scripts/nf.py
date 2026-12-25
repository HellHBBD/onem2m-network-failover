#!/usr/bin/env python3
"""Platform operations: python scripts/nf.py <command> --help"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from om2m import preflight  # noqa: E402
from om2m.admin import MODES, ProvisionError, Provisioner  # noqa: E402
from om2m.client import OM2MError  # noqa: E402
from om2m.settings import (ConfigError, ROLES, load_env_file, load_identities,  # noqa: E402
                           load_limits, load_settings)

RUNTIME = ROOT / "runtime" / "platform"
CAPABILITIES = RUNTIME / "capabilities.json"
MARKER = "nf-prepared"
MARKER_TEXT = "dedicated copy made by scripts/nf.py, format 2\n"
UNFINISHED_TEXT = "unfinished copy; delete this folder and run prepare-cse again\n"
ADMIN_KEY = "org.eclipse.om2m.adminRequestingEntity"
# These log every request together with its originator. Notifier stays at INFO because its
# lines are the record of the notifications that the CSE sent.
IDENTITY_LOGGERS = ("org.eclipse.om2m.core.router.Router",
                    "org.eclipse.om2m.binding.http.RestHttpServlet")
COAP_BUNDLE = "org.eclipse.om2m.binding.coap"
COAP_PORT = 5683
STOP_FILE = RUNTIME / "stop"
DEFAULT_ENV = ROOT / "config" / "secrets" / "platform.env"
SECRET_NAMES = [f"OM2M_{r}_{s}" for r in ROLES for s in ("ORIGINATOR", "AUTH_HEADERS")] + [
    "INTERNAL_TOKEN", "TEST_TOKEN"]
CSE_SETTINGS = {
    "org.eclipse.om2m.cseBaseAddress": "127.0.0.1",
    "org.eclipse.equinox.http.jetty.http.host": "127.0.0.1",
    "org.eclipse.om2m.dbReset": "false",
    # The default has one-second resolution, which makes /la and mni eviction pick an
    # arbitrary instance among those created within the same second.
    "org.eclipse.om2m.date.format": "yyyyMMdd'T'HHmmss,SSS",
    # OM2M deletes a subscription after too many consecutive failed notifications. The shipped
    # value of 3 does so at the fifth, so a short outage would stop notifications for good.
    "org.eclipse.om2m.subscriptions.nbOfFailedNotificationsBeforeDeletion": "1000000",
}


class OperationError(Exception):
    pass


class Interrupted(KeyboardInterrupt):
    """SIGTERM or SIGHUP (closed terminal), handled like Ctrl+C."""


class Signals:
    """While active, SIGINT, SIGTERM and SIGHUP raise Interrupted, unless held back."""

    def __init__(self):
        self.held = self.pending = False
        self.previous = {}

    def __enter__(self):
        self.held = self.pending = False
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None:
                self.previous[number] = signal.signal(number, self._interrupt)
        return self

    def __exit__(self, *error):
        for number, handler in self.previous.items():
            signal.signal(number, handler)
        self.previous.clear()

    def _interrupt(self, number, frame):
        if self.held:
            self.pending = True
        else:
            raise Interrupted

    @contextmanager
    def hold(self):
        """Deliver a signal only after this block, so that it cannot be cut in half."""
        self.held = True
        try:
            yield
        finally:
            self.held = False
        if self.pending:
            self.pending = False
            raise Interrupted

    def ignore(self):
        """From here on only an orderly shutdown remains, and nothing may cut it short."""
        self.held = True


SIGNALS = Signals()


# Environment and CSE preparation ------------------------------------------------

def cmd_env(args):
    path = args.env_file
    if path.exists():
        raise OperationError(f"{path} already exists; delete it yourself to rotate identities")
    token = lambda: secrets.token_urlsafe(32)  # noqa: E731
    name = lambda prefix: prefix + secrets.token_hex(12)  # noqa: E731
    lines = [
        "# Local secrets. Never commit or share this file.",
        f"OM2M_ADMIN_ORIGINATOR={name('admin-')}:{secrets.token_hex(16)}",
        f"OM2M_DEVICE_ORIGINATOR={name('CDevice-')}",
        f"OM2M_CONTROLLER_ORIGINATOR={name('CController-')}",
        f"OM2M_VIEWER_ORIGINATOR={name('Viewer-')}",
        f"INTERNAL_TOKEN={token()}",
        f"TEST_TOKEN={token()}",
        "TEST_MODE=false",
        "TELEMETRY_ACQUISITION_MODE=notification",
        "ONEM2M_SETTINGS_FILE=config/settings.local.json",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    print(f"wrote {path}")
    local = ROOT / "config" / "settings.local.json"
    if not local.exists():
        local.write_text(json.dumps(
            {"cse_base_url": "http://127.0.0.1:8080/~/in-cse/in-name"}, indent=2) + "\n",
            encoding="utf-8")
        print(f"wrote {local}")


def edit_config_ini(text: str, values: dict) -> str:
    """Set Java-properties keys, replacing existing lines and appending the rest."""
    pending = dict(values)
    output = []
    for line in text.splitlines():
        match = re.match(r"\s*([^#!=:\s]+)\s*[=:]", line)
        if match and match.group(1) in values:
            key = match.group(1)
            if key in pending:
                output.append(f"{key}={_escape(pending.pop(key))}")
            continue
        output.append(line)
    output += [f"{key}={_escape(value)}" for key, value in pending.items()]
    return "\n".join(output) + "\n"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:").replace("=", "\\=")


def write_config(home: Path, values: dict) -> None:
    path = home / "configuration" / "config.ini"
    text = edit_config_ini(path.read_text(encoding="utf-8", errors="surrogateescape"), values)
    path.write_text(text, encoding="utf-8", errors="surrogateescape")


def remove_coap(home: Path) -> bool:
    """Take the unused CoAP binding out of a prepared copy: it listens on all interfaces."""
    jars = list((home / "plugins").glob(COAP_BUNDLE + "_*.jar"))
    config = home / "configuration" / "config.ini"
    text = config.read_text(encoding="utf-8", errors="surrogateescape")
    changed = re.sub(r"(?m)^(osgi\.bundles\s*=)(.*)$", lambda m: m.group(1) + ",".join(
        entry for entry in m.group(2).split(",") if COAP_BUNDLE not in entry), text)
    config.write_text(changed, encoding="utf-8", errors="surrogateescape")
    listing = home / "configuration" / "org.eclipse.equinox.simpleconfigurator" / "bundles.info"
    if listing.is_file():
        lines = listing.read_text(encoding="utf-8").splitlines(keepends=True)
        listing.write_text("".join(x for x in lines if not x.startswith(COAP_BUNDLE + ",")),
                           encoding="utf-8")
    for jar in jars:
        jar.unlink()
    return bool(jars)


def quiet_logs(home: Path) -> bool:
    """Keep role identities out of the copy's log.out."""
    path = home / "log4j.configuration"
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    path.write_text(edit_config_ini(text, {f"log4j.logger.{x}": "WARN" for x in IDENTITY_LOGGERS}),
                    encoding="utf-8", errors="surrogateescape")
    return True


def bootstrap(home: Path, settings: dict, identities: dict, timeout: float) -> None:
    """Create the CSE database as the administrator, then take that identity out of the CSE.

    OM2M sends adminRequestingEntity as the originator of notifications, so while it holds
    the administrator identity every subscriber receives it. The identity is only needed
    once, when the database and its acp_admin policy are created.
    """
    platform = Provisioner(settings, identities, load_limits())
    children = []
    try:
        launch(children, "cse-prepare", cse_command(home), role_env("CSE"), home)
        wait_for("CSE", lambda: platform.admin.get_resource(""), timeout, children)
        platform.harden_builtin()
    finally:
        SIGNALS.ignore()
        shut_down(children)
    write_config(home, {ADMIN_KEY: "notifier-" + secrets.token_hex(16)})


def cmd_prepare_cse(args):
    source, target = args.source.resolve(), args.target.resolve()
    config = source / "configuration" / "config.ini"
    if not config.is_file() or not (source / "plugins").is_dir():
        raise OperationError("--from must be an OM2M in-cse folder with configuration/ and plugins/")
    if target.exists():
        raise OperationError(f"{target} already exists; choose another --to or remove it yourself")
    identities, settings = load_identities(), load_settings()
    url = urlsplit(settings["cse_base_url"])
    if (url.port or 80) != args.port:
        raise ConfigError(f"cse_base_url does not use --port {args.port}")
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex((url.hostname, args.port)) == 0:
            raise OperationError(f"port {args.port} is in use; stop that program first")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        prepare(source, target, args, settings, identities)
    except KeyboardInterrupt:
        left = f"; delete the unfinished copy {target}" if target.exists() else ""
        raise OperationError("interrupted; no CSE was prepared" + left) from None
    print(f"prepared {target}\nstart it with: python scripts/nf.py start --cse-home {target}")


def prepare(source: Path, target: Path, args, settings: dict, identities: dict) -> None:
    target.mkdir(mode=0o700)  # config.ini, the database and OM2M's own log hold identities
    try:
        # Nothing below runs after SIGKILL or a power failure, so say first what this is.
        (target / MARKER).write_text(UNFINISHED_TEXT, encoding="utf-8")
        # The source stays untouched, and its database and logs are never carried over.
        shutil.copytree(source, target, dirs_exist_ok=True, ignore=lambda folder, names: [
            n for n in names if Path(folder) == source
            and (n in (MARKER, "database", "logs", "log") or re.search(r"\.(out|log)(\.\d+)?$", n))])
        target.chmod(0o700)  # copytree copies the source folder's mode
        (target / "configuration" / "config.ini").chmod(0o600)
        write_config(target, {
            **CSE_SETTINGS,
            ADMIN_KEY: identities["ADMIN"].originator,
            "org.eclipse.om2m.guestRequestingEntity": "disabled-" + secrets.token_hex(16),
            "org.eclipse.equinox.http.jetty.http.port": str(args.port)})
        if remove_coap(target):
            print("removed the unused CoAP binding from the copy")
        if not quiet_logs(target):
            print("warning: no log4j.configuration in this build; its log may contain identities",
                  file=sys.stderr)
        print("starting the copy once to create its database; this takes about 30 s")
        bootstrap(target, settings, identities, args.timeout)
        (target / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    except BaseException:
        SIGNALS.ignore()
        shutil.rmtree(target, ignore_errors=True)  # created above, so nothing else is lost
        raise


def check_copy(home: Path, admin: str, allow_default: bool) -> bool:
    """Refuse a CSE folder that would send the administrator identity to subscribers.

    Returns whether prepare-cse made the folder.
    """
    try:
        marker = (home / MARKER).read_text(encoding="utf-8")
    except OSError:
        marker = None
    if marker == UNFINISHED_TEXT:
        raise OperationError(f"prepare-cse did not finish this copy; stop any CSE still running "
                             f"from it, delete {home} and run prepare-cse again")
    if marker not in (None, MARKER_TEXT):
        raise OperationError("this CSE copy was prepared by an older version and its "
                             "administrator identity may be known to subscribers; create new "
                             "identities with nf.py env and a new copy with prepare-cse")
    # Also covers a copy whose marker is missing, such as one interrupted in an older version.
    try:
        config = (home / "configuration" / "config.ini").read_text(
            encoding="utf-8", errors="surrogateescape")
    except OSError:
        raise OperationError("--cse-home has no readable configuration/config.ini") from None
    value = re.search(rf"(?m)^\s*{re.escape(ADMIN_KEY)}\s*[=:]\s*(.*?)\s*$", config)
    if value and re.sub(r"\\(.)", r"\1", value.group(1)) == admin and not allow_default:
        raise OperationError("this CSE is configured to send the administrator identity with "
                             "every notification; create a copy with prepare-cse")
    return marker is not None


# Helpers --------------------------------------------------------------------------

def provisioner(args) -> Provisioner:
    return Provisioner(load_settings(), load_identities(allow_default=args.allow_default_admin),
                       load_limits())


def capabilities() -> dict:
    try:
        value = json.loads(CAPABILITIES.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def token(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ConfigError(f"{name} is required")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Local services only: ignore proxy variables and never forward the token elsewhere.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def call(method: str, url: str, internal_token: str = "", timeout: float = 5.0) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if method == "POST":
        data = b"{}"
        headers.update({"Content-Type": "application/json", "X-Internal-Token": internal_token})
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    route = urlsplit(url).path
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            value = json.loads(response.read(1 << 20))
    except urllib.error.HTTPError as exc:
        raise OperationError(f"{method} {route} returned HTTP {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise OperationError(f"{method} {route} failed ({type(exc).__name__})") from None
    if not isinstance(value, dict):
        raise OperationError(f"{method} {route} returned an invalid body")
    return value


def wait_for(description: str, probe, timeout: float, children=()):
    end = time.monotonic() + timeout
    error = "no response"
    while time.monotonic() < end:
        for name, process in children:
            if process.poll() is not None:
                raise OperationError(f"{name} exited with code {process.returncode}")
        try:
            if probe():
                return
        except (OperationError, OM2MError) as exc:
            error = str(exc)
        time.sleep(0.5)
    raise OperationError(f"{description} not ready after {timeout:.0f} s: {error}")


def role_env(role: str) -> dict:
    """Give each process only the secrets of its own role."""
    allowed = {"DEVICE": {"OM2M_DEVICE_ORIGINATOR", "OM2M_DEVICE_AUTH_HEADERS", "INTERNAL_TOKEN"},
               "CONTROLLER": {"OM2M_CONTROLLER_ORIGINATOR", "OM2M_CONTROLLER_AUTH_HEADERS",
                              "INTERNAL_TOKEN", "TEST_TOKEN"},
               "CSE": set()}[role]
    return {k: v for k, v in os.environ.items() if k not in SECRET_NAMES or k in allowed}


_SEPARATE = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})


def launch(children: list, name: str, command, env: dict, cwd: Path) -> None:
    """Start a process and add it to children, so that every started one is also stopped."""
    RUNTIME.mkdir(parents=True, exist_ok=True)
    # Logs can contain identities, and children write their own files: owner only.
    previous = os.umask(0o077)
    try:
        path = RUNTIME / f"{name}.log"
        with SIGNALS.hold(), open(path, "ab") as log:
            path.chmod(0o600)
            # A separate session keeps Ctrl+C away from the children, so they are still
            # running when they are asked to pause.
            process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, **_SEPARATE)
            children.append((name, process))
    except OSError as exc:
        raise OperationError(f"cannot launch {name}: {type(exc).__name__}") from None
    finally:
        os.umask(previous)
    print(f"launched {name}; log: runtime/platform/{name}.log")


def split_command(text: str) -> list:
    parts = shlex.split(text, posix=os.name != "nt")
    if not parts:
        raise ConfigError("empty launch command")
    return [p.strip('"') for p in parts] if os.name == "nt" else parts


def cse_command(home: Path) -> list:
    launchers = sorted((home / "plugins").glob("org.eclipse.equinox.launcher_*.jar"))
    if len(launchers) != 1:
        raise OperationError("--cse-home has no unique Equinox launcher in plugins/")
    # CSE timestamps carry no zone, so the JVM itself must run in UTC.
    return [os.environ.get("OM2M_JAVA", "java"), "-Duser.timezone=UTC", "-Dfile.encoding=UTF-8",
            "-Declipse.ignoreApp=true", "-Dosgi.clean=true", "-jar", str(launchers[0]), "-noExit"]


def signal_tree(process, number: int) -> bool:
    """Signal a launched process and everything it started; False when nothing is left.

    Each child leads its own process group (see _SEPARATE), so a service behind a wrapper
    script is reached as well, even when the wrapper itself has already ended. Windows has no
    equivalent, so only the direct child is signalled there.
    """
    ended = process.poll() is not None  # also reaps it, so that it no longer counts
    if os.name == "nt":
        if number and not ended:
            process.terminate()
        return not ended
    try:
        os.killpg(process.pid, number)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def shut_down(children) -> None:
    for name, process in reversed(children):
        if signal_tree(process, signal.SIGTERM):
            end = time.monotonic() + 10
            while signal_tree(process, 0) and time.monotonic() < end:
                time.sleep(0.05)
            if signal_tree(process, 0):
                signal_tree(process, getattr(signal, "SIGKILL", signal.SIGTERM))
            process.wait()
        print(f"stopped {name}")


def pause_all(settings: dict, internal_token: str) -> bool:
    """Stop new control first, then telemetry."""
    good = True
    for name, origin in (("controller", settings["controller_url"]),
                         ("device", settings["device_url"])):
        try:
            if call("POST", origin + "/internal/run/pause", internal_token) != {"paused": True}:
                raise OperationError("pause was not confirmed")
            print(f"paused {name}")
        except OperationError as exc:
            print(f"could not pause {name}: {exc}", file=sys.stderr)
            good = False
    return good


# Commands ----------------------------------------------------------------------------

def cmd_preflight(args):
    report = preflight.run(provisioner(args), callback_host=args.callback_host)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    CAPABILITIES.write_text(json.dumps(report["capabilities"], indent=2) + "\n", encoding="utf-8")
    (RUNTIME / "preflight.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for item in report["checks"]:
        print(f"{item['status']:<12}{item['check']}: "
              f"{json.dumps(item['detail'], ensure_ascii=False)}")
    if any(item["status"] == preflight.FAIL for item in report["checks"]):
        raise OperationError("preflight failed; see runtime/platform/preflight.json")


def warn_builtin(platform: Provisioner) -> None:
    extras = len(platform.builtin_extras())
    if extras:
        print(f"warning: the built-in policy gives {extras} other identities access to all "
              "resources; on a dedicated CSE run: nf.py harden --dedicated", file=sys.stderr)


def cmd_harden(args):
    if not args.dedicated:
        raise OperationError("this changes the CSE's own acp_admin policy; add --dedicated "
                             "only if no other project uses this CSE")
    print("\n".join(provisioner(args).harden_builtin()))


def cmd_init(args):
    platform = provisioner(args)
    warn_builtin(platform)
    print("\n".join(platform.initialize()))


def cmd_check(args):
    platform = provisioner(args)
    problems = platform.check_existing(require_all=True)
    if not problems:
        problems = platform.check_subscriptions(args.mode)
    if problems:
        raise OperationError("; ".join(problems))
    print("resource tree, policies and subscriptions match the definition")


def cmd_cleanup(args):
    if not args.yes:
        raise OperationError("this deletes the project's CSE resources and history; add --yes")
    print("\n".join(provisioner(args).cleanup()) or "nothing to delete")


def cmd_start(args):
    platform = provisioner(args)
    settings = platform.settings
    internal = token("INTERNAL_TOKEN")
    test_mode = os.environ.get("TEST_MODE", "false")
    mode = os.environ.get("TELEMETRY_ACQUISITION_MODE", "notification")
    if test_mode not in ("true", "false"):
        raise ConfigError("TEST_MODE must be true or false")
    if mode not in MODES:
        raise ConfigError("TELEMETRY_ACQUISITION_MODE must be notification or polling")
    if mode == "polling" and test_mode != "true":
        raise ConfigError("polling requires TEST_MODE=true")
    if test_mode == "true" and token("TEST_TOKEN") == internal:
        raise ConfigError("TEST_TOKEN and INTERNAL_TOKEN must differ")
    dedicated = bool(args.cse_home) and check_copy(
        args.cse_home, platform.identities["ADMIN"].originator, args.allow_default_admin)
    STOP_FILE.unlink(missing_ok=True)
    services = {"controller": settings["controller_url"], "device": settings["device_url"]}
    children = []
    running = False  # from the start request until this command hands over or pauses
    try:
        if args.cse_home:
            home = args.cse_home.resolve()
            launch(children, "cse", cse_command(home), role_env("CSE"), home)
        wait_for("CSE", lambda: platform.admin.get_resource(""), args.timeout, children)
        if dedicated:
            print("\n".join(platform.harden_builtin()))
        warn_builtin(platform)
        print("\n".join(platform.initialize()))
        for name, command in (("device", args.device_cmd), ("controller", args.controller_cmd)):
            if command:
                launch(children, name, split_command(command), role_env(name.upper()), ROOT)
        for name, origin in services.items():
            wait_for(f"{name} callback",
                     lambda: call("GET", origin + "/healthz", timeout=1)["callback_ready"] is True,
                     args.timeout, children)
        if any(call("GET", o + "/healthz", timeout=1).get("run_ready") for o in services.values()):
            raise OperationError("a run is already active; run the stop command first")
        print("\n".join(platform.subscribe(mode, capabilities())))
        # Control starts only after every required subscription has been verified.
        running = True
        result = call("POST", services["controller"] + "/internal/run/start", internal, 30)
        run_id = result.get("run_id")
        if result.get("ready") is not True or not run_id:
            raise OperationError("controller did not report a ready run")
        for name, origin in services.items():
            health = call("GET", origin + "/healthz", timeout=1)
            if health.get("run_ready") is not True or health.get("run_id") != run_id:
                raise OperationError(f"{name} is not ready on the new run")
        print(f"ready: run_id={run_id} mode={mode} test_mode={test_mode}", flush=True)
        if children:
            print("press Ctrl+C, or run the stop command, to stop", flush=True)
            while not STOP_FILE.exists():
                for name, process in children:
                    if process.poll() is not None:
                        raise OperationError(f"{name} exited with code {process.returncode}")
                time.sleep(0.5)
        else:
            running = False  # the services were started elsewhere and keep running
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        if not running:
            raise OperationError("interrupted before the run started") from None
    finally:
        SIGNALS.ignore()  # every step below is bounded
        if running:
            pause_all(settings, internal)
        shut_down(children)
        STOP_FILE.unlink(missing_ok=True)


def cmd_stop(args):
    settings = load_settings()
    good = pause_all(settings, token("INTERNAL_TOKEN"))
    # A foreground start process stops the services it launched; others are left alone.
    RUNTIME.mkdir(parents=True, exist_ok=True)
    STOP_FILE.touch()
    print("CSE history was kept; services not launched by the start command keep running")
    if not good:
        raise OperationError("not every service confirmed the pause")


def host_addresses() -> list:
    """Non-loopback IPv4 addresses of this host."""
    found = set()
    try:
        found.update(info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None,
                                                               socket.AF_INET))
    except OSError:
        pass
    # Ubuntu maps the host name to 127.0.1.1, so also ask which address the default route
    # uses. Connecting a UDP socket sends nothing; the target is a documentation address.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            found.add(probe.getsockname()[0])
        except OSError:
            pass
    return sorted(a for a in found if not a.startswith("127.") and a != "0.0.0.0")


def cmd_exposure(args):
    """Report which project ports answer on a non-loopback address of this host."""
    settings = load_settings()
    addresses = host_addresses()
    exposed = []
    for key in ("cse_base_url", "controller_url", "device_url"):
        parts = urlsplit(settings[key])
        port = parts.port or (443 if parts.scheme == "https" else 80)
        for address in addresses:
            with socket.socket() as probe:
                probe.settimeout(1)
                if probe.connect_ex((address, port)) == 0:
                    exposed.append(f"{key} port {port}")
        print(f"{key}: {parts.scheme} port {port}")
    for address in addresses:
        # UDP gives no connection to test, but a failed bind shows that something listens.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.bind((address, COAP_PORT))
            except OSError:
                exposed.append(f"UDP port {COAP_PORT} (OM2M's CoAP default)")
    print("tested addresses: " + (", ".join(addresses) or "none"))
    if not addresses:
        raise OperationError("no non-loopback address to test from; result is inconclusive")
    if exposed:
        raise OperationError("reachable beyond loopback: " + ", ".join(sorted(set(exposed))))
    print(f"no listed TCP port, nor UDP {COAP_PORT}, is open on a non-loopback address")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--allow-default-admin", action="store_true",
                        help="rehearsal on an unmodified Lab CSE only; not acceptable for delivery")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, function, text):
        sub = commands.add_parser(name, help=text)
        sub.set_defaults(function=function)
        return sub

    add("env", cmd_env, "create local identities and tokens")
    sub = add("prepare-cse", cmd_prepare_cse, "copy an OM2M in-cse folder and harden the copy")
    sub.add_argument("--from", dest="source", type=Path, required=True)
    sub.add_argument("--to", dest="target", type=Path, default=ROOT / "runtime" / "om2m")
    sub.add_argument("--port", type=int, default=8080)
    sub.add_argument("--timeout", type=float, default=120)
    sub = add("preflight", cmd_preflight, "measure CSE behaviour with temporary resources")
    sub.add_argument("--callback-host", default="127.0.0.1")
    add("init", cmd_init, "create or verify AE, CNT and ACP resources")
    sub = add("harden", cmd_harden, "restrict the CSE's built-in policy to the administrator")
    sub.add_argument("--dedicated", action="store_true")
    sub = add("check", cmd_check, "verify resources and subscriptions without changes")
    sub.add_argument("--mode", choices=MODES, default="notification")
    sub = add("start", cmd_start, "initialise, subscribe and start a run")
    sub.add_argument("--cse-home", type=Path, help="launch this OM2M folder")
    sub.add_argument("--device-cmd", help="command that launches the Device Agent")
    sub.add_argument("--controller-cmd", help="command that launches Node-RED")
    sub.add_argument("--timeout", type=float, default=90)
    add("stop", cmd_stop, "pause control and telemetry, then stop launched services")
    add("exposure", cmd_exposure, "check that ports are loopback only")
    sub = add("cleanup", cmd_cleanup, "delete the project's CSE resources")
    sub.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command != "env" and args.env_file.exists():
            values = dict(os.environ)
            load_env_file(args.env_file, values)
            os.environ.update(values)
        with SIGNALS:
            args.function(args)
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 1
    except (ConfigError, OperationError, ProvisionError, OM2MError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
