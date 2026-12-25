"""Start the Device Agent: python -m device_agent

Starts paused with run_id=null (CONTRACT §8). A's start script prepares/resumes it through
the Controller. Requires A's om2m.client (docs/development/contracts/python-api.md).
"""
import logging
import sys

from .agent import DeviceAgent
from .attempts import AttemptLog
from .config import ConfigError, load_settings
from .peer import ControllerPeer
from .server import DeviceRuntime, serve


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = load_settings(role="DEVICE")
    except ConfigError as exc:
        logging.error("configuration error: %s", exc)
        return 2
    if not settings.cse_configured:
        logging.error("cse_base_url is still the example placeholder; set ONEM2M_SETTINGS_FILE")
        return 2
    if not settings.originator:
        logging.error("OM2M_DEVICE_ORIGINATOR must be set")
        return 2
    try:
        from om2m.client import OM2MClient  # provided by A (feature/platform)
    except ImportError:
        logging.error("om2m.client is not available yet (owned by A); see python-api.md")
        return 2

    attempts = AttemptLog()
    cse = OM2MClient(base_url=settings.cse_base_url, originator=settings.originator,
                     auth=settings.auth_headers, device_ae_name=settings.device_ae_name,
                     controller_ae_name=settings.controller_ae_name,
                     on_request=attempts.on_cse_request)
    peer = ControllerPeer(settings.controller_url, on_request=attempts.on_peer_request)
    agent = DeviceAgent(settings, cse, peer, attempts=attempts)
    runtime = DeviceRuntime(agent)
    httpd = serve(runtime, settings.bind_host, settings.device_port)
    agent.callback_ready = True
    runtime.start()
    logging.info("device agent listening on %s:%d (paused)", settings.bind_host, settings.device_port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        agent.pause()
        runtime.stop()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
