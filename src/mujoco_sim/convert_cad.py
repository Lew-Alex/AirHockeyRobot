"""Turns the Fusion 360 STEP exports into the meshes table.xml uses (written to assets/).

    pip install cascadio trimesh scipy
    python convert_cad.py path/to/Main.step path/to/Puck_.step

Main.step has the table along x with the gantry on the +x half. The sim has the table along y with the robot at +y,
so everything is turned 90 degrees: sim (x, y, z) = (-cad y, cad x, cad z). The gantry is split into the parts that
move along the table (the beam) and the part that also moves along the beam (the carriage with the mallet), and both
are shifted so the mallet is at the origin: the joint positions in the sim are then the mallet's position.
"""

import os
import sys
import tempfile

import cascadio
import numpy as np
import trimesh

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")
TO_SIM = np.array([[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], dtype=float)


# Every solid as (assembly path, mesh in the CAD's frame, in metres). Reading a big STEP file takes minutes, so an
# already converted .glb can be given instead
def load(path):
    if path.lower().endswith(".glb"):
        scene = trimesh.load(path)
    else:
        with tempfile.TemporaryDirectory() as folder:
            glb = os.path.join(folder, "model.glb")
            cascadio.step_to_glb(path, glb, tol_linear=0.2, tol_angular=0.5)
            scene = trimesh.load(glb)
    parts = []
    for node in scene.graph.nodes_geometry:
        transform, geometry = scene.graph[node]
        mesh = scene.geometry[geometry].copy()
        mesh.apply_transform(transform)
        chain = [node]
        while chain[-1] in scene.graph.transforms.parents:
            chain.append(scene.graph.transforms.parents[chain[-1]])
        parts.append((chain[::-1][1:], mesh))
    return parts


def save(name, meshes, offset=(0.0, 0.0, 0.0)):
    mesh = trimesh.util.concatenate(meshes)
    mesh.apply_transform(TO_SIM)
    mesh.apply_translation(-np.asarray(offset))
    mesh.export(os.path.join(ASSETS, f"{name}.stl"))
    print(f"{name:10s} {len(mesh.faces):7d} faces, size {np.round(mesh.extents, 3).tolist()} m")


def main(table_step, puck_step):
    os.makedirs(ASSETS, exist_ok=True)
    parts = load(table_step)

    # The motors and screws are very detailed inside. Their outlines are all the cameras see
    motors, simple = {}, []
    for chain, mesh in parts:
        top = chain[1]
        if "775" in top:
            motors.setdefault(top, []).append(mesh)
        elif len(mesh.faces) > 3000 and max(mesh.extents) < 0.1 and "Mallet" not in top:
            simple.append((chain, mesh.convex_hull))
        else:
            simple.append((chain, mesh))
    simple += [(["", name], trimesh.util.concatenate(meshes).convex_hull) for name, meshes in motors.items()]

    groups = {name: [] for name in ("surface", "rails", "wood", "frame", "motors", "beam", "carriage")}
    mallet = None
    for chain, mesh in simple:
        top = chain[1]
        low, high = mesh.bounds
        if "Table" in top:
            # One solid: what sticks up above the playing surface (z = 0) is the rail
            up = mesh.triangles_center[:, 2] > 0.0005
            groups["rails"].append(mesh.submesh([np.where(up)[0]], append=True))
            groups["surface"].append(mesh.submesh([np.where(~up)[0]], append=True))
        elif low[0] > 0.27 and high[0] < 0.36:
            # Rides with the beam. The carriage parts are the ones close to the mallet
            if low[1] > -0.03 and high[1] < 0.10:
                groups["carriage"].append(mesh)
                if "Mallet" in top:
                    mallet = mesh
            else:
                groups["beam"].append(mesh)
        elif "Wood" in top:
            groups["wood"].append(mesh)
        elif "775" in top or "MotorPulley" in top:
            groups["motors"].append(mesh)
        else:
            groups["frame"].append(mesh)

    # The mallet's round bottom gives its centre and radius
    bottom = mallet.bounds[0][2]
    face = mallet.vertices[mallet.vertices[:, 2] < bottom + 0.0005]
    centre = (face.max(axis=0) + face.min(axis=0)) / 2
    print(f"mallet radius {np.ptp(face[:, 0]) / 2:.4f} m, centre (cad) {np.round(centre[:2], 4).tolist()}")
    x, y = -centre[1], centre[0]

    for name in ("surface", "rails", "wood", "frame", "motors"):
        save(name, groups[name])
    save("beam", groups["beam"], (0.0, y, 0.0))
    save("carriage", groups["carriage"], (x, y, 0.0))
    save("puck", [mesh for _, mesh in load(puck_step)])


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
