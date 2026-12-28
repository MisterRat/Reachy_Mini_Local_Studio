"""Find Reachy Minis on the local network.

1. mDNS: the daemon announces ``_reachy-mini._tcp.local.`` (and answers as
   ``reachy-mini.local``).
2. Fallback subnet scan: probe port 8000 on every address of this computer's
   /24 networks for ``/api/daemon/status``. A robot that requires an access
   token answers 401 to an anonymous probe, which still identifies it.
3. The robot's own hotspot: a robot that can't get on its Wi-Fi turns on the
   network ``reachy-mini-ap``. Studio looks whether this computer is on it, and
   whether it is in range.

Everything stays on the local network; nothing is sent anywhere else.
"""

from __future__ import annotations

import concurrent.futures as cf
import ipaddress
import json
import logging
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

log = logging.getLogger("studio.discovery")

SERVICE_TYPE = "_reachy-mini._tcp.local."
API_PORT = 8000
#: The robot's own hotspot, the same on every Reachy Mini (set by its software, not a secret).
HOTSPOT_SSID = "reachy-mini-ap"
HOTSPOT_PASSWORD = "reachy-mini"  # noqa: S105 - printed in Pollen's manual
HOTSPOT_HOST = "10.42.0.1"  # the robot, on its hotspot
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
        return {**asdict(self), "hotspot": self.host == HOTSPOT_HOST}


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


def on_hotspot_network() -> bool:
    """Whether this computer has an address on the network a robot's hotspot uses."""
    return any(ipaddress.IPv4Address(HOTSPOT_HOST) in net for net in local_networks())


def probe_hotspot() -> Found | None:
    """The robot whose hotspot this computer is on, if it is on one. Quick; asks nobody else."""
    return probe(HOTSPOT_HOST) if on_hotspot_network() else None


def hotspot_in_range() -> bool | None:
    """Whether this computer's Wi-Fi sees a robot's hotspot. None: it can't tell.

    It can't without Wi-Fi, on a Mac, or when Windows doesn't let desktop apps see
    Wi-Fi networks (Settings, Privacy, Location). Only reads the list of networks.
    """
    if sys.platform == "win32":
        cmd = ["netsh", "wlan", "show", "networks"]
    elif sys.platform.startswith("linux"):
        cmd = ["nmcli", "-t", "-f", "SSID", "dev", "wifi", "list"]
    else:
        return None
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=15, stdin=subprocess.DEVNULL,  # noqa: S603
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    lines = p.stdout.decode(errors="replace").splitlines()
    # Windows: "SSID 1 : name", with the words around it in the computer's language.
    names = [line.rpartition(" : ")[2].strip() if sys.platform == "win32" else line.strip() for line in lines]
    if p.returncode != 0 or not any(names):
        return None
    return HOTSPOT_SSID in names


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
