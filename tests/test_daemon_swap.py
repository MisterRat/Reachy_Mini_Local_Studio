"""Unit tests for the daemon swap tool (the SSH flow is tested against a fake robot,
see tools/daemon-swap/README.md)."""

from __future__ import annotations



from reachy_studio import daemon_swap as swap  # noqa: E402


def test_describe_and_fork_detection():
    pollen = swap.Installed("1.15.0", "pypi")
    assert not pollen.is_fork and "Pollen official 1.15.0" in pollen.describe()
    fork = swap.Installed("1.16.0", "git", "main", "https://github.com/MisterRat/reachy_mini.git")
    assert fork.is_fork and "local-first fork" in fork.describe()
    upstream_git = swap.Installed("1.16.0", "git", "develop", "https://github.com/pollen-robotics/reachy_mini.git")
    assert not upstream_git.is_fork


def test_wait_for_daemon_reports_error_state(monkeypatch):
    monkeypatch.setattr(swap.time, "sleep", lambda s: None)
    monkeypatch.setattr(swap, "http_json", lambda url, timeout=5, token=None: {"state": "error", "error": "boom"})
    try:
        swap.wait_for_daemon("robot", timeout_s=5)
    except swap.SwapError as e:
        assert "boom" in str(e)
    else:
        raise AssertionError("expected SwapError")


def test_wait_for_daemon_accepts_running(monkeypatch):
    monkeypatch.setattr(swap.time, "sleep", lambda s: None)
    answers = iter([None, {"state": "starting"}, {"state": "running"}])
    monkeypatch.setattr(swap, "http_json", lambda url, timeout=5, token=None: next(answers))
    assert swap.wait_for_daemon("robot", timeout_s=60)["state"] == "running"


def test_cli_help():
    try:
        swap.main(["--help"])
    except SystemExit as e:
        assert e.code == 0


def test_generated_token():
    tokens = {swap.generate_token() for _ in range(20)}
    assert len(tokens) == 20 and all(len(t) == 43 for t in tokens)


def test_wait_for_daemon_sends_token(monkeypatch):
    monkeypatch.setattr(swap.time, "sleep", lambda s: None)
    seen = []

    def fake(url, timeout=5, token=None):
        seen.append(token)
        return {"state": "running"}

    monkeypatch.setattr(swap, "http_json", fake)
    swap.wait_for_daemon("robot", timeout_s=5, token="tok")
    assert seen == ["tok"]


def _status(monkeypatch, status):
    monkeypatch.setattr(swap, "http_json", lambda url, timeout=5, token=None: status)


def _no_ssh(monkeypatch):
    class Boom:
        def __init__(self):
            raise AssertionError("SSH must not be tried")
    monkeypatch.setattr(swap.paramiko, "SSHClient", Boom)


def test_simulator_gets_clear_message_without_ssh(monkeypatch):
    _no_ssh(monkeypatch)
    for status in ({"state": "running", "simulation_enabled": True, "wireless_version": False},
                   {"state": "running", "mockup_sim_enabled": True}):
        _status(monkeypatch, status)
        try:
            swap.Robot("127.0.0.1", "pollen", "root")
        except swap.SwapError as e:
            assert str(e) == swap.SIMULATOR_MESSAGE
        else:
            raise AssertionError("expected SwapError")


def test_lite_gets_clear_message_without_ssh(monkeypatch):
    _no_ssh(monkeypatch)
    _status(monkeypatch, {"state": "running", "simulation_enabled": False, "mockup_sim_enabled": False,
                          "wireless_version": False})
    try:
        swap.Robot("reachy-mini.local", "pollen", "root")
    except swap.SwapError as e:
        assert str(e) == swap.LITE_MESSAGE
    else:
        raise AssertionError("expected SwapError")


def test_wireless_or_unknown_goes_on_to_ssh(monkeypatch):
    for status in ({"state": "running", "simulation_enabled": False, "wireless_version": True},
                   {"state": "running"}, None):
        _status(monkeypatch, status)
        assert swap.not_ssh_robot_reason("reachy-mini.local") is None


def test_local_ssh_refusal_mentions_simulator(monkeypatch):
    _status(monkeypatch, None)

    class Refused:
        def set_missing_host_key_policy(self, p):
            pass

        def connect(self, *a, **k):
            raise ConnectionRefusedError(111, "Connection refused")
    monkeypatch.setattr(swap.paramiko, "SSHClient", Refused)
    try:
        swap.Robot("127.0.0.1", "pollen", "root")
    except swap.SwapError as e:
        assert "simulator" in str(e) and "port 22" not in str(e)
    else:
        raise AssertionError("expected SwapError")


def test_installs_the_fork_version_studio_was_built_with(monkeypatch):
    """The robot gets the fork version in fork_version.py (the one the UI's SDK comes from)."""
    import importlib

    from reachy_studio import fork_version

    monkeypatch.delenv("REACHY_SWAP_FORK_REF", raising=False)
    assert importlib.reload(swap).FORK_REF == fork_version.FORK_REF
    monkeypatch.setenv("REACHY_SWAP_FORK_REF", "v1.2.3-local")
    assert importlib.reload(swap).FORK_REF == "v1.2.3-local"
    monkeypatch.delenv("REACHY_SWAP_FORK_REF")
    importlib.reload(swap)


def test_the_robot_keeps_only_the_newest_earlier_versions():
    """Each is about 450 MB: nine of them had filled a third of a robot's storage."""
    import json

    class R:
        def __init__(self, names):
            self.there = [f"/home/pollen/daemon-swap/backup-{n}" for n in names]

        def run(self, cmd, check=True, **_kw):
            if cmd.startswith("ls"):
                return 0, "\n".join(self.there)
            if cmd.startswith("rm -rf "):
                self.there.remove(cmd.split()[-1])
                return 0, ""
            return 0, json.dumps({"installed": {"version": "1.16.0", "source": "git"}})

    robot = R(["20261217-1", "20261228-1", "20261218-1", "20261225-1"])
    assert swap.prune_old_backups(robot) == 2
    assert [x[-10:] for x in robot.there] == ["20261228-1", "20261225-1"]
    assert swap.prune_old_backups(robot) == 0
