"""Desktop shell: runs the local servers, the window and the tray icon.

- Window: a native web view (WebView2 on Windows, WebKit on macOS) showing
  the app's own UI from http://127.0.0.1:<ui_port>. Where no web view is
  available (or with ``--browser``) the UI opens in the default browser.
- Tray icon (optional "close to tray"): Open / MCP status / Quit.
- Starting a second copy just brings the first one's window back.
"""

from __future__ import annotations

import argparse
import os
import json
import logging
import logging.handlers
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import uvicorn

from reachy_studio import __version__, autostart, updates
from reachy_studio.config import Config, data_dir
from reachy_studio.mcp_server import build_mcp_app
from reachy_studio.server import App, create_app

log = logging.getLogger("studio")
TITLE = "Reachy Mini Local Studio"
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerThread:
    """A uvicorn server in a background thread that can be stopped."""

    def __init__(self, app: Any, host: str, port: int, name: str,
                 tls: tuple[str, str] | None = None) -> None:
        self.host, self.port, self.name = host, port, name
        ssl: dict[str, Any] = {}
        if tls:
            for f in tls:
                if not f or not Path(f).is_file():
                    raise ValueError(f"TLS certificate/key file not found: {f or '(empty)'}")
            ssl = {"ssl_certfile": tls[0], "ssl_keyfile": tls[1]}
        self.server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning",
                                                    access_log=False, lifespan="on", **ssl))
        self.thread = threading.Thread(target=self.server.run, name=name, daemon=True)
        self.error: str | None = None

    def start(self, timeout: float = 10.0) -> bool:
        self.thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.started:
                log.info("%s listening on %s:%d", self.name, self.host, self.port)
                return True
            if not self.thread.is_alive():
                break
            time.sleep(0.05)
        self.error = f"could not listen on {self.host}:{self.port} (port in use?)"
        log.error("%s %s", self.name, self.error)
        return False

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


