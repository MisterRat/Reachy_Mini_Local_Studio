# Robot 3D model

`robot.glb` and `robot.json` feed the Robot tab's live 3D view. They are made from
the robot's URDF and meshes in the reachy_mini fork
(`src/reachy_mini/descriptions/reachy_mini/urdf/`), with the meshes simplified so
the view stays light.

To rebuild them (needs `pip install trimesh fast-simplification numpy`, and the
fork's meshes pulled with Git LFS):

```
python web/model/export.py <fork>/src/reachy_mini/descriptions/reachy_mini/urdf/robot_no_collision.urdf \
    <fork>/src/reachy_mini/descriptions/reachy_mini/urdf/assets web/model
```
