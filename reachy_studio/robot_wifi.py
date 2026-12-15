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


def status(robot: Any) -> dict[str, Any]:
    """The Wi-Fi network, signal and whether power saving is on."""
    name, device = _active_wifi(robot)
    setting = _powersave_setting(robot, name)
    effective = setting if setting in ("enable", "disable") else (_global_default(robot) or "enable")
    _, out = robot.run("nmcli -t -f IN-USE,SSID,CHAN,FREQ,SIGNAL dev wifi list --rescan no", check=False)
    signal = channel = freq = None
    for line in out.splitlines():
        parts = line.replace("\\:", "\0").split(":")
        if len(parts) >= 5 and parts[0] == "*":
            channel, freq = parts[2], parts[3]
            try:
                signal = int(parts[4])
            except ValueError:
                signal = None
    return {"network": name, "device": device, "powerSave": effective == "enable",
            "setting": setting, "signal": signal, "channel": channel, "frequency": freq}


def describe(st: dict[str, Any]) -> str:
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