class Studio:
    def __init__(self, config: Config, use_browser: bool = False) -> None:
        self.config = config
        self.state = App(config)
        self.use_browser = use_browser
        self.ui: ServerThread | None = None
        self.mcp: ServerThread | None = None
        self.window: Any = None
        self.tray: Any = None
        self._quit = threading.Event()
        self._applied: dict[str, Any] = {}
        config.on_change(lambda _s: self.apply_settings())
        self.state.on_show = self.show

    @property
    def ui_url(self) -> str:
        return f"http://127.0.0.1:{self.config.settings.ui_port}/"

    # ------------------------------------------------------------ servers

    def start_ui(self) -> bool:
        s = self.config.settings
        host = "0.0.0.0" if s.ui_remote_access else "127.0.0.1"
        self.ui = ServerThread(create_app(self.state), host, s.ui_port, "studio-ui")
        return self.ui.start()

    def apply_settings(self) -> None:
        """React to settings changes: MCP server, remote access, start-with-OS."""
        s = self.config.settings
        want_mcp = (s.mcp_enabled, s.mcp_port, s.mcp_oauth, s.mcp_public_url,
                    s.mcp_tls_cert, s.mcp_tls_key)
        if self._applied.get("mcp") != want_mcp:
            self._applied["mcp"] = want_mcp
            if self.mcp:
                self.mcp.stop()
                self.mcp = None
            self.state.mcp_state = {"running": False, "port": s.mcp_port}
            if s.mcp_enabled:
                self.config.ensure_token("mcp_token")
                tls = None
                if s.mcp_tls_cert.strip() or s.mcp_tls_key.strip():
                    tls = (s.mcp_tls_cert.strip(), s.mcp_tls_key.strip())
                oauth_note = None
                if s.mcp_oauth:
                    from reachy_studio.mcp_server import oauth_problem
                    oauth_note = oauth_problem(self.config)
                try:
                    app = build_mcp_app(self.config, self.state.robots, self.state.speech,
                                        oauth=self.state.oauth)
                    self.mcp = ServerThread(app, "0.0.0.0", s.mcp_port, "mcp", tls=tls)
                    ok = self.mcp.start()
                    error = None if ok else self.mcp.error
                except Exception as e:  # noqa: BLE001 - bad cert path, ...
                    log.exception("MCP server failed to start")
                    ok, error, self.mcp = False, str(e), None
                self.state.mcp_state = {
                    "running": ok, "port": s.mcp_port, "path": "/mcp",
                    "scheme": "https" if tls else "http", "error": error,
                    "oauth": bool(s.mcp_oauth and not oauth_note), "oauthProblem": oauth_note}
        want_ui = (s.ui_remote_access, s.ui_port)
        if self.ui and self._applied.get("ui") not in (None, want_ui):
            # Rebind in the background: the request that changed it must finish first.
            threading.Thread(target=self._restart_ui, daemon=True).start()
        self._applied["ui"] = want_ui
        if self._applied.get("autostart") != s.start_with_os:
            self._applied["autostart"] = s.start_with_os
            try:
                if autostart.is_enabled() != s.start_with_os:
                    autostart.set_enabled(s.start_with_os)
            except Exception as e:  # noqa: BLE001
                log.warning("could not change start-at-login: %s", e)
        self.refresh_tray()

    def _restart_ui(self) -> None:
        time.sleep(0.5)
        if self.ui:
            self.ui.stop()
        if not self.start_ui():
            log.error("UI server could not restart")
        elif self.window is not None:
            try:
                self.window.load_url(self.ui_url)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ window

    def show(self) -> None:
        if self.window is not None:
            try:
                self.window.show()
                self.window.restore()
                return
            except Exception:  # noqa: BLE001
                pass
        webbrowser.open(self.ui_url)

    def _pick_folder(self, webview: Any, start: str) -> str | None:
        """The system's folder picker, over the Studio window."""
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        if kind is None:
            kind = getattr(webview, "FOLDER_DIALOG", 20)
        try:
            chosen = self.window.create_file_dialog(kind, directory=start if os.path.isdir(start) else "")
        except Exception as e:  # noqa: BLE001
            log.warning("folder picker failed: %s", e)
            return None
        if not chosen:
            return None
        return str(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)

    def quit(self) -> None:
        self._quit.set()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:  # noqa: BLE001
                pass
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _on_closing(self) -> bool:
        if self.config.settings.close_to_tray and self.tray is not None and not self._quit.is_set():
            self.window.hide()
            return False  # keep running in the tray
        self._quit.set()
        return True

    # ------------------------------------------------------------ tray

    def start_tray(self) -> None:
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as e:  # noqa: BLE001
            log.info("no tray icon: %s", e)
            return
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((8, 14, 56, 62), fill=(139, 111, 214, 255))
        d.ellipse((20, 30, 30, 40), fill="white")
        d.ellipse((34, 30, 44, 40), fill="white")
        d.line((22, 16, 16, 2), fill=(139, 111, 214, 255), width=4)
        d.line((42, 16, 48, 2), fill=(139, 111, 214, 255), width=4)

        def mcp_label(_item: Any) -> str:
            st = self.state.mcp_state
            if not self.config.settings.mcp_enabled:
                return "MCP server: off"
            return f"MCP server: on (port {st.get('port')})" if st.get("running") else "MCP server: error"

        menu = pystray.Menu(
            pystray.MenuItem("Open", lambda *_: self.show(), default=True),
            pystray.MenuItem(mcp_label, None, enabled=False),
            pystray.MenuItem("Quit", lambda *_: self.quit()),
        )
        self.tray = pystray.Icon("reachy-mini-local-studio", img, TITLE, menu)
        try:
            self.tray.run_detached()
        except Exception as e:  # noqa: BLE001
            log.info("tray icon unavailable: %s", e)
            self.tray = None

    def refresh_tray(self) -> None:
        if self.tray is not None:
            try:
                self.tray.update_menu()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ main

    def run(self, minimized: bool = False) -> int:
        if not self.start_ui():
            return 1
        self.apply_settings()
        if self.config.settings.check_updates:
            threading.Thread(target=self._check_updates, daemon=True).start()
        self.start_tray()
        start_hidden = minimized or self.config.settings.start_minimized

        webview = None
        if not self.use_browser:
            try:
                import webview  # pywebview
            except Exception as e:  # noqa: BLE001
                log.info("no embedded window (%s); using the browser", e)
        if webview is not None:
            try:
                self.window = webview.create_window(TITLE, self.ui_url, width=1280, height=860,
                                                    min_size=(820, 600), hidden=start_hidden,
                                                    text_select=True)
                self.window.events.closing += self._on_closing
                self.state.pick_folder = lambda start: self._pick_folder(webview, start)
                webview.start(private_mode=False, storage_path=str(data_dir() / "webview"))
                self.shutdown()
                return 0
            except Exception as e:  # noqa: BLE001
                log.warning("embedded window failed (%s); using the browser", e)
                self.window = None
        if not start_hidden:
            webbrowser.open(self.ui_url)
        log.info("Running; open %s (Ctrl+C or the tray's Quit to stop)", self.ui_url)
        try:
            while not self._quit.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        self.shutdown()
        return 0

    def shutdown(self) -> None:
        self._quit.set()
        for srv in (self.mcp, self.ui):
            if srv:
                srv.stop()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:  # noqa: BLE001
                pass

    def _check_updates(self) -> None:
        self.state.update_info = updates.check(self.config.settings.beta_updates)
        log.info("update check: %s", self.state.update_info)


