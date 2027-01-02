"""Provisioning of the project resource tree (CONTRACT §2 and §8). Administrator only."""
import json
from pathlib import Path
from string import Template
from typing import Dict, List, Optional

from om2m.client import (CONTAINERS, CONTROLLER_CONTAINERS, DEVICE_CONTAINERS, OM2MClient,
                         OM2MError, TY_ACP, TY_AE, TY_CNT, children, unwrap)
from om2m.settings import ROOT, ConfigError, Identity

ACP_DIR = ROOT / "config" / "acp"
SUBSCRIPTIONS = {
    "telemetry": ("sub_controller", "controller_url", "/notify/telemetry"),
    "commands": ("sub_device", "device_url", "/notify/commands"),
    "acknowledgements": ("sub_ack", "controller_url", "/notify/ack"),
}
MODES = ("notification", "polling")
# OM2M attaches this built-in policy to every resource, whatever acpi requests.
BUILTIN_ACP = "acp_admin"


class ProvisionError(Exception):
    """An existing resource differs from the project definition; nothing was overwritten."""


class AdminClient(OM2MClient):
    """Adds the management operations that runtime roles must not have."""

    def create(self, parent: str, resource_type: int, body: dict) -> dict:
        return self._call("create", "POST", self._check_path(parent), self._deadline(),
                          resource_type=resource_type, body=body)[0]

    def update(self, path: str, body: dict) -> dict:
        return self._call("update", "PUT", self._check_path(path), self._deadline(), body=body)[0]

    def delete(self, path: str) -> None:
        if not path:
            raise ValueError("refusing to delete CSEBase")
        self._call("delete", "DELETE", self._check_path(path), self._deadline())

    def find(self, path: str) -> Optional[dict]:
        try:
            return self.get_resource(path)
        except OM2MError as exc:
            if exc.http_status == 404:
                return None
            raise

    def tree(self, path: str) -> dict:
        """Return a resource with its direct children embedded."""
        return self._call("tree", "GET", self._check_path(path), self._deadline(),
                          query="rcn=4")[0]


def acp_name(container: str) -> str:
    return "Network_ACP_" + container


def load_acp(container: str, identities: Dict[str, Identity], directory: Path = ACP_DIR) -> dict:
    """Render a policy template. Identities are validated literals, so JSON stays intact."""
    text = (directory / f"{container}.json").read_text(encoding="utf-8")
    return json.loads(Template(text).substitute(
        {role: identity.originator for role, identity in identities.items()}))


def policy_map(privileges) -> Dict[str, int]:
    """Normalise pv/pvs to {originator: combined operation mask}."""
    result: Dict[str, int] = {}
    rules = (privileges or {}).get("acr", [])
    for rule in [rules] if isinstance(rules, dict) else rules:
        origins = rule.get("acor", [])
        for origin in origins.split() if isinstance(origins, str) else origins:
            result[origin] = result.get(origin, 0) | int(rule.get("acop", 0))
    return result


def _as_list(value) -> list:
    return [] if value is None else value if isinstance(value, list) else [value]


