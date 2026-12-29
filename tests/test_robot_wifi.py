"""Wi-Fi status and power saving, against a scripted robot."""

from __future__ import annotations

import json

import pytest

from reachy_studio import daemon_swap, robot_wifi


class ScriptedRobot:
    """Answers the nmcli commands like a Reachy Mini Wireless does."""

    def __init__(self, setting: str = "default", wifi: bool = True, mod_ok: bool = True,
                 driver: str = "") -> None:
        self.setting = setting
        self.driver = driver  # the kernel log's last "power save enabled/disabled"
        self.wifi = wifi
        self.mod_ok = mod_ok
        self.network = "My\\:Home"
        self.commands: list[str] = []
        self.reconnects = 0

    def run(self, cmd: str, *, timeout: float = 120, check: bool = True, stream: bool = False):
        self.commands.append(cmd)
        if "con show --active" in cmd:
            lines = ["lo:loopback:lo"]
            if self.wifi:
                lines.insert(0, f"{self.network}:802-11-wireless:wlan0")
            return 0, "\n".join(lines) + "\n"
        if "-g 802-11-wireless.powersave" in cmd:
            return 0, self.setting + "\n"
        if "wifi.powersave" in cmd:
            return 1, ""
        if "dmesg" in cmd:
            return 0, (f"set_power_mgmt: power save {self.driver}\n" if self.driver else "")
        if "dev wifi list" in cmd and "SECURITY" in cmd:
            return 0, (" :My\\:Home:6:2437 MHz:100:WPA2\n*:My\\:Home:4:2427 MHz:79:WPA2\n"
                       " :Fast:40:5200 MHz:100:WPA3\n :::40:5200 MHz:90:WPA2\n :Cafe:1:2412 MHz:40:\n")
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
    assert st == {"network": "My:Home", "device": "wlan0", "hotspot": False, "powerSave": True, "setting": "default",
                  "driver": None, "signal": 79, "channel": "4", "frequency": "2427 MHz"}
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


def test_status_believes_the_driver() -> None:
    # The setting says "default" (on), but the driver applied "disabled": show off.
    st = robot_wifi.status(ScriptedRobot("default", driver="disabled"))
    assert st["powerSave"] is False and st["driver"] is False


def test_networks_one_per_name_and_band() -> None:
    nets = robot_wifi.networks(ScriptedRobot())
    assert nets[0] == {"ssid": "My:Home", "channel": "4", "band": "2.4 GHz", "signal": 79,
                       "security": "WPA2", "inUse": True}
    assert [n["ssid"] for n in nets] == ["My:Home", "Fast", "Cafe"]  # hidden one left out
    assert robot_wifi.key_mgmt("WPA3") == "sae" and robot_wifi.key_mgmt("WPA2 WPA3") == "wpa-psk"


def test_switch_network_refuses_bad_input() -> None:
    robot = ScriptedRobot()
    robot.home = lambda: "/home/pollen"  # type: ignore[attr-defined]
    with pytest.raises(daemon_swap.SwapError, match="can't see"):
        robot_wifi.switch_network(robot, "Nowhere", "password1", lambda _: None, lambda _: None)
    with pytest.raises(daemon_swap.SwapError, match="password"):
        robot_wifi.switch_network(robot, "Fast", "short", lambda _: None, lambda _: None)
    with pytest.raises(daemon_swap.SwapError, match="already on"):
        robot_wifi.switch_network(robot, "My:Home", "password1", lambda _: None, lambda _: None)


@pytest.mark.skipif(not __import__("sys").platform.startswith("linux"), reason="runs the robot-side script")
@pytest.mark.parametrize("fail", [False, True])
def test_switch_script_goes_back_when_the_new_network_fails(tmp_path, fail) -> None:
    """The detached script on the robot, with stand-ins for sudo, nmcli, ip and ping."""
    import json
    import os
    import subprocess
    import time

    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls = tmp_path / "nmcli.log"
    scripts = {
        "sudo": '#!/bin/sh\n[ "$1" = "-n" ] && shift\nexec "$@"\n',
        "nmcli": (f'#!/bin/sh\necho "$*" >> {calls}\n'
                  f'case "$*" in *"con up studio-"*) [ "{int(fail)}" = 1 ] '
                  '&& { echo "Secrets were required"; exit 4; };; esac\n'
                  'echo ok\n'),
        "ping": "#!/bin/sh\nexit 0\n",
        "ip": ('#!/bin/sh\ncase "$*" in route*) echo "default via 192.0.2.1 dev wlan0";;'
               ' *) echo "3: wlan0    inet 192.0.2.77/24 brd x";; esac\n'),
    }
    for name, body in scripts.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    req = {"ssid": "Fast", "password": "secret-pass", "old": "Old-Net", "keyMgmt": "wpa-psk",
           "priority": 10, "home": str(tmp_path), "result": "result.json"}
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}
    p = subprocess.run(["python3", "-c", robot_wifi._SWITCH], input=json.dumps(req), text=True,
                       capture_output=True, env=env, timeout=30)
    assert "started" in p.stdout
    result_file = tmp_path / "result.json"
    for _ in range(200):
        if result_file.exists() and result_file.stat().st_size:
            break
        time.sleep(0.05)
    result = json.loads(result_file.read_text())
    log = calls.read_text()
    assert "wifi-sec.psk secret-pass" in log and "secret-pass" not in result_file.read_text()
    assert "802-11-wireless.powersave 2" in log and "connection.autoconnect-priority 10" in log
    if fail:
        assert result["ok"] is False and result["back"] is True
        assert "con up Old-Net ifname wlan0" in log and "connection.autoconnect no" in log
    else:
        assert result["ok"] is True and result["ip"] == "192.0.2.77"
        assert "con up Old-Net" not in log


