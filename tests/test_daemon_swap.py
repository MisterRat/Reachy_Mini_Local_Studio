"""Unit tests for the daemon swap tool (the SSH flow is tested against a fake robot,
see tools/daemon-swap/README.md)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "daemon-swap"))

import reachy_daemon_swap as swap  # noqa: E402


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
