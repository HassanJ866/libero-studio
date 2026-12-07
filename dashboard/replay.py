"""Adapt mujoco_vis.py's Mosaico stream → MuJoCo model → viewer pipeline for LIBERO.

The browser receives posed visual meshes. Each pose is computed by mj_forward on
the stored flattened mujoco-py simulation state (time, qpos, qvel, act).
"""
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
import posixpath
import tempfile
from urllib.request import urlopen, Request
import xml.etree.ElementTree as ET

LIBERO = "https://raw.githubusercontent.com/Lifelong-Robot-Learning/LIBERO/8f1084e3132a39270c3a13ebe37270a43ece2a01/libero/libero/assets/"
ROBOSUITE = "https://raw.githubusercontent.com/ARISE-Initiative/robosuite/v1.4.1/robosuite/models/assets/"


def asset(source, cache):
    for marker, base in (("/robosuite/models/assets/", ROBOSUITE), ("/chiliocosm/assets/", LIBERO), ("/libero/assets/", LIBERO)):
        if marker in source:
            relative = posixpath.normpath(source.split(marker, 1)[1])
            if relative.startswith(("/", "..")) or ":" in relative or "\\" in relative:
                raise ValueError("Invalid scene asset path")
            path = cache / ("robosuite-v1.4.1" if base == ROBOSUITE else "libero-8f1084e") / relative
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                with urlopen(Request(base + relative), timeout=60) as res:
                    contents = res.read()
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                    tmp.write(contents)
                Path(tmp.name).replace(path)
            return str(path.resolve())
    raise ValueError("Unrecognized LIBERO scene asset: " + source)


def load_model(xml):
    import mujoco
    root = ET.fromstring(xml)
    nodes = [n for n in root.iter() if "file" in n.attrib]
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = pool.map(partial(asset, cache=Path.home()/".cache"/"mosaico-libero"), [n.attrib["file"] for n in nodes])
        for node, path in zip(nodes, paths):
            node.set("file", path)
    return mujoco.MjModel.from_xml_string(ET.tostring(root, encoding="unicode"))

