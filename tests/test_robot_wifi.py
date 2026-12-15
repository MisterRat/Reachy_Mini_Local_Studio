"""Wi-Fi status and power saving, against a scripted robot."""

from __future__ import annotations

import pytest

from reachy_studio import daemon_swap, robot_wifi


class ScriptedRobot:
    """Answers the nmcli commands like a Reachy Mini Wireless does."""

    def __init__(self, setting: str = "default", wifi: bool = True, mod_ok: bool = True) -> None:
        self.setting = setting
        self.wifi = wifi
        self.mod_ok = mod_ok
        self.commands: list[str] = []
        self.reconnects = 0

    def run(self, cmd: str, *, timeout: float = 120, check: bool = True, stream: bool = False):
        self.commands.append(cmd)
        if "con show --active" in cmd:
            lines = ["lo:loopback:lo"]
            if self.wifi:
                lines.insert(0, "My\\:Home:802-11-wireless:wlan0")
            return 0, "\n".join(lines) + "\n"
        if "-g 802-11-wireless.powersave" in cmd:
            return 0, self.setting + "\n"
        if "wifi.powersave" in cmd:
            return 1, ""
        if "dev wifi list" in cmd:
            return 0, " :My\\:Home:6:2437 MHz:100\n*:My\\:Home:4:2427 MHz:79\n"
        if "con mod" in cmd:
            if not self.mod_ok:
                return 1, "sudo: a password is required"
            self.setting = cmd.split()[-1]
            return 0, ""
        if "con up" in cmd:
            return 0, ""
        raise AssertionError(f"unexpected command: {cmd}")

    def reconnect(self) -> None:
        self.reconnects += 1


def test_status_default_means_on() -> None:
    st = robot_wifi.status(ScriptedRobot("default"))
    assert st == {"network": "My:Home", "device": "wlan0", "powerSave": True, "setting": "default",
                  "signal": 79, "channel": "4", "frequency": "2427 MHz"}
    assert "Power saving: on (the Wi-Fi driver's default)" in robot_wifi.describe(st)


def test_status_disabled() -> None:
    assert robot_wifi.status(ScriptedRobot("disable"))["powerSave"] is False


def test_no_wifi_is_a_clear_error() -> None:
    with pytest.raises(daemon_swap.SwapError, match="isn't connected to a Wi-Fi"):
        robot_wifi.status(ScriptedRobot(wifi=False))


@pytest.mark.parametrize("on,value", [(False, "disable"), (True, "enable")])
def test_set_power_save(on: bool, value: str) -> None:
    robot = ScriptedRobot("default")
    lines: list[str] = []
    st = robot_wifi.set_power_save(robot, on, lines.append, settle=0)
    assert st["powerSave"] is on and robot.setting == value
    mod = next(c for c in robot.commands if "con mod" in c)
    assert mod == f"sudo -n nmcli con mod My:Home 802-11-wireless.powersave {value}"
    up = next(c for c in robot.commands if "con up" in c)
    assert up.startswith("nohup ") and up.endswith("&")  # detached: it drops the SSH link
    assert robot.reconnects == 1
    assert any(f"now {'on' if on else 'off'}" in line for line in lines)


def test_refused_change() -> None:
    with pytest.raises(daemon_swap.SwapError, match="didn't accept"):
        robot_wifi.set_power_save(ScriptedRobot(mod_ok=False), False, lambda _: None, settle=0)
