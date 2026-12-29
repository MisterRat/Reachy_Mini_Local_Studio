"""The robot's Wi-Fi: what it is connected to, and Wi-Fi power saving.

Power saving lets the Wi-Fi chip nap between packets. On the Raspberry Pi in a
Reachy Mini Wireless that often shows up as lag, dropped video and stalled
copies (backups), so Studio lets you turn it off (and back on).

The setting is kept per Wi-Fi network by NetworkManager
(``802-11-wireless.powersave``), so it survives restarts. Changing it needs the
robot to reconnect to the network, which drops Wi-Fi for a few seconds: the
reconnect runs detached on the robot and Studio signs in again afterwards.
"""

from __future__ import annotations

import shlex
import time
from typing import Any, Callable

from reachy_studio import daemon_swap

# NetworkManager's values: "default" and "ignore" leave it to the Wi-Fi driver,
# which turns power saving on for the Pi's chip.
NM_VALUES = {"default", "ignore", "disable", "enable"}
HOTSPOT = "Hotspot"  # the robot's name for its own hotspot
HOTSPOT_SSID = "reachy-mini-ap"
NMCLI = "sudo -n nmcli"  # pollen may run nmcli as root without a password


def _active_wifi(robot: Any) -> tuple[str, str]:
    """(connection name, device) of the Wi-Fi network the robot is using."""
    _, out = robot.run("nmcli -t -f NAME,TYPE,DEVICE con show --active", check=False)
    for line in out.splitlines():
        # Terse output escapes ':' inside names as '\:'.
        parts = line.replace("\\:", "\0").split(":")
        if len(parts) >= 3 and parts[1] == "802-11-wireless" and parts[2]:
            return parts[0].replace("\0", ":"), parts[2]
    raise daemon_swap.SwapError("The robot isn't connected to a Wi-Fi network right now "
                                "(it may be on Ethernet or in hotspot mode).")


def _powersave_setting(robot: Any, name: str) -> str:
    _, out = robot.run(f"nmcli -g 802-11-wireless.powersave con show {shlex.quote(name)}", check=False)
    value = out.strip().split()[0].lower() if out.strip() else "default"
    return value if value in NM_VALUES else "default"


def _global_default(robot: Any) -> str | None:
    """A wifi.powersave set for every network in NetworkManager's config, if any."""
    _, out = robot.run("cat /etc/NetworkManager/conf.d/*.conf /usr/lib/NetworkManager/conf.d/*.conf "
                       "2>/dev/null | grep -E '^\\s*wifi.powersave\\s*=' | tail -1", check=False)
    value = out.strip().split("=")[-1].strip() if out.strip() else ""
    return {"2": "disable", "3": "enable"}.get(value)


def _driver_power_save(robot: Any) -> bool | None:
    """What the Wi-Fi driver last applied (its kernel log line), or None if not logged."""
    _, out = robot.run("dmesg 2>/dev/null | grep -o 'set_power_mgmt: power save [a-z]*' | tail -1", check=False)
    out = out.strip()
    if out.endswith("enabled"):
        return True
    if out.endswith("disabled"):
        return False
    return None


def _split(line: str) -> list[str]:
    """Fields of a terse nmcli line (':' inside values is escaped as '\\:')."""
    return [p.replace("\0", ":") for p in line.replace("\\:", "\0").split(":")]


def networks(robot: Any, rescan: bool = False) -> list[dict[str, Any]]:
    """Networks the robot can see, strongest first, one entry per name and band."""
    ask = "-t -f IN-USE,SSID,CHAN,FREQ,SIGNAL,SECURITY dev wifi list --rescan"
    code, out = -1, ""
    if rescan:  # as root: for others NetworkManager skips the scan, without an error, and lists what it had
        code, out = robot.run(f"{NMCLI} {ask} yes", check=False, timeout=60)
    if code != 0:
        _, out = robot.run(f"nmcli {ask} no", check=False, timeout=60)
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for line in out.splitlines():
        parts = _split(line)
        if len(parts) < 6 or not parts[1] or parts[1] == HOTSPOT_SSID:
            continue  # hidden networks have no name; the robot's own hotspot is no network to join
        try:
            signal = int(parts[4])
        except ValueError:
            continue
        mhz = int("".join(c for c in parts[3] if c.isdigit()) or 0)
        band = "5 GHz" if mhz >= 5000 else "2.4 GHz"
        net = {"ssid": parts[1], "channel": parts[2], "band": band, "signal": signal,
               "security": parts[5] or "open", "inUse": parts[0] == "*"}
        key = (parts[1], band)
        old = best.get(key)
        if old is None or net["inUse"] or (signal > old["signal"] and not old["inUse"]):
            if old is not None and old["inUse"]:
                net["inUse"] = True
            best[key] = net
    return sorted(best.values(), key=lambda n: (not n["inUse"], -n["signal"]))