def _existing_instance(port: int) -> bool:
    try:
        with _NO_PROXY.open(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
            return json.loads(r.read().decode()).get("app") == "reachy-mini-local-studio"
    except Exception:  # noqa: BLE001
        return False


def setup_logging(verbose: bool) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    from reachy_studio import privacy

    # Logs are for debugging: a file an hour, nothing older than 24 hours kept.
    privacy.prune_local_logs(data_dir())
    handler = privacy.studio_log_handler(data_dir())
    handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(handler)

    def prune_hourly() -> None:
        while True:
            time.sleep(3600)
            privacy.prune_local_logs(data_dir())

    threading.Thread(target=prune_hourly, name="prune-logs", daemon=True).start()
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="reachy-mini-local-studio", description=TITLE)
    p.add_argument("--minimized", action="store_true", help="start in the tray")
    p.add_argument("--browser", action="store_true", help="use the default browser instead of a window")
    p.add_argument("--port", type=int, help="UI port (overrides the setting)")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--self-test", action="store_true", help="start the servers, check them, exit")
    p.add_argument("--version", action="version", version=__version__)
    # Windowed builds (Windows .exe, macOS .app) have no console streams;
    # some libraries (uvicorn's logging) expect them.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    args = p.parse_args(argv)

    setup_logging(args.verbose)
    config = Config()
    if args.port:
        config.settings.ui_port = args.port
    if args.self_test:
        return self_test(config)
    if _existing_instance(config.settings.ui_port):
        log.info("already running: showing it")
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{config.settings.ui_port}/api/app/show",
                                         method="POST")
            _NO_PROXY.open(req, timeout=2)
        except Exception:  # noqa: BLE001
            webbrowser.open(f"http://127.0.0.1:{config.settings.ui_port}/")
        return 0
    log.info("%s %s starting (settings: %s)", TITLE, __version__, config.folder)
    return Studio(config, use_browser=args.browser).run(minimized=args.minimized)


def self_test(config: Config) -> int:
    """Used by CI on every OS: start the UI and MCP servers and check them."""
    studio = Studio(config, use_browser=True)
    ok = studio.start_ui()
    config.settings.mcp_enabled = True
    studio.apply_settings()
    try:
        with _NO_PROXY.open(studio.ui_url + "healthz", timeout=5) as r:
            ok = ok and r.status == 200
        with _NO_PROXY.open(studio.ui_url, timeout=5) as r:
            ok = ok and b"Reachy Mini Local Studio" in r.read()
        port = config.settings.mcp_port
        with _NO_PROXY.open(f"http://127.0.0.1:{port}/healthz", timeout=5) as r:
            ok = ok and r.status == 200
        # A real MCP call with the token: proves the MCP stack is bundled.
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=body, method="POST", headers={
            "Authorization": f"Bearer {config.secrets.get('mcp_token')}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"})
        with _NO_PROXY.open(req, timeout=10) as r:
            ok = ok and b"move_head" in r.read()
    except Exception as e:  # noqa: BLE001
        print(f"self-test failed: {e}")
        ok = False
    studio.shutdown()
    print("self-test", "OK" if ok else "FAILED")
    return 0 if ok else 1
