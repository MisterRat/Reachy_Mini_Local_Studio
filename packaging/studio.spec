# PyInstaller spec — one code base, built on each OS by GitHub Actions:
#   Windows: dist/ReachyMiniLocalStudio.exe        (single file, no console)
#   macOS:   dist/Reachy Mini Local Studio.app
#   Linux:   dist/reachy-mini-local-studio         (single file)
# Build the web UI first (web/dist) and run packaging/make_icons.py.
import runpy
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
ICONS = ROOT / "packaging" / "build"
WEB = ROOT / "web" / "dist"
RELAY_WORKER = ROOT / "worker" / "dist" / "index.js"
if not (WEB / "index.html").exists():
    raise SystemExit("web/dist is missing: build the web UI first (cd web && npm run build)")
if not RELAY_WORKER.exists():
    raise SystemExit("worker/dist/index.js is missing: build the relay Worker first (cd worker && npm run build)")

hidden = (
    collect_submodules("uvicorn")
    + collect_submodules("keyring.backends")
    + collect_submodules("zeroconf")
    + collect_submodules("mcp.server")
    + ["reachy_studio.face_engine", "onnxruntime"]
    + ["pystray._win32", "pystray._darwin", "pystray._xorg", "pystray._appindicator", "pystray._gtk"]
)
excludes = ["tkinter", "pytest"]
if sys.platform.startswith("linux"):
    excludes.append("webview")  # Linux opens the browser instead

a = Analysis(
    [str(ROOT / "packaging" / "launch.py")],
    pathex=[str(ROOT)],
    datas=[(str(WEB), "web"), (str(RELAY_WORKER), ".")] + collect_data_files("mcp"),
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Reachy Mini Local Studio",
              console=False, icon=str(ICONS / "icon.icns"))
    coll = COLLECT(exe, a.binaries, a.datas, name="Reachy Mini Local Studio")
    app = BUNDLE(coll, name="Reachy Mini Local Studio.app", icon=str(ICONS / "icon.icns"),
                 bundle_identifier="com.misterrat.reachy-mini-local-studio",
                 info_plist={"NSHighResolutionCapable": True,
                             "NSMicrophoneUsageDescription": "Hold-to-talk uses the robot's microphone.",
                             "NSLocalNetworkUsageDescription": "Studio finds and controls Reachy Mini robots on your network.",
                             "NSBonjourServices": ["_reachy-mini._tcp"]})
else:
    details = None
    if sys.platform == "win32":  # Properties, Details: the version and the copyright
        sys.path.insert(0, str(ROOT / "packaging"))
        import version_info
        studio = runpy.run_path(str(ROOT / "reachy_studio" / "__init__.py"))
        details = ICONS / "version_info.txt"
        details.write_text(version_info.text(studio["__version__"]), encoding="utf-8")
    name = "ReachyMiniLocalStudio" if sys.platform == "win32" else "reachy-mini-local-studio"
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name=name,
              console=not sys.platform == "win32",  # Linux: keep a console for --help / logs
              icon=str(ICONS / ("icon.ico" if sys.platform == "win32" else "icon.png")),
              version=str(details) if details else None,
              upx=False)