def status(robot: Any) -> dict[str, Any]:
    """The Wi-Fi network, signal and whether power saving is on (as the driver applied it)."""
    name, device = _active_wifi(robot)
    setting = _powersave_setting(robot, name)
    effective = setting if setting in ("enable", "disable") else (_global_default(robot) or "enable")
    driver = _driver_power_save(robot)
    _, out = robot.run("nmcli -t -f IN-USE,SSID,CHAN,FREQ,SIGNAL dev wifi list --rescan no", check=False)
    signal = channel = freq = None
    for line in out.splitlines():
        parts = _split(line)
        if len(parts) >= 5 and parts[0] == "*":
            channel, freq = parts[2], parts[3]
            try:
                signal = int(parts[4])
            except ValueError:
                signal = None
    return {"network": name, "device": device, "hotspot": name == HOTSPOT,
            "powerSave": driver if driver is not None else effective == "enable",
            "setting": setting, "driver": driver, "signal": signal, "channel": channel, "frequency": freq}


def describe(st: dict[str, Any]) -> str:
    if st.get("hotspot"):
        return "Wi-Fi: the robot is on its own hotspot, not on a Wi-Fi network."
    where = f"{st['network']}"
    if st.get("signal") is not None:
        where += f", signal {st['signal']}%"
    if st.get("channel"):
        where += f", channel {st['channel']} ({st['frequency']})"
    ps = "on" if st["powerSave"] else "off"
    if st["setting"] in ("default", "ignore"):
        ps += " (the Wi-Fi driver's default)"
    return f"Wi-Fi: {where}. Power saving: {ps}."


def set_power_save(robot: Any, on: bool, emit: Callable[[str], None], *,
                   wait: float = 20, settle: float = 5) -> dict[str, Any]:
    """Turn Wi-Fi power saving on or off for the robot's current network.

    The robot reconnects to its network to apply it (Wi-Fi drops for a few
    seconds); Studio then signs in again and checks the new setting.
    """
    name, device = _active_wifi(robot)
    if name == HOTSPOT:
        raise daemon_swap.SwapError("The robot is on its own hotspot. Move it to your Wi-Fi first.")
    value = "enable" if on else "disable"
    before = _powersave_setting(robot, name)
    emit(f"Network {name}: power saving setting was '{before}', setting it to '{value}' …")
    code, out = robot.run(f"{NMCLI} con mod {shlex.quote(name)} 802-11-wireless.powersave {value}",
                          check=False)
    if code != 0:
        raise daemon_swap.SwapError("The robot didn't accept the change (nmcli as root without a "
                                    f"password isn't allowed for this user?):\n{out.strip()[-500:]}")
    emit("Reconnecting the robot to its Wi-Fi to apply it (a few seconds without Wi-Fi) …")
    # Detached: the reconnect drops this very SSH connection.
    up = f"sleep 1; {NMCLI} con up {shlex.quote(name)} ifname {shlex.quote(device)}"
    robot.run(f"nohup sh -c {shlex.quote(up)} >/dev/null 2>&1 &", check=False)
    time.sleep(settle)
    deadline = time.monotonic() + wait * 3
    while True:
        try:
            robot.reconnect()
            break
        except Exception as e:  # noqa: BLE001 - still reconnecting
            if time.monotonic() > deadline:
                raise daemon_swap.SwapError(
                    "The robot hasn't come back on the network yet. It should reconnect by itself; "
                    f"give it a minute and press Check Wi-Fi. ({e})") from e
            time.sleep(3)
    st = status(robot)
    emit(describe(st))
    if st["powerSave"] == on:
        emit(f"Wi-Fi power saving is now {'on' if on else 'off'} (kept after restarts).")
    else:
        emit("The setting is saved, but the robot still reports the old state: restart the robot "
             "to be sure it applies.")
    return st


