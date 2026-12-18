"""Face recognition on the robot (the conversation app's faces.py): its models and its switch.

The two models come from OpenCV's model zoo on GitHub: YuNet finds faces (MIT
licence) and SFace makes faceprints (Apache-2.0). Studio downloads them on this
computer, checks their SHA-256 and copies them into the conversation app's
folder on the robot, so the robot never downloads anything. The people Reachy
knows stay on the robot; Studio shows and edits them through the app's
``faces.*`` methods while it runs.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path
from typing import Any, Callable

import httpx

from reachy_studio import daemon_swap
from reachy_studio.robot_conversation import APPS_VENV, INSTANCE

_ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models"
MODELS: dict[str, tuple[str, str]] = {
    "face_detection_yunet_2023mar.onnx": (
        f"{_ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "face_recognition_sface_2021dec.onnx": (
        f"{_ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}
MODELS_DIR = f"{INSTANCE}/faces/models"  # in the robot user's home

# Sets faces_enabled in the app's settings.json (what its own page saves); prints the result.
_SWITCH = r"""
import json, sys
from pathlib import Path
req = json.load(sys.stdin)
path = Path(req["home"]) / req["instance"] / "settings.json"
saved = {}
if path.exists():
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) or {}
    except ValueError:
        saved = {}
saved["faces_enabled"] = bool(req["on"])
if req["on"]:
    saved["camera_enabled"] = True  # recognising people needs the camera
saved.setdefault("version", 1)
path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_suffix(".tmp")
tmp.write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
tmp.replace(path)
print(json.dumps({"faces_enabled": saved["faces_enabled"]}))
"""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_models(folder: Path, emit: Callable[[str], None], client: httpx.Client | None = None) -> list[Path]:
    """Download (or reuse) both models into *folder*, each checked against its known SHA-256."""
    folder.mkdir(parents=True, exist_ok=True)
    c = client or httpx.Client(timeout=300, follow_redirects=True)
    paths = []
    for name, (url, checksum) in MODELS.items():
        path = folder / name
        if path.exists() and _sha256(path) == checksum:
            emit(f"{name}: already saved on this computer, nothing to download.")
            paths.append(path)
            continue
        emit(f"Downloading {name} from OpenCV's model collection on GitHub …")
        try:
            r = c.get(url)
        except httpx.HTTPError as e:
            raise daemon_swap.SwapError(f"Download failed: {e}") from e
        if r.status_code != 200:
            raise daemon_swap.SwapError(f"Download of {name} failed (HTTP {r.status_code}).")
        if hashlib.sha256(r.content).hexdigest() != checksum:
            raise daemon_swap.SwapError(f"{name} doesn't match its known fingerprint; not using it.")
        path.write_bytes(r.content)
        emit(f"Downloaded {name} ({len(r.content) // 1024} KB), fingerprint checked.")
        paths.append(path)
    return paths


def put_models(robot: Any, paths: list[Path], emit: Callable[[str], None]) -> None:
    """Copy the models to the robot, skipping any already there and intact."""
    remote_dir = f"{robot.home()}/{MODELS_DIR}"
    robot.run(f"mkdir -p {shlex.quote(remote_dir)}")
    for path in paths:
        remote = f"{remote_dir}/{path.name}"
        _, out = robot.run(f"sha256sum {shlex.quote(remote)} 2>/dev/null", check=False)
        if out.strip().split(" ")[0] == MODELS[path.name][1]:
            emit(f"{path.name}: already saved on the robot, nothing to copy.")
            continue
        emit(f"Copying {path.name} to the robot …")
        robot.upload(str(path), remote)
        _, out = robot.run(f"sha256sum {shlex.quote(remote)}", check=False)
        if out.strip().split(" ")[0] != MODELS[path.name][1]:
            raise daemon_swap.SwapError(f"{path.name} arrived damaged on the robot; try again.")


def set_enabled(robot: Any, on: bool) -> bool:
    """Switch face recognition on or off in the app's settings; returns the new state."""
    import io

    req = {"home": robot.home(), "instance": INSTANCE, "on": on}
    buf = io.BytesIO()
    code, err = robot.exec_stream(f"{APPS_VENV}/bin/python -c {shlex.quote(_SWITCH)}", buf,
                                  stdin_text=json.dumps(req), timeout=60)
    if code != 0:
        raise daemon_swap.SwapError(f"Couldn't change face recognition on the robot (exit {code}):\n{err[-300:]}")
    return bool(json.loads(buf.getvalue().decode().strip().splitlines()[-1])["faces_enabled"])
