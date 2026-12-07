"""Verify a finished studio policy attempt against its original simulation and served replay."""

import argparse
from hashlib import file_digest
from io import BytesIO
import json
from pathlib import Path
import struct
from urllib.parse import urlencode
from urllib.request import urlopen

import av
import h5py
import mujoco
import numpy as np
from scipy.spatial.transform import Rotation
from scipy.spatial import cKDTree

from policy_runs import OUTPUT


def verify(base, root, identity):
    def read(view, **params):
        with urlopen(base.rstrip("/") + "/api/" + view + "?" + urlencode(params), timeout=300) as response:
            return response.read()

    catalog = json.loads(read("policy"))
    assert {s: len(t) for s, t in catalog["suites"].items()} == {
        "libero_spatial": 10,
        "libero_object": 10,
        "libero_goal": 10,
        "libero_10": 10,
    }
    if identity is None:
        identity = next(r["id"] for r in catalog["runs"] if r["stage"] == "ready")
    run = json.loads(read("policy/run", id=identity))
    assert run["stage"] == "ready" and run["steps"] > 1
    name, n, fps = run["sequence"], run["steps"], run["fps"]
    episode = json.loads(read("episode", name=name))
    meta = episode["metadata"]
    assert meta["libero"]["demo"] == "rollout_0" and meta["policy_run"]["id"] == identity
    assert meta["policy_run"]["verified_geoms"] == run["verified_geoms"] > 0
    assert meta["policy_run"]["model"]["revision"] == run["model"]["revision"]
    assert run["task"] in catalog["suites"][run["suite"]]
    source = Path(root) / identity / "trajectory.h5"
    with source.open("rb") as f:
        assert file_digest(f, "sha256").hexdigest() == meta["libero"]["source_sha256"] == run["source_sha256"]
    with h5py.File(source) as h5:
        group = h5["data/rollout_0"]
        rows = episode["rows"]
        assert len(rows) == n and run["predictions"] >= 1
        assert [int(ns) for ns, _ in rows] == [round(i * 1e9 / fps) for i in range(n)]
        for field, dataset in (
            ("states", "states"),
            ("action", "actions"),
            ("ee_pos", "obs/ee_pos"),
            ("reward", "rewards"),
            ("done", "dones"),
        ):
            np.testing.assert_array_equal([r[field] for _, r in rows], group[dataset][:])
        assert np.isfinite(group["actions"][:]).all() and group["actions"].shape == (n, 7)
        # Ignore the simulation clock when checking that the arm actually moved.
        assert np.max(np.ptp(group["obs/joint_states"][:], axis=0)) > 1e-3
        if run["success"]:
            assert run["reason"] == "goal" and rows[-1][1]["done"] and rows[-1][1]["reward"]
        if "moments" in run:
            commands = group["actions"][:, 6]
            close = np.flatnonzero(commands > 0)
            expected = {}
            if len(close):
                expected["first_close"] = int(close[0])
                reopen = np.flatnonzero((commands < 0) & (np.arange(n) > close[0]))
                if len(reopen):
                    expected["first_reopen"] = int(reopen[0])
            if run["success"]:
                expected["goal"] = n - 1
            assert run["moments"] == expected
        error = {}
        for camera in ("agentview_rgb", "eye_in_hand_rgb"):
            with av.open(BytesIO(read("video", name=name, topic="/observation/images/" + camera))) as movie:
                count, differences = 0, []
                for frame in movie.decode(video=0):
                    np.testing.assert_allclose(float(frame.pts * frame.time_base), count / fps, atol=1e-4)
                    if count in (0, n // 2, n - 1):
                        raw = group["obs/" + camera][count]
                        if meta["libero"]["image_convention"] == "opengl":
                            raw = raw[::-1]
                        diff = np.abs(frame.to_ndarray(format="rgb24").astype(float) - raw).mean()
                        assert diff < 12, f"{camera} mismatch at frame {count}: {diff}"
                        differences.append(round(float(diff), 2))
                    count += 1
                assert count == n
                error[camera] = differences
    glb = read("scene", name=name)
    magic, version, length, json_length = struct.unpack_from("<4sIII", glb)
    assert magic == b"glTF" and version == 2 and length == len(glb)
    doc = json.loads(glb[20 : 20 + json_length])
    (animation,) = doc["animations"]
    assert animation["name"] == "Recorded simulator states" and animation["channels"]
    timeline = doc["accessors"][animation["samplers"][0]["input"]]
    assert timeline["count"] == n + 1 and abs(timeline["max"][0] - n / fps) < 0.001
    # glTF keeps static node transforms on the node and animated transforms in packed accessors.
    # Compare the actual served mesh poses with native MuJoCo at the start, midpoint and end.
    model = mujoco.MjModel.from_xml_string(meta["libero"]["model_xml"])
    physics = mujoco.MjData(model)

    def values(accessor_id):
        accessor = doc["accessors"][accessor_id]
        view = doc["bufferViews"][accessor["bufferView"]]
        width = {"VEC3": 3, "VEC4": 4}[accessor["type"]]
        offset = 28 + json_length + view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        return np.frombuffer(glb, dtype="<f4", count=accessor["count"] * width, offset=offset).reshape(
            -1, width
        )

    tracks = {
        (c["target"]["node"], c["target"]["path"]): values(animation["samplers"][c["sampler"]]["output"])
        for c in animation["channels"]
    }
    surfaces = {}
    for node in doc["nodes"][1:]:
        geom = model.geom(node["name"]).id
        if model.geom_type[geom] == mujoco.mjtGeom.mjGEOM_MESH:
            mesh = model.geom_dataid[geom]
            start = model.mesh_vertadr[mesh]
            native = model.mesh_vert[start : start + model.mesh_vertnum[mesh]]
            (prim,) = doc["meshes"][node["mesh"]]["primitives"]
            rendered = np.unique(values(prim["attributes"]["POSITION"]), axis=0)
            # MuJoCo versions can choose different principal axes for the same mesh.
            # Compare actual surface points in world coordinates in both directions.
            surfaces[geom] = (
                native[:: max(1, len(native) // 64)],
                rendered[:: max(1, len(rendered) // 64)],
                cKDTree(native),
                cKDTree(rendered),
            )
    for index in (0, n // 2, n - 1):
        mujoco.mj_setState(
            model, physics, np.array(rows[index][1]["states"]), mujoco.mjtState.mjSTATE_FULLPHYSICS
        )
        mujoco.mj_forward(model, physics)
        for node_id, node in enumerate(doc["nodes"][1:], start=1):
            geom = model.geom(node["name"]).id
            xyz = (
                tracks[node_id, "translation"][index]
                if (node_id, "translation") in tracks
                else node["translation"]
            )
            quat = tracks[node_id, "rotation"][index] if (node_id, "rotation") in tracks else node["rotation"]
            rot = Rotation.from_quat(quat).as_matrix()
            pos, native_rot = physics.geom_xpos[geom], physics.geom_xmat[geom].reshape(3, 3)
            if geom in surfaces:
                native, rendered, native_tree, rendered_tree = surfaces[geom]
                d1 = native_tree.query((rendered @ rot.T + xyz - pos) @ native_rot)[0].max()
                d2 = rendered_tree.query((native @ native_rot.T + pos - xyz) @ rot)[0].max()
                assert max(d1, d2) < 1e-4, (index, node["name"], d1, d2)
            else:
                np.testing.assert_allclose(xyz, pos, atol=1e-5, rtol=0, err_msg=node["name"])
                np.testing.assert_allclose(rot, native_rot, atol=1e-5, rtol=0, err_msg=node["name"])
    return {
        "id": identity,
        "steps": n,
        "goal": run["success"],
        "fps": fps,
        "animated_tracks": len(animation["channels"]),
        "verified_visual_geometries": len(doc["nodes"]) - 1,
        "camera_mean_absolute_errors_rgb255": error,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", nargs="?")
    parser.add_argument("--base", default="http://127.0.0.1:8771")
    parser.add_argument("--root", type=Path, default=OUTPUT)
    args = parser.parse_args()
    print(json.dumps(verify(args.base, args.root, args.run), indent=2))