# ------------------------------------------------------------------ change network

HOTSPOT_WAIT_S = 300.0  # from its hotspot: someone has to change this computer's Wi-Fi too
RESULT_FILE = ".studio-wifi-result.json"  # in the robot user's home
NEW_PRIORITY = 10  # above the old network's, so the robot prefers the new one

# Runs on the robot (system python3), detached: switching networks drops this SSH
# link. Reads {"ssid", "password", "old", "keyMgmt", "home"} on stdin; never logs the
# password; writes the outcome (no password) to RESULT_FILE.
_SWITCH = r"""
import json, os, subprocess, sys, time
req = json.load(sys.stdin)
result_path = os.path.join(req["home"], req["result"])
try:
    os.remove(result_path)
except OSError:
    pass
if os.fork():
    print("started"); sys.stdout.flush(); os._exit(0)
os.setsid()
if os.fork():
    os._exit(0)
devnull = os.open(os.devnull, os.O_RDWR)
for fd in (0, 1, 2):
    os.dup2(devnull, fd)

def nm(*args, timeout=60):
    p = subprocess.run(["sudo", "-n", "nmcli", *args], capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()

def online():
    gw = subprocess.run("ip route | awk '/^default/{print $3; exit}'", shell=True,
                        capture_output=True, text=True).stdout.strip()
    if not gw:
        return False
    return subprocess.run(["ping", "-c", "3", "-W", "2", gw], capture_output=True).returncode == 0

out = {"ssid": req["ssid"], "old": req["old"], "ok": False, "steps": []}
name = "studio-" + req["ssid"]
time.sleep(1)
nm("con", "delete", name)
args = ["con", "add", "type", "wifi", "ifname", "wlan0", "con-name", name, "ssid", req["ssid"],
        "connection.autoconnect-priority", str(req["priority"]), "802-11-wireless.powersave", "2"]
if req.get("password"):
    args += ["wifi-sec.key-mgmt", req["keyMgmt"], "wifi-sec.psk", req["password"]]
code, msg = nm(*args)
out["steps"].append(f"add: {code} {msg[:200]}")
if code == 0:
    code, msg = nm("--wait", "45", "con", "up", name, "ifname", "wlan0", timeout=90)
    out["steps"].append(f"up: {code} {msg[:300]}")
    if code == 0:
        time.sleep(3)
        out["ok"] = online()
        if not out["ok"]:
            out["steps"].append("connected but the router doesn't answer")
if not out["ok"]:
    # Back to the network that worked; don't let the new one take over later.
    nm("con", "mod", name, "connection.autoconnect", "no")
    if req["old"]:
        code, msg = nm("--wait", "45", "con", "up", req["old"], "ifname", "wlan0", timeout=90)
        out["steps"].append(f"back to {req['old']}: {code} {msg[:200]}")
        out["back"] = code == 0
ip = subprocess.run("ip -4 -o addr show wlan0 | awk '{print $4}' | cut -d/ -f1 | head -1",
                    shell=True, capture_output=True, text=True).stdout.strip()
out["ip"] = ip
out["active"] = nm("-t", "-f", "NAME,DEVICE", "con", "show", "--active")[1]
with open(result_path, "w") as f:
    json.dump(out, f)
"""


def key_mgmt(security: str) -> str:
    """NetworkManager's key management for a scan's SECURITY field."""
    sec = security.upper()
    if "WPA3" in sec and "WPA2" not in sec and "WPA1" not in sec:
        return "sae"
    return "wpa-psk"


