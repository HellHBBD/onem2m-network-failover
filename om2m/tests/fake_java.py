"""Runs FakeCSE from a prepared folder in place of ``java``; for unit tests only.

Like OM2M, it creates its built-in policy with the administrator identity found in
config.ini the first time, keeps that policy, and sends the currently configured
identity as the originator of notifications.
"""
import json
from pathlib import Path
import re
import threading

from om2m.tests.fake_cse import FakeCSE

config = dict(re.findall(r"(?m)^([\w.]+)=(.*)$", Path("configuration/config.ini").read_text()))
origin = config["org.eclipse.om2m.adminRequestingEntity"].replace("\\", "")
port = int(config["org.eclipse.equinox.http.jetty.http.port"])
database = Path("database/tree.json")
Path("log.out").write_text(origin)  # OM2M also writes identities to its own log

cse = FakeCSE(origin, port=port, notify_origin=origin,
              tree=json.loads(database.read_text()) if database.exists() else None,
              saved=lambda tree: (database.parent.mkdir(exist_ok=True),
                                  database.write_text(json.dumps(tree))))
threading.Event().wait()
