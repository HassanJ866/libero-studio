"""Keep static LIBERO fixture frames together with each rollout's dynamic MuJoCo states."""

import xml.etree.ElementTree as ET


def capture_scene(domain):
    root = ET.fromstring(domain.model.get_xml())
    model = domain.sim.model
    # LIBERO samples fixture placements directly into mjModel.body_pos/quat at reset.
    # A flattened mjData state contains joint positions and velocities, never these frames.
    for body in root.findall("./worldbody/body"):
        name = body.get("name")
        if not name:
            continue
        index = model.body_name2id(name)
        body.set("pos", " ".join(map(str, model.body_pos[index])))
        for key in ("axisangle", "euler", "xyaxes", "zaxis"):
            body.attrib.pop(key, None)
        body.set("quat", " ".join(map(str, model.body_quat[index])))
    for node in root.iter():
        if "file" in node.attrib:
            node.set("file", node.get("file").replace(chr(92), "/"))
    return ET.tostring(root, encoding="unicode")


def verify_scene(domain, xml, state):
    """Rebuild the browser's full-physics pose and compare every geom in the live simulator."""
    import mujoco
    import numpy as np

    rebuilt = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(rebuilt)
    mujoco.mj_setState(rebuilt, data, state, mujoco.mjtState.mjSTATE_FULLPHYSICS)
    mujoco.mj_forward(rebuilt, data)
    # mj_step can leave derived arrays one substep behind qpos. Forward a copy for a
    # like-for-like comparison without disturbing controller or contact state.
    native = domain.sim.model._model
    live = mujoco.MjData(native)
    mujoco.mj_setState(native, live, state, mujoco.mjtState.mjSTATE_FULLPHYSICS)
    mujoco.mj_forward(native, live)
    np.testing.assert_allclose(data.geom_xpos, live.geom_xpos, atol=1e-7, rtol=0)
    np.testing.assert_allclose(data.geom_xmat, live.geom_xmat, atol=1e-7, rtol=0)
    return int(rebuilt.ngeom)
