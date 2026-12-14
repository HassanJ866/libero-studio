"""Additive, versioned semantic views of original LIBERO recordings.

Source contract: LIBERO create_dataset.py at 8f1084e, lines 184-229.
EE orientation is an axis-angle rotation vector; positions use MuJoCo's
right-handed, Z-up world in metres. Source-index alignment is preserved:
observations are post-action, while states are the original indexed states.
These are recorded simulator observations, not vision estimates or evaluations.
"""
from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
from scipy.spatial.transform import Rotation
from mosaicolabs import (Message, MosaicoType, Pose, Point3d, Quaternion,
                         RobotJoint, Serializable, SessionLevelErrorPolicy)

VERSION = "v1"
PREFIX = f"/semantic/{VERSION}"


class LiberoCommand(Serializable):
    translation: MosaicoType.list_(MosaicoType.float64)
    rotation: MosaicoType.list_(MosaicoType.float64)
    gripper: MosaicoType.float64
    magnitude: MosaicoType.float64


class LiberoOutcome(Serializable):
    reward: MosaicoType.uint8
    done: MosaicoType.uint8


class LiberoMotion(Serializable):
    speed_mm_s: MosaicoType.float64
    speed_valid: MosaicoType.bool
    low_movement: MosaicoType.bool
    open_command: MosaicoType.bool
    close_command: MosaicoType.bool
    opening_onset: MosaicoType.bool
    moving_command: MosaicoType.bool


class LiberoObjectMotion(Serializable):
    label: MosaicoType.string
    height_m: MosaicoType.float64
    rise_m: MosaicoType.float64
    vertical_speed_m_s: MosaicoType.float64
    lift_onset: MosaicoType.bool
    lower_onset: MosaicoType.bool


def payload(message):
    data = message.data.model_dump(mode="json")
    return data.get("raw_data", data)


def raw_rows(sequence):
    return [(message.timestamp_ns, payload(message)) for message in
            sequence.get_topic_handler("/timeseries").get_data_streamer()]


def onsets(values, direction=1):
    values = np.asarray(values) * direction
    result = np.zeros(len(values), dtype=bool)
    low = peak = values[0]
    armed = True
    for index, value in enumerate(values[1:], 1):
        low = min(low, value)
        if armed and value - low >= 0.02:
            result[index] = True
            peak, armed = value, False
        elif not armed:
            peak = max(peak, value)
            if peak - value >= 0.02:
                low, armed = value, True
    return result


