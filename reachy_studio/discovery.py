"""Find Reachy Minis on the local network.

1. mDNS: the daemon announces ``_reachy-mini._tcp.local.`` (and answers as
   ``reachy-mini.local``).
2. Fallback subnet scan: probe port 8000 on every address of this computer's
   /24 networks for ``/api/daemon/status``. A robot that requires an access
   token answers 401 to an anonymous probe, which still identifies it.

Everything stays on the local network; nothing is sent anywhere else.
"""

from __future__ import annotations

import concurrent.futures as cf
import ipaddress
import json
import logging
import socket
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

log = logging.getLogger("studio.discovery")

SERVICE_TYPE = "_reachy-mini._tcp.local."
API_PORT = 8000
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass
class Found:
    host: str
    name: str
    api_port: int = API_PORT
    #: "open" (no token), "token" (requires a token), or "unknown"
    access: str = "unknown"
    version: str | None = None
    via: str = "mdns"

    def to_json(self) -> dict:
        return asdict(self)


def probe(host: str, port: int = API_PORT, timeout: float = 1.5) -> Found | None:
    """Is a Reachy Mini daemon listening at host:port?"""
    url = f"http://{host}:{port}/api/daemon/status"
    try:
        with _NO_PROXY.open(url, timeout=timeout) as r:
            data = json.loads(r.read().decode())
            if not isinstance(data, dict) or "state" not in data:
                return None
            name = data.get("robot_name") or data.get("hostname") or host
            return Found(host, str(name), port, "open", data.get("version"), "scan")
    except urllib.error.HTTPError as e:
        if e.code == 401 and "reachy" in (e.headers.get("WWW-Authenticate") or "").lower():
            return Found(host, host, port, "token", None, "scan")
        return None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def local_networks() -> list[ipaddress.IPv4Network]:
    """This computer's IPv4 /24 networks (private ranges only)."""
    addresses: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(info[4][0])
    except OSError:
        pass
    # The address used for outbound traffic (no packet is sent).
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            addresses.add(s.getsockname()[0])
    except OSError:
        pass
    nets = []
    for a in addresses:
        ip = ipaddress.IPv4Address(a)
        if ip.is_private and not ip.is_loopback and not ip.is_link_local:
            nets.append(ipaddress.IPv4Network(f"{a}/24", strict=False))
    return sorted(set(nets), key=str)


def scan_subnets(port: int = API_PORT, nets: list[ipaddress.IPv4Network] | None = None,
                 workers: int = 64) -> list[Found]:
    hosts = [str(h) for net in (nets if nets is not None else local_networks()) for h in net.hosts()]
    found: list[Found] = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(lambda h: probe(h, port, 0.8), hosts):
            if result:
                found.append(result)
    return found


def browse_mdns(seconds: float = 3.0) -> list[Found]:
    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    except ImportError:
        return []
    results: dict[str, Found] = {}

    class Listener(ServiceListener):
        def add_service(self, zc, type_, name):  # type: ignore[no-untyped-def]
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info:
                return
            addrs = info.parsed_addresses(version=None)  # type: ignore[arg-type]
            v4 = [a for a in addrs if ":" not in a]
            host = (v4 or addrs or [None])[0]
            if not host:
                return
            props = {k.decode(errors="replace"): (v or b"").decode(errors="replace")
                     for k, v in (info.properties or {}).items()}
            label = props.get("robot_name") or props.get("name") or name.split(".")[0]
            results[host] = Found(host, label, info.port or API_PORT, "unknown", props.get("version"), "mdns")

        def update_service(self, zc, type_, name):  # type: ignore[no-untyped-def]
            self.add_service(zc, type_, name)

        def remove_service(self, zc, type_, name):  # type: ignore[no-untyped-def]
            pass

    try:
        zc = Zeroconf()
    except OSError as e:
        log.info("mDNS unavailable: %s", e)
        return []
    try:
        ServiceBrowser(zc, SERVICE_TYPE, Listener())
        time.sleep(seconds)
    finally:
        zc.close()
    return list(results.values())


def discover(scan: bool = True, mdns_seconds: float = 3.0) -> list[Found]:
    """mDNS first; then (optionally) a subnet scan for robots mDNS missed."""
    found = {f.host: f for f in browse_mdns(mdns_seconds)}
    # Fill in access/version for mDNS hits.
    for host, f in list(found.items()):
        p = probe(host, f.api_port)
        if p:
            p.via = "mdns"
            if f.name and f.name != host:
                p.name = f.name
            found[host] = p
    if scan:
        for f in scan_subnets():
            found.setdefault(f.host, f)
    return sorted(found.values(), key=lambda f: (f.name, f.host))
