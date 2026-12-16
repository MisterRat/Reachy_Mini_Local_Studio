"""Build Studio's 3D robot model (robot.glb + robot.json) from the robot fork's URDF.

Groups move together: foot (fixed), body (turns with body yaw), horn_1..6 (the six
head motors' arms), head (the moving head plate and everything on it), antenna_left/right.
robot.json holds the frames Studio needs to pose them and to draw the six rods.
"""
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import fast_simplification
import numpy as np
import trimesh

urdf, stl_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
root = ET.parse(urdf).getroot()


def rpy_matrix(r, p, y):
    cr, sr, cp, sp, cy, sy = np.cos(r), np.sin(r), np.cos(p), np.sin(p), np.cos(y), np.sin(y)
    rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]])
    ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
    rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    return rz @ ry @ rx


def origin(el):
    t = np.eye(4)
    o = el.find("origin") if el is not None else None
    if o is not None:
        t[:3, 3] = [float(v) for v in (o.get("xyz") or "0 0 0").split()]
        t[:3, :3] = rpy_matrix(*[float(v) for v in (o.get("rpy") or "0 0 0").split()])
    return t


joints = {j.get("name"): j for j in root.findall("joint")}
links = {l.get("name"): l for l in root.findall("link")}
by_child = {j.find("child").get("link"): j for j in root.findall("joint")}


def joint_T(name):
    return origin(joints[name])


def axis(name):
    a = joints[name].find("axis")
    return [float(v) for v in a.get("xyz").split()] if a is not None else [0, 0, 1]


def visuals(link):
    out = []
    for v in links[link].findall("visual"):
        m = v.find("geometry/mesh")
        if m is None:
            continue
        fname = Path(m.get("filename").replace("package://", "")).name
        mat = v.find("material/color")
        rgba = [float(x) for x in mat.get("rgba").split()] if mat is not None else [0.8, 0.8, 0.8, 1]
        out.append((stl_dir / fname, origin(v), rgba))
    return out


# Which links make up each moving group, and the frame the group is drawn in.
groups = {
    "foot": ["body_foot_3dprint"],
    "body": ["body_down_3dprint", "dummy_torso_yaw"],
    "head": ["xl_330"],
    "antenna_right": ["dc15_a01_horn_dummy_7"],
    "antenna_left": ["dc15_a01_horn_dummy_8"],
}
horn_links = ["dc15_a01_horn_dummy"] + [f"dc15_a01_horn_dummy_{k}" for k in range(2, 7)]
for k, name in enumerate(horn_links, start=1):
    groups[f"horn_{k}"] = [name]

TARGET_FACES = 220_000
cache = {}
scene = trimesh.Scene()
total_faces = 0
loaded = {}
def chain(link_from, link_to):
    """Transform of link_to in link_from's frame, following the tree at zero joints."""
    T = np.eye(4)
    cur = link_to
    while cur != link_from:
        j = by_child[cur]
        T = origin(j) @ T
        cur = j.find("parent").get("link")
    return T


for g, ls in groups.items():
    for link in ls:
        in_group = chain(ls[0], link)
        for path, T, rgba in visuals(link):
            T = in_group @ T
            if path not in cache:
                cache[path] = trimesh.load(path, force="mesh")
            loaded.setdefault(g, []).append((cache[path], T, rgba))
            total_faces += len(cache[path].faces)
ratio = min(1.0, TARGET_FACES / total_faces)
print(f"{total_faces} faces, keeping {ratio:.2f}")

for g, parts in loaded.items():
    scene.graph.update(frame_to=g, frame_from=scene.graph.base_frame)
    by_color = {}
    for mesh, T, rgba in parts:
        m = mesh.copy()
        m.apply_transform(T)
        by_color.setdefault(tuple(round(c, 3) for c in rgba), []).append(m)
    for i, (rgba, ms) in enumerate(by_color.items()):
        m = trimesh.util.concatenate(ms)
        if ratio < 0.98 and len(m.faces) > 200:
            v, f = fast_simplification.simplify(m.vertices.astype(np.float32), m.faces.astype(np.int32),
                                                target_reduction=1 - ratio)
            m = trimesh.Trimesh(v, f, process=False)
        m.visual = trimesh.visual.ColorVisuals(m, face_colors=np.array([int(c * 255) for c in rgba], np.uint8))
        scene.add_geometry(m, node_name=f"{g}_{i}", geom_name=f"{g}_{i}", parent_node_name=g)

out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "robot.glb").write_bytes(scene.export(file_type="glb"))


def pt(T):
    return [round(float(x), 6) for x in T[:3, 3]]


def mat(T):
    return [round(float(x), 6) for x in T.reshape(-1)]


frames = {
    "yaw": {"T": mat(joint_T("yaw_body")), "axis": axis("yaw_body")},
    "head_in_xl330": mat(chain("xl_330", "head")),
    "antenna_right": {"T": mat(joint_T("right_antenna")), "axis": axis("right_antenna")},
    "antenna_left": {"T": mat(joint_T("left_antenna")), "axis": axis("left_antenna")},
    "horns": [],
    # Head pose at zero joints (the URDF's neutral pose), in the foot frame.
    "xl330_rest": mat(chain("body_foot_3dprint", "xl_330")),
}
for k in range(1, 7):
    horn = horn_links[k - 1]
    tip_joint = f"passive_{k}_x"
    head_point = [0.0, 0.0, 0.0] if k == 6 else pt(chain("xl_330", f"closing_{k}_2"))
    frames["horns"].append({"T": mat(joint_T(f"stewart_{k}")), "axis": axis(f"stewart_{k}"),
                            "tip": pt(joint_T(tip_joint)), "head_point": head_point})
(out_dir / "robot.json").write_text(json.dumps(frames, indent=1))
print("glb KB", (out_dir / "robot.glb").stat().st_size // 1024)