def build(request):
    import io
    import json
    import struct
    import mujoco
    import numpy as np
    from PIL import Image
    from mosaicolabs import MosaicoClient
    from scipy.spatial.transform import Rotation

    with MosaicoClient.connect(request["host"], request["port"]) as client:
        sequence = client.sequence_handler(request["name"])
        try:
            model = load_model(sequence.user_metadata["libero"]["model_xml"])
            stream = sequence.get_topic_handler("/timeseries").get_data_streamer()
            samples = []
            for msg in stream:
                record = msg.data.model_dump()
                samples.append((msg.timestamp_ns, record.get("raw_data", record)["states"]))
        finally:
            sequence.close()

    mesh_type = mujoco.mjtGeom.mjGEOM_MESH
    plane_type = mujoco.mjtGeom.mjGEOM_PLANE
    box_type = mujoco.mjtGeom.mjGEOM_BOX
    ids = [i for i in range(model.ngeom) if model.geom_group[i] == 1
           and model.geom_type[i] in (mesh_type, plane_type, box_type)]
    data = mujoco.MjData(model)
    positions, rotations = [], []
    spec = mujoco.mjtState.mjSTATE_FULLPHYSICS
    for _, state in samples:
        if len(state) != mujoco.mj_stateSize(model, spec):
            raise ValueError("Recorded state length differs from the compiled scene")
        mujoco.mj_setState(model, data, np.asarray(state, dtype=float), spec)
        mujoco.mj_forward(model, data)
        positions.append(data.geom_xpos[ids].copy())
        rotations.append(Rotation.from_matrix(data.geom_xmat[ids].reshape(-1, 3, 3)).as_quat())
    positions, rotations = np.asarray(positions), np.asarray(rotations)

    if request["view"] == "motion":
        # Same model XML guarantees matching visual nodes. Include static poses:
        # an object can have a different initial placement in every episode.
        tracks = []
        for col, i in enumerate(ids):
            for prop, values in (("position", positions[:, col]), ("quaternion", rotations[:, col])):
                if np.allclose(values, values[0], atol=1e-9, rtol=0):
                    values = values[:1]
                tracks.append([model.geom(i).name, prop, values.astype("<f4")])
        import base64
        return json.dumps([[name, prop, base64.b64encode(values.tobytes()).decode("ascii")]
                           for name, prop, values in tracks], separators=(",", ":")).encode()

    # Binary glTF, with one time axis shared by all animated scene nodes.
    blob = bytearray()
    doc = {key: [] for key in ["bufferViews", "accessors", "materials", "meshes", "textures", "images", "nodes"]}
    doc.update(asset={"version": "2.0"}, scene=0, scenes=[{"nodes": [0]}])
    def buffer_view(payload):
        blob.extend(bytes(-len(blob) % 4))
        doc["bufferViews"].append(dict(buffer=0, byteOffset=len(blob), byteLength=len(payload)))
        blob.extend(payload)
        return len(doc["bufferViews"]) - 1

    def accessor(values):
        array = np.asarray(values, dtype="<f4", order="C")
        width = 1 if array.ndim == 1 else array.shape[1]
        rows = array.reshape(-1, width)
        doc["accessors"].append(dict(bufferView=buffer_view(array.tobytes()), componentType=5126,
                                     count=len(rows), type={1:"SCALAR",2:"VEC2",3:"VEC3",4:"VEC4"}[width],
                                     min=rows.min(axis=0).tolist(), max=rows.max(axis=0).tolist()))
        return len(doc["accessors"]) - 1

    # A looping glTF player wraps at clip duration. Hold the last measured
    # pose for one sample period so its timestamp is inside the clip.
    seconds = [(t-samples[0][0])/1e9 for t,_ in samples]
    last_period = seconds[-1] - seconds[-2] if len(seconds) > 1 else 0.05
    times = accessor([*seconds, seconds[-1] + last_period])
    doc["nodes"].append(dict(name="MuJoCo Z-up to glTF Y-up", rotation=[-2**-0.5,0,0,2**-0.5],
                             children=list(range(1, len(ids)+1))))
    anim = dict(name="Recorded simulator states", channels=[], samplers=[])
    doc["animations"] = [anim]
    textures = {}
    for col, i in enumerate(ids):
        uv = None
        if model.geom_type[i] == mesh_type:
            mesh = model.geom_dataid[i]
            faces = slice(model.mesh_faceadr[mesh], model.mesh_faceadr[mesh]+model.mesh_facenum[mesh])
            vertices = model.mesh_face[faces].reshape(-1) + model.mesh_vertadr[mesh]
            normals = model.mesh_facenormal[faces].reshape(-1) + model.mesh_normaladr[mesh]
            attrib = dict(POSITION=accessor(model.mesh_vert[vertices]), NORMAL=accessor(model.mesh_normal[normals]))
            if model.mesh_texcoordadr[mesh] >= 0:
                uv = model.mesh_texcoord[model.mesh_facetexcoord[faces].reshape(-1)+model.mesh_texcoordadr[mesh]].copy()
                uv[:,1] = 1 - uv[:,1]
        else:
            # MuJoCo plane dimensions and box sizes are half extents.
            half = model.geom_size[i]
            corners = np.array([[-1,-1], [1,-1], [1,1], [-1,-1], [1,1], [-1,1]])
            vertices, normals, uv = [], [], []
            sides = [(2,1)] if model.geom_type[i] == plane_type else [(axis, sign) for axis in range(3) for sign in (1,-1)]
            for axis, sign in sides:
                u,v = (axis+1)%3,(axis+2)%3
                patch = np.zeros((6,3))
                patch[:,axis] = 0 if model.geom_type[i] == plane_type else sign*half[axis]
                patch[:,u], patch[:,v] = sign*corners[:,0]*half[u], corners[:,1]*half[v]
                vertices.extend(patch)
                normals.extend([np.eye(3)[axis]*sign]*6)
                texcoords=(corners+1)/2
                mat=model.geom_matid[i]
                if mat>=0:
                    texcoords=texcoords*model.mat_texrepeat[mat]
                    if model.mat_texuniform[mat]:
                        texcoords=texcoords*2*half[[u,v]]
                uv.extend(texcoords)
            attrib=dict(POSITION=accessor(vertices),NORMAL=accessor(normals))
        material = model.geom_matid[i]
        rgba = model.mat_rgba[material] if material >= 0 else model.geom_rgba[i]
        pbr = dict(baseColorFactor=rgba.tolist(), metallicFactor=0, roughnessFactor=0.8)
        texture = model.mat_texid[material,1] if material >= 0 else -1
        if texture >= 0 and uv is not None:
            attrib["TEXCOORD_0"] = accessor(uv)
            if texture not in textures:
                w,h,c = map(int,(model.tex_width[texture],model.tex_height[texture],model.tex_nchannel[texture]))
                start = model.tex_adr[texture]
                pixels = model.tex_data[start:start+w*h*c].reshape(h,w,c)
                image = Image.fromarray(pixels[::-1]).convert("RGB")
                image.thumbnail((1024,1024))
                packed = io.BytesIO()
                image.save(packed,format="JPEG",quality=88)
                idx = len(doc["images"])
                doc["images"].append(dict(mimeType="image/jpeg",bufferView=buffer_view(packed.getvalue())))
                doc["textures"].append(dict(source=idx))
                textures[texture] = idx
            pbr["baseColorTexture"] = dict(index=textures[texture])
        doc["materials"].append(dict(pbrMetallicRoughness=pbr,doubleSided=True))
        doc["meshes"].append(dict(primitives=[dict(attributes=attrib,material=col)]))
        node = dict(mesh=col,name=model.geom(i).name)
        doc["nodes"].append(node)
        for path, values in (("translation",positions[:,col]),("rotation",rotations[:,col])):
            node[path] = values[0].tolist()
            if np.allclose(values,values[0],atol=1e-9,rtol=0):
                continue
            anim["channels"].append(dict(sampler=len(anim["samplers"]),target=dict(node=col+1,path=path)))
            anim["samplers"].append(dict(input=times,output=accessor(np.concatenate((values, values[-1:]))),interpolation="LINEAR"))
    blob.extend(bytes(-len(blob)%4))
    doc["buffers"]=[dict(byteLength=len(blob))]
    header=json.dumps(doc,separators=(",",":")).encode()
    header+=b" "*(-len(header)%4)
    return (struct.pack("<4sIIII",b"glTF",2,28+len(header)+len(blob),len(header),0x4e4f534a)
            +header+struct.pack("<II",len(blob),0x004e4942)+blob)

if __name__ == "__main__":
    import sys,json
    sys.stdout.buffer.write(build(json.load(sys.stdin)))