def materialize(sequence):
    """Build semantic rows, with explicit units and missing-value semantics."""
    from dashboard.replay import load_model
    import mujoco

    native = sequence.user_metadata["libero"]
    rows = raw_rows(sequence)
    stamps = np.array([t for t, _ in rows], dtype=np.int64)
    values = [p for _, p in rows]
    if len(rows) != native["samples"] or len(rows) < 2 or np.any(np.diff(stamps) <= 0):
        raise ValueError("Source sample count or timestamp contract differs")
    pos = np.asarray([p["ee_pos"] for p in values])
    ori = np.asarray([p["ee_ori"] for p in values])
    joints = np.asarray([p["joint_states"] for p in values])
    gripper = np.asarray([p["gripper_states"] for p in values])
    actions = np.asarray([p["action"] for p in values])
    if pos.shape != (len(rows), 3) or ori.shape != pos.shape or joints.shape[1] != 7:
        raise ValueError("Unsupported LIBERO observation dimensions")
    if gripper.shape != (len(rows), 2) or actions.shape != (len(rows), 7):
        raise ValueError("Unsupported LIBERO gripper/action dimensions")
    if not all(np.isfinite(a).all() for a in (pos, ori, joints, gripper, actions)):
        raise ValueError("Nonfinite source observations")
    quat = Rotation.from_rotvec(ori).as_quat()  # xyzw; never interpret as Euler
    robot = np.asarray([p["robot_states"] for p in values])
    # The recorded state vector contains gripper qpos, EE xyz and EE xyzw.
    orientation_error = None
    if robot.shape == (len(rows), 9):
        if not np.allclose(robot[:, 2:5], pos, atol=1e-7):
            raise ValueError("Recorded robot-state position disagrees with EE position")
        orientation_error = float(np.max(1 - np.abs(np.sum(quat * robot[:, 5:9], axis=1))))
        if orientation_error > 1e-6:
            raise ValueError("Axis-angle conversion disagrees with recorded quaternion")
    model = load_model(native["model_xml"])
    spec = mujoco.mjtState.mjSTATE_FULLPHYSICS
    if any(len(p["states"]) != mujoco.mj_stateSize(model, spec) for p in values):
        raise ValueError("Recorded simulator state differs from scene model")
    joint_names = [model.joint(i).name for i in range(model.njnt) if model.joint(i).name.startswith("robot0_joint")]
    finger_names = [model.joint(i).name for i in range(model.njnt) if model.joint(i).name.startswith("gripper0_finger_joint")]
    if len(joint_names) != 7 or len(finger_names) != 2:
        raise ValueError("Unsupported robot joint naming contract")
    dt = np.diff(stamps) / 1e9
    speed = np.r_[0., np.linalg.norm(np.diff(pos, axis=0), axis=1) / dt * 1000]
    defs = {}

    def add(suffix, cls, data, units, origin, **extra):
        defs[PREFIX + suffix] = dict(cls=cls, rows=data, units=units, origin=origin, **extra)

    add("/robot/joints", RobotJoint,
        [dict(names=joint_names, positions=v.tolist(), velocities=[], efforts=[]) for v in joints],
        "positions: rad; velocities/efforts: unavailable (empty)", "recorded joint observation")
    add("/robot/gripper", RobotJoint,
        [dict(names=finger_names, positions=v.tolist(), velocities=[], efforts=[]) for v in gripper],
        "positions: m; velocities/efforts: unavailable (empty)", "recorded gripper observation")
    add("/robot/ee_pose", Pose,
        [dict(position=Point3d.from_list(p), orientation=Quaternion.from_list(q)) for p, q in zip(pos.tolist(), quat.tolist())],
        "position: m; orientation: unit quaternion xyzw", "recorded EE observation; axis-angle converted to quaternion",
        frame="MuJoCo world, right-handed Z-up", orientation_audit_max_error=orientation_error)
    magnitude = np.max(np.abs(actions[:, :6]), axis=1)
    add("/command", LiberoCommand,
        [dict(translation=a[:3].tolist(), rotation=a[3:6].tolist(), gripper=float(a[6]), magnitude=float(m)) for a, m in zip(actions, magnitude)],
        "normalized controller input; -1 open / +1 close", "recorded OSC_POSE command; not measured displacement")
    add("/outcome", LiberoOutcome,
        [dict(reward=p["reward"], done=p["done"]) for p in values],
        "recorded integer indicators", "recorded dataset labels, not a new policy evaluation")
    add("/motion", LiberoMotion,
        [dict(speed_mm_s=float(speed[i]), speed_valid=i > 0, low_movement=bool(i > 0 and speed[i] <= 20),
              open_command=bool(a[6] < 0), close_command=bool(a[6] > 0),
              opening_onset=bool(i > 0 and a[6] < 0 and actions[i-1, 6] > 0), moving_command=bool(magnitude[i] >= .1))
         for i, a in enumerate(actions)],
        "speed: mm/s; flags: boolean", "derived from recorded EE observations and controller inputs",
        thresholds=dict(low_movement_mm_s=20, arm_command_magnitude=.1))
    for j in range(model.njnt):
        if model.jnt_type[j] != mujoco.mjtJoint.mjJNT_FREE:
            continue
        name = model.body(int(model.jnt_bodyid[j])).name.removesuffix("_main")
        offset = 1 + int(model.jnt_qposadr[j]) + 2  # time prefix + qpos z
        heights = np.array([p["states"][offset] for p in values])
        up, down = onsets(heights), onsets(heights, -1)
        vertical = np.r_[0., np.diff(heights) / dt]
        add("/objects/" + re.sub(r"[^a-zA-Z0-9_-]", "_", name), LiberoObjectMotion,
            [dict(label=name.replace("_", " "), height_m=float(h), rise_m=float(h - heights[0]),
                  vertical_speed_m_s=float(vertical[i]), lift_onset=bool(up[i]), lower_onset=bool(down[i])) for i, h in enumerate(heights)],
            "height/rise: m; vertical speed: m/s", "derived from recorded simulator ground truth",
            frame="MuJoCo world, right-handed Z-up", thresholds=dict(excursion_m=.02), state_index=offset)
    provenance = dict(version=VERSION, source_sequence=sequence.name, source_topic="/timeseries",
                      source_sha256=native["source_sha256"], bddl_sha256=native["bddl_sha256"],
                      transform_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                      timestamp_sha256=sha256(stamps.tobytes()).hexdigest(), samples=len(rows),
                      alignment="original source index; observations post-action; simulator state from original indexed state",
                      contract_source="LIBERO 8f1084e scripts/create_dataset.py:184-229")
    return stamps, defs, provenance


def enrich(client, name):
    sequence = client.sequence_handler(name)
    if sequence is None or "libero" not in sequence.user_metadata:
        raise ValueError("Native LIBERO recording required")
    try:
        stamps, definitions, provenance = materialize(sequence)
        missing = [name for name in definitions if name not in sequence.topics]
        for topic in definitions.keys() - set(missing):
            meta = sequence.get_topic_handler(topic).user_metadata
            if meta.get("lineage", {}).get("transform_sha256") != provenance["transform_sha256"]:
                raise ValueError("Semantic version already exists with different code; use a new version")
        session = None
        if missing:
            with sequence.update(on_error=SessionLevelErrorPolicy.Delete) as updater:
                session = updater.session_locator
                for name in missing:
                    definition = definitions[name]
                    metadata = {k: v for k, v in definition.items() if k not in ("cls", "rows")}
                    metadata["lineage"] = provenance
                    writer = updater.topic_create(name, metadata=metadata, ontology_type=definition["cls"])
                    if writer is None:
                        raise RuntimeError(f"Cannot create {name}")
                    for stamp, row in zip(stamps, definition["rows"]):
                        writer.push(Message(timestamp_ns=int(stamp), data=definition["cls"](**row)))
            sequence.reload()
        counts = {}
        # Verify persisted rows, types, timestamps and numerical payloads against transformation inputs.
        for topic, definition in definitions.items():
            actual = list(sequence.get_topic_handler(topic).get_data_streamer())
            if len(actual) != len(stamps):
                raise RuntimeError(f"Persisted sample count mismatch: {topic}")
            for i, message in enumerate(actual):
                expected = definition["cls"](**definition["rows"][i]).model_dump(mode="json")
                if message.timestamp_ns != int(stamps[i]) or payload(message) != expected:
                    raise RuntimeError(f"Persisted semantic row differs: {topic} sample {i}")
            counts[topic] = len(actual)
        return dict(name=sequence.name, status="Verified", samples=len(stamps), topics=counts,
                    added=len(missing), session=session, lineage=provenance)
    finally:
        sequence.close()