class Provisioner:
    def __init__(self, settings: dict, identities: Dict[str, Identity], limits: dict,
                 timeout_s: float = 5.0):
        self.settings, self.identities, self.limits = settings, identities, limits
        self._timeout_s = timeout_s
        self.admin = self.client("ADMIN")
        self.aes = {"DEVICE": settings["device_ae_name"],
                    "CONTROLLER": settings["controller_ae_name"]}
        if any(self.ae_id(role) in {i.originator for i in identities.values()} for role in self.aes):
            raise ConfigError("a role originator must not equal a public AE-ID")

    def ae_id(self, role: str) -> str:
        """The AE-ID that an AE is registered under. It is public and holds no permission.

        Every reader sees it as the parent (pi) of the AE's containers. OM2M accepts any
        originator that an ACP lists, so the originator that a role really uses stays separate.
        """
        return "C" + self.aes[role]

    def client(self, role: str) -> AdminClient:
        identity = self.identities[role]
        return AdminClient(base_url=self.settings["cse_base_url"], originator=identity.originator,
                           auth=identity.auth, timeout_s=self._timeout_s,
                           device_ae_name=self.settings["device_ae_name"],
                           controller_ae_name=self.settings["controller_ae_name"])

    def path(self, container: str) -> str:
        role = "DEVICE" if container in DEVICE_CONTAINERS else "CONTROLLER"
        return f"{self.aes[role]}/{container}"

    # Resource tree --------------------------------------------------------

    def initialize(self) -> List[str]:
        """Create missing resources, reuse matching ones, and stop on any difference."""
        log = []
        # Report every conflict before anything is created.
        self.check_existing()
        acp_ids = {}
        for container in CONTAINERS:
            name = acp_name(container)
            if self.admin.find(name) is None:
                self.admin.create("", TY_ACP, load_acp(container, self.identities))
                log.append(f"created {name}")
            else:
                log.append(f"reused {name}")
            acp_ids[container] = unwrap(self.admin.get_resource(name), "acp")["ri"]
        for role, name in self.aes.items():
            if self.admin.find(name) is None:
                # OM2M takes a C-prefixed originator of the registration as the AE-ID.
                AdminClient(base_url=self.settings["cse_base_url"], originator=self.ae_id(role),
                            auth=self.identities[role].auth, timeout_s=self._timeout_s,
                            device_ae_name=self.settings["device_ae_name"],
                            controller_ae_name=self.settings["controller_ae_name"]).create(
                    "", TY_AE, {"m2m:ae": {"rn": name, "api": self.app_id(role), "rr": True}})
                log.append(f"created {name}")
            else:
                log.append(f"reused {name}")
        for container in CONTAINERS:
            path = self.path(container)
            if self.admin.find(path) is None:
                self.admin.create(path.rsplit("/", 1)[0], TY_CNT, {"m2m:cnt": {
                    "rn": container, "acpi": [acp_ids[container]], **self.retention(container)}})
                log.append(f"created {path}")
            else:
                log.append(f"reused {path}")
        problems = self.check_existing(require_all=True)
        if problems:
            raise ProvisionError("; ".join(problems))
        return log

    @staticmethod
    def app_id(role: str) -> str:
        return "N_network_failover_" + role.lower()

    def retention(self, container: str) -> dict:
        return {"mni": self.settings["mni"][container], "mbs": self.limits["mbs"][container],
                "mia": self.limits["mia"]}

    def check_existing(self, *, require_all: bool = False) -> List[str]:
        """Compare existing resources with the definition.

        Without ``require_all`` differences raise and absences are ignored.
        """
        problems = []
        acp_ids = {}
        builtin = self.admin.find(BUILTIN_ACP)
        builtin_id = unwrap(builtin, "acp")["ri"] if builtin else None

        def fetch(path, kind):
            document = self.admin.find(path)
            if document is None:
                if require_all:
                    problems.append(f"{path} is missing")
                return None
            try:
                return unwrap(document, kind)
            except ValueError:
                problems.append(f"{path} is not an {kind} resource")
                return None

        for container in CONTAINERS:
            name = acp_name(container)
            acp = fetch(name, "acp")
            if acp is not None:
                acp_ids[container] = acp.get("ri")
                wanted = load_acp(container, self.identities)["m2m:acp"]
                for key in ("pv", "pvs"):
                    if policy_map(acp.get(key)) != policy_map(wanted[key]):
                        problems.append(f"{name}.{key} differs from the template")
        for role, name in self.aes.items():
            ae = fetch(name, "ae")
            if ae is not None:
                if ae.get("aei") != self.ae_id(role):
                    problems.append(f"{name} belongs to a different AE-ID")
                if ae.get("api") != self.app_id(role):
                    problems.append(f"{name} was not created by this project")
        for container in CONTAINERS:
            path = self.path(container)
            cnt = fetch(path, "cnt")
            if cnt is None:
                continue
            for key, value in self.retention(container).items():
                try:
                    same = int(cnt.get(key)) == value
                except (TypeError, ValueError):
                    same = False
                if not same:
                    problems.append(f"{path}.{key} is {cnt.get(key)!r}, expected {value}")
            attached = set(_as_list(cnt.get("acpi"))) - {builtin_id}
            if attached != {acp_ids.get(container)}:
                problems.append(f"{path} does not reference only {acp_name(container)}")
        if problems and not require_all:
            raise ProvisionError("; ".join(problems))
        return problems

    # Built-in policy ----------------------------------------------------------

    def builtin_extras(self) -> List[str]:
        """Originators besides the administrator that the built-in policy admits."""
        found = self.admin.find(BUILTIN_ACP)
        if found is None:
            # While OM2M is still starting every path is a 404; that is not a missing policy.
            self.admin.get_resource("")
            return []
        acp = unwrap(found, "acp")
        return sorted((set(policy_map(acp.get("pv"))) | set(policy_map(acp.get("pvs"))))
                      - {self.identities["ADMIN"].originator})

    def harden_builtin(self) -> List[str]:
        """Restrict the built-in policy to the administrator. Dedicated CSE only.

        By default it gives the CSE-ID, a public constant, full access to every resource.
        """
        if not self.builtin_extras():
            return [f"reused {BUILTIN_ACP}"]
        rule = {"acr": [{"acor": [self.identities["ADMIN"].originator], "acop": 63}]}
        self.admin.update(BUILTIN_ACP, {"m2m:acp": {"pv": rule}})
        if self.builtin_extras():
            raise ProvisionError(f"{BUILTIN_ACP} still admits other originators")
        return [f"restricted {BUILTIN_ACP} to the administrator"]

    # Subscriptions ----------------------------------------------------------

    def subscribe(self, mode: str, capabilities: Optional[dict] = None) -> List[str]:
        """Recreate the project subscriptions so every start repeats verification.

        Recreating also clears OM2M's failed-notification count, which otherwise
        deletes a subscription after a few failures.
        """
        if mode not in MODES:
            raise ValueError("unknown acquisition mode")
        capabilities = capabilities or {}
        options = {}
        if capabilities.get("enc"):
            options["enc"] = self.limits["enc"]
        if capabilities.get("exc"):
            options["exc"] = self.limits["exc"]
        log = []
        for container, (name, _, _) in SUBSCRIPTIONS.items():
            path = f"{self.path(container)}/{name}"
            found = self.admin.find(path)
            if found is not None:
                try:
                    targets = _as_list(unwrap(found, "sub").get("nu"))
                except ValueError:
                    targets = None
                if targets != [self.callback(container)]:
                    raise ProvisionError(f"{path} exists with a different target")
                self.admin.delete(path)
            if container == "telemetry" and mode == "polling":
                log.append(f"omitted {path}")
                continue
            self.admin.create_subscription(container, name, self.callback(container), **options)
            log.append(f"subscribed {path}")
        problems = self.check_subscriptions(mode)
        if problems:
            raise ProvisionError("; ".join(problems))
        return log

    def callback(self, container: str) -> str:
        _, origin, route = SUBSCRIPTIONS[container]
        return self.settings[origin] + route

    def check_subscriptions(self, mode: str) -> List[str]:
        """Verify the exact set of subscriptions, including the absence of foreign ones."""
        problems = []
        for container in CONTAINERS:
            path = self.path(container)
            found = {}
            for sub in children(unwrap(self.admin.tree(path), "cnt"), "sub"):
                found[sub.get("rn")] = _as_list(sub.get("nu"))
            wanted = {}
            if container in SUBSCRIPTIONS and not (container == "telemetry" and mode == "polling"):
                wanted[SUBSCRIPTIONS[container][0]] = [self.callback(container)]
            for name in sorted(set(found) - set(wanted), key=str):
                problems.append(f"{path} has unexpected subscription {name}")
            for name, target in wanted.items():
                if found.get(name) != target:
                    problems.append(f"{path}/{name} is missing or has a different target")
        return problems

    # Removal ------------------------------------------------------------------

    def cleanup(self) -> List[str]:
        """Delete the project tree after confirming that it belongs to this project."""
        self.check_existing()
        removed = []
        for path in [*self.aes.values(), *(acp_name(c) for c in CONTAINERS)]:
            if self.admin.find(path) is not None:
                self.admin.delete(path)
                removed.append(f"deleted {path}")
        return removed