# ------------------------------------------------------------------ on its own hotspot


class HotspotRobot(ScriptedRobot):
    """On its own hotspot: it sees no network but its own."""

    def __init__(self, ok: bool = True) -> None:
        super().__init__()
        self.network, self.ok, self.sent = "Hotspot", ok, {}

    def run(self, cmd: str, **kw):
        if "dev wifi list" in cmd and "SECURITY" in cmd:
            return 0, "*:reachy-mini-ap:6:2437 MHz:0:WPA2\n"
        if robot_wifi.RESULT_FILE in cmd:
            return 0, json.dumps({"ok": self.ok, "back": not self.ok, "old": "Hotspot", "ip": "192.0.2.7", "steps": []})
        return super().run(cmd, **kw)

    def home(self) -> str:
        return "/home/pollen"

    def exec_stream(self, _cmd, out, stdin_text: str = "", timeout: float = 0):
        self.sent = json.loads(stdin_text)
        out.write(b"started\n")
        return 0, ""


def test_status_on_the_hotspot() -> None:
    robot = HotspotRobot()
    st = robot_wifi.status(robot)
    assert st["hotspot"] and "own hotspot" in robot_wifi.describe(st)
    assert robot_wifi.networks(robot) == []  # its own hotspot is no network to join
    with pytest.raises(daemon_swap.SwapError, match="own hotspot"):
        robot_wifi.set_power_save(robot, False, print)


@pytest.mark.parametrize("ok", [True, False])
def test_from_the_hotspot_to_a_network_it_does_not_see(ok: bool) -> None:
    robot, lines = HotspotRobot(ok), []
    result = robot_wifi.switch_network(robot, "Home", "long-enough", lines.append, lambda _h: robot, settle=0)
    assert robot.sent["ssid"] == "Home" and robot.sent["old"] == "Hotspot" and robot.sent["keyMgmt"] == "wpa-psk"
    text = "\n".join(lines)
    assert "Put this computer back on Home" in text and "long-enough" not in text
    assert result["ok"] is ok
    if not ok:
        assert "reachy-mini-ap" in robot_wifi.where_back(result)


def test_a_typo_is_still_caught_on_wifi() -> None:
    with pytest.raises(daemon_swap.SwapError, match="can't see"):
        robot_wifi.switch_network(ScriptedRobot(), "Typo", "long-enough", print, lambda _h: None)


class ForgetfulRobot(ScriptedRobot):
    """Lists only its own network until root asks for a scan, like the real one."""

    def __init__(self, sudo: bool = True) -> None:
        super().__init__()
        self.sudo = sudo

    def run(self, cmd: str, **kw):
        if "dev wifi list" in cmd and "SECURITY" in cmd:
            self.commands.append(cmd)
            if cmd.startswith("sudo") and not self.sudo:
                return 1, "sudo: a password is required"
            own = "*:My\\:Home:4:2427 MHz:79:WPA2\n"
            scanned = cmd.startswith("sudo") and cmd.endswith("--rescan yes")
            return 0, own + (" :Cafe:1:2412 MHz:40:WPA2\n" if scanned else "")
        return super().run(cmd, **kw)


def test_look_for_networks_scans_as_root() -> None:
    robot = ForgetfulRobot()
    assert [n["ssid"] for n in robot_wifi.networks(robot)] == ["My:Home"]
    assert [n["ssid"] for n in robot_wifi.networks(robot, rescan=True)] == ["My:Home", "Cafe"]
    # Without root: what it had, rather than sudo's complaint.
    assert [n["ssid"] for n in robot_wifi.networks(ForgetfulRobot(sudo=False), rescan=True)] == ["My:Home"]


def test_a_network_that_dropped_off_the_list_can_still_be_joined() -> None:
    with pytest.raises(daemon_swap.SwapError, match="needs its password"):  # past "can't see"
        robot_wifi.switch_network(ForgetfulRobot(), "Cafe", "", print, lambda _h: None)