def switch_network(robot: Any, ssid: str, password: str, emit: Callable[[str], None],
                   find_robot: Callable[[str | None], Any], *, wait: float = 120,
                   settle: float = 15) -> dict[str, Any]:
    """Move the robot to Wi-Fi network *ssid*; it goes back to its current one if that fails.

    *find_robot(ip_hint)* signs in to the robot again wherever it is now and returns
    the new Robot (raising while it can't be found yet).
    """
    import io
    import json

    ssid = ssid.strip()
    if not ssid:
        raise daemon_swap.SwapError("Choose a network.")
    old, _device = _active_wifi(robot)
    seen = {n["ssid"]: n for n in networks(robot)}
    from_hotspot = old == HOTSPOT
    if ssid not in seen and not from_hotspot:  # the robot forgets networks it hasn't looked for in a while
        seen = {n["ssid"]: n for n in networks(robot, rescan=True)}
    if from_hotspot and ssid not in seen:
        # While it is a hotspot itself, the robot often sees no other network: try what was typed.
        seen[ssid] = {"ssid": ssid, "band": "", "signal": None, "security": "WPA2" if password else "open"}
    if ssid not in seen:
        raise daemon_swap.SwapError(f"The robot can't see a network called '{ssid}'. Press "
                                    "'Look for networks' and pick one from the list.")
    secured = seen[ssid]["security"] not in ("", "open", "--")
    if secured and len(password) < 8:
        raise daemon_swap.SwapError("This network needs its password (8 characters or more).")
    if ssid == old:
        raise daemon_swap.SwapError(f"The robot is already on {ssid}.")
    req = {"ssid": ssid, "password": password if secured else "", "old": old,
           "keyMgmt": key_mgmt(seen[ssid]["security"]), "priority": NEW_PRIORITY,
           "home": robot.home(), "result": RESULT_FILE}
    old_name = "its own hotspot" if from_hotspot else old
    details = f" ({seen[ssid]['band']}, signal {seen[ssid]['signal']}%)" if seen[ssid]["band"] else ""
    emit(f"Moving the robot from {old_name} to {ssid}{details}. "
         f"If {ssid} doesn't work, it goes back to {old_name} by itself.")
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"python3 -c {shlex.quote(_SWITCH)}", buf, stdin_text=json.dumps(req), timeout=60)
    if code != 0 or b"started" not in buf.getvalue():
        raise daemon_swap.SwapError(f"Couldn't start the change on the robot: {err[-300:]}")
    emit("The robot is changing networks (it drops off for up to a minute) …")
    if from_hotspot:
        wait = max(wait, HOTSPOT_WAIT_S)
        emit(f"Its hotspot goes off now. Put this computer back on {ssid}, and Studio finds the robot there. "
             f"If {HOTSPOT_SSID} comes back instead, the password was wrong: join it again.")
    time.sleep(settle)
    deadline = time.monotonic() + wait
    new_robot = None
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            new_robot = find_robot(None)
            _, out = new_robot.run(f"cat {shlex.quote(robot.home() + '/' + RESULT_FILE)} 2>/dev/null", check=False)
            if out.strip().startswith("{"):
                break
        except Exception as e:  # noqa: BLE001 - still switching
            last = e
        time.sleep(5)
    else:
        raise daemon_swap.SwapError(
            "Studio can't find the robot yet. It goes back to its old network by itself if the new one "
            f"failed; give it a minute and press Check again. ({last})")
    result = json.loads(out.strip().splitlines()[-1])
    if result.get("ok"):
        emit(f"The robot is on {ssid} now (address {result.get('ip')}). "
             + ("If it ever loses it, its hotspot comes back." if from_hotspot
                else f"{old} stays saved as a fallback."))
    elif result.get("back"):
        emit(f"{ssid} didn't work, so the robot went back to {old_name}. Details: " + "; ".join(result["steps"][-2:]))
    else:
        emit("The change didn't work. Details: " + "; ".join(result.get("steps", [])[-3:]))
    result["robot"] = new_robot
    return result


def where_back(result: dict[str, Any]) -> str:
    """The network a failed change went back to, in words."""
    if result.get("old") == HOTSPOT:
        return f"its own hotspot ({HOTSPOT_SSID}): join that again to try once more"
    return str(result.get("old"))
