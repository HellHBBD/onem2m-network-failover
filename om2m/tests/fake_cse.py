"""In-memory stand-in for OM2M 1.4.1, for unit tests only. Never use it as evidence.

It copies behaviour read in the 1.4.1 sources: C-prefixed AE registration without an
ACP check, regex originator matching, self privileges on ACPs, enforced mni but not
mbs/mia, enc accepted but not stored, and deletion of failing subscriptions.
"""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import itertools
import json
import re
import threading
import urllib.request

KINDS = {1: "acp", 2: "ae", 3: "cnt", 4: "cin", 23: "sub"}
BITS = {"POST": 1, "GET": 2, "PUT": 4, "DELETE": 8}
BASE = "/~/in-cse/in-name"


class FakeCSE:
    def __init__(self, admin="root-admin", *, port=0, notify_origin="/in-cse", tree=None,
                 saved=None):
        self.lock = threading.RLock()
        self.ids = itertools.count(1)
        self.failures = {}
        self.enc_support = False
        self.truncate = False
        self.wrong_ri = False
        self.lost_counts = 0  # cni updates lost by overlapping creates
        self.rsc = None  # overrides X-M2M-RSC
        self.notify_origin, self.saved = notify_origin, saved
        full = {"acr": [{"acor": [admin], "acop": 63}]}
        self.tree = tree or {
            "": {"kind": "cb", "a": {"ri": "/in-cse", "rn": "in-name", "csi": "/in-cse",
                                     "acpi": ["/in-cse/acp-0"]}},
            "acp_admin": {"kind": "acp", "a": {"ri": "/in-cse/acp-0", "rn": "acp_admin",
                                               "pv": {"acr": [{"acor": [admin, "/in-cse"],
                                                                   "acop": 63}]},
                                               "pvs": full}}}
        cse = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    status, rsc, body = cse.handle(self.command, self.path, self.headers, raw)
                except Reply as reply:
                    status, rsc, body = reply.args
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("X-M2M-RSC", str(rsc if cse.rsc is None else cse.rsc))
                self.send_header("X-M2M-RI", "other" if cse.wrong_ri
                                 else self.headers.get("X-M2M-RI", ""))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}{BASE}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if saved:
            saved(self.tree)

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def allowed(self, node, origin, bit):
        if node["kind"] == "acp":
            rules = node["a"]["pvs"]["acr"]
        else:
            rules = [rule for other in self.tree.values() if other["kind"] == "acp"
                     and other["a"]["ri"] in node["a"].get("acpi", ())
                     for rule in other["a"]["pv"]["acr"]]
        return any(rule["acop"] & bit and any(re.fullmatch(o.replace("*", ".*"), origin)
                                              for o in rule["acor"]) for rule in rules)

    def kids(self, path, kind=None):
        prefix = path + "/" if path else ""
        return [(p, n) for p, n in self.tree.items()
                if p and p.startswith(prefix) and "/" not in p[len(prefix):]
                and (kind is None or n["kind"] == kind)]

    def view(self, path, node):
        attributes = dict(node["a"])
        if node["kind"] == "cnt":
            attributes["cni"] = len(self.kids(path, "cin")) - self.lost_counts
        return attributes

    def handle(self, method, target, headers, raw):
        target, _, query = target.partition("?")
        if not target.startswith(BASE):
            raise Reply(404, 4004, None)
        path = target[len(BASE):].strip("/")
        origin = headers.get("X-M2M-Origin", "")
        with self.lock:
            latest = path.endswith("/la")
            if latest:
                path = path[:-3]
            node = self.tree.get(path)
            if node is None:
                raise Reply(404, 4004, None)
            kind = None
            if method == "POST":
                match = re.search(r"ty=(\d+)", headers.get("Content-Type", ""))
                kind = KINDS[int(match.group(1))]
            open_registration = kind == "ae" and origin.startswith("C")
            # CIN and SUB without their own policy use the parent's.
            guard = node
            if node["kind"] in ("cin", "sub"):
                guard = self.tree[path.rsplit("/", 1)[0]]
            # OM2M asks only for RETRIEVE before it accepts a subscription.
            bit = BITS["GET"] if kind == "sub" else BITS[method]
            if not open_registration and not self.allowed(guard, origin, bit):
                raise Reply(403, 4103, None)
            if method == "GET":
                if latest:
                    cins = self.kids(path, "cin")
                    if not cins:
                        raise Reply(404, 4004, None)
                    path, node = cins[-1]
                attributes = self.view(path, node)
                if query == "rcn=4":
                    for child, item in self.kids(path):
                        attributes.setdefault("m2m:" + item["kind"], []).append(
                            self.view(child, item))
                    if self.truncate:
                        attributes["m2m:cin"] = attributes["m2m:cin"][:-1]
                return 200, 2000, {"m2m:" + node["kind"]: attributes}
            if method == "DELETE":
                for other in [p for p in self.tree if p == path or p.startswith(path + "/")]:
                    del self.tree[other]
                return 200, 2002, None
            if method == "PUT":
                if node["kind"] == "cin":
                    raise Reply(405, 4005, None)
                node["a"].update(json.loads(raw)["m2m:" + node["kind"]])
                if self.saved:
                    self.saved(self.tree)
                return 200, 2004, {"m2m:" + node["kind"]: node["a"]}
            return self.create(path, node, kind, origin, json.loads(raw)["m2m:" + kind])

    def create(self, path, parent, kind, origin, attributes):
        number = next(self.ids)
        attributes = dict(attributes, ri=f"/in-cse/{kind}-{number:06d}",
                          ct=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))
        name = attributes.setdefault("rn", f"{kind}_{number}")
        child = f"{path}/{name}" if path else name
        if child in self.tree:
            raise Reply(409, 4105, None)
        if kind == "ae":
            attributes["aei"] = origin
        if kind == "sub":
            if not self.enc_support:
                attributes.pop("enc", None)
            if not self.post(attributes["nu"][0], {"m2m:sgn": {"m2m:vrq": True}}):
                raise Reply(500, 5204, None)
        elif kind in ("ae", "cnt"):
            attributes["acpi"] = ["/in-cse/acp-0"] + attributes.get("acpi", [])
        self.tree[child] = {"kind": kind, "a": attributes}
        if kind == "cin":
            for old, _ in self.kids(path, "cin")[:-parent["a"].get("mni", 10)]:
                del self.tree[old]
            for sub_path, sub in self.kids(path, "sub"):
                event = {"m2m:sgn": {"m2m:nev": {"m2m:rep": {"m2m:cin": attributes}},
                                     "m2m:sur": sub_path}}
                threading.Thread(target=self.deliver, args=(sub_path, sub, event)).start()
        return 201, 2001, {"m2m:" + kind: attributes}

    def deliver(self, path, sub, event):
        ok = self.post(sub["a"]["nu"][0], event)
        with self.lock:
            key = sub["a"]["ri"]
            self.failures[key] = 0 if ok else self.failures.get(key, 0) + 1
            if self.failures[key] > 3:
                self.tree.pop(path, None)

    def post(self, url, body):
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json",
                                          "X-M2M-Origin": self.notify_origin})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=3) as response:
                return response.status == 200
        except OSError:
            return False


class Reply(Exception):
    pass
