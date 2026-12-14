"""Native LIBERO HDF5 plugin for the Mosaico-Alchemy manipulation runner."""
import argparse
from functools import partial
import hashlib
import json
from pathlib import Path
import re

import h5py
import numpy as np
from PIL import Image
from mosaicolabs import CompressedImage, Message, MosaicoClient, MosaicoType, Serializable
from mosaico_alchemy.manipulation.adapters.base import BaseAdapter
from mosaico_alchemy.manipulation.adapters.registry import AdapterRegistry
from mosaico_alchemy.manipulation.contracts import SequenceDescriptor, TopicDescriptor
from mosaico_alchemy.manipulation.datasets.registry import DatasetRegistry
from mosaico_alchemy.manipulation.runner.runner import ManipulationRunner


class LiberoStep(Serializable):
    action: MosaicoType.list_(MosaicoType.float64)
    robot_states: MosaicoType.list_(MosaicoType.float64)
    states: MosaicoType.list_(MosaicoType.float64)
    joint_states: MosaicoType.list_(MosaicoType.float64)
    gripper_states: MosaicoType.list_(MosaicoType.float64)
    ee_states: MosaicoType.list_(MosaicoType.float64)
    ee_pos: MosaicoType.list_(MosaicoType.float64)
    ee_ori: MosaicoType.list_(MosaicoType.float64)
    reward: MosaicoType.uint8
    done: MosaicoType.uint8


class StepAdapter(BaseAdapter):
    adapter_id = "libero.step"
    __msco_ontology_type__ = LiberoStep

    @classmethod
    def translate(cls, payload):
        return Message(timestamp_ns=payload["ns"], data=LiberoStep(**payload["step"]))


class CameraAdapter(BaseAdapter):
    adapter_id = "libero.rgb"
    __msco_ontology_type__ = CompressedImage

    @classmethod
    def translate(cls, payload):
        return Message(timestamp_ns=payload["ns"], data=CompressedImage.from_image(Image.fromarray(payload["rgb"])))


FIELDS = {"action": "actions", "states": "states", "robot_states": "robot_states",
          "reward": "rewards", "done": "dones", **{k: "obs/" + k for k in
          ("joint_states", "gripper_states", "ee_states", "ee_pos", "ee_ori")}}
CAMERAS = ("agentview_rgb", "eye_in_hand_rgb")
SPEED_LIMIT = 0.02  # metres/second
MIN_SECONDS = 0.5


def parse_bddl(text):
    """Read balanced S-expressions, retaining the complete goal including nesting."""
    root = []
    stack = [root]
    for token in re.findall(r"\(|\)|[^\s()]+", re.sub(r";[^\n]*", "", text)):
        if token == "(":
            node = []
            stack[-1].append(node)
            stack.append(node)
        elif token == ")":
            if len(stack) == 1:
                raise ValueError("Unexpected closing BDDL parenthesis")
            stack.pop()
        else:
            stack[-1].append(token)
    if len(stack) != 1 or len(root) != 1 or root[0][0] != "define":
        raise ValueError("Expected a single BDDL definition")
    sections = {s[0]: s[1:] for s in root[0][1:] if isinstance(s, list) and s}
    def render(node):
        return "(" + " ".join(map(render, node)) + ")" if isinstance(node, list) else node
    goal, = sections[":goal"]
    return render(goal), " ".join(sections[":language"])


def low_motion(positions, fps):
    """Consecutive finite EE translation speeds <= limit; endpoints are frame indices."""
    speeds = np.linalg.norm(np.diff(positions, axis=0), axis=1) * fps
    slow = np.isfinite(speeds) & (speeds <= SPEED_LIMIT)
    edges = np.diff(np.r_[False, slow, False].astype(int))
    return [{"start": int(a), "end": int(b), "peak_mm_s": float(max(speeds[a:b]) * 1000)}
            for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1))
            if (b - a) / fps >= MIN_SECONDS]


def records(address, fps, camera=None):
    # Alchemy passes the same logical address from discovery to each topic reader.
    with h5py.File(address.parent, "r") as file:
        demo = file["data"][address.name]
        if camera:
            for index, rgb in enumerate(demo["obs"][camera]):
                yield {"ns": round(index * 1e9 / fps), "rgb": rgb}
        else:
            arrays = {key: demo[path][:] for key, path in FIELDS.items()}
            for index in range(len(arrays["action"])):
                yield {"ns": round(index * 1e9 / fps),
                       "step": {key: values[index].tolist() for key, values in arrays.items()}}


def count(address):
    with h5py.File(address.parent, "r") as file:
        return len(file["data"][address.name]["actions"])


class LiberoPlugin:
    dataset_id = "libero_hdf5"

    def __init__(self, source, bddl, demo=None):
        self.source = source
        self.demo = demo
        self.bddl = bddl
        self.goal, self.task = parse_bddl(bddl.read_text())
        with source.open("rb") as stream:
            self.digest = hashlib.file_digest(stream, "sha256").hexdigest()

    def supports(self, root):
        return root == self.source

    def discover_sequences(self, root):
        with h5py.File(root, "r") as file:
            keys = sorted(file["data"], key=lambda k: int(k.split("_")[-1]))
            if self.demo and self.demo not in keys:
                raise ValueError(f"Unknown demonstration: {self.demo}")
        return [root / key for key in keys if self.demo is None or key == self.demo]

    def create_ingestion_plan(self, address):
        with h5py.File(self.source, "r") as file:
            data = file["data"]
            demo = data[address.name]
            if Path(data.attrs["bddl_file_name"]).name != self.bddl.name:
                raise ValueError("Provided BDDL filename differs from the HDF5 reference")
            env = json.loads(data.attrs["env_args"])
            fps = env["env_kwargs"]["control_freq"]
            n = len(demo["actions"])
            for key in [*FIELDS.values(), *("obs/"+c for c in CAMERAS)]:
                if len(demo[key]) != n:
                    raise ValueError(f"Frame count mismatch: {key}")
            stored_bytes = sum(demo[key].id.get_storage_size() for key in
                               [*FIELDS.values(), *("obs/"+c for c in CAMERAS)])
            intervals = low_motion(demo["obs/ee_pos"][:], fps)
            meta = {"task": self.task, "goal": self.goal, "demo": address.name,
                    "fps": fps, "samples": n, "source_sha256": self.digest,
                    "bddl": self.bddl.name, "bddl_sha256": hashlib.sha256(self.bddl.read_bytes()).hexdigest(),
                    "source_file": self.source.name, "image_convention": str(data.attrs["macros_image_convention"]),
                    "speed_limit_mm_s": SPEED_LIMIT*1000, "min_duration_s": MIN_SECONDS,
                    "interval_count": len(intervals), "intervals_json": json.dumps(intervals),
                    "env_args": data.attrs["env_args"], "init_state": demo.attrs["init_state"].tolist(),
                    "model_xml": demo.attrs["model_file"]}
        topics = [TopicDescriptor("timeseries", LiberoStep, StepAdapter.adapter_id, partial(records, fps=fps), count)]
        for camera in CAMERAS:
            topics.append(TopicDescriptor("observation/images/"+camera, CompressedImage,
                          CameraAdapter.adapter_id, partial(records, fps=fps, camera=camera), count))
        name = f"libero_native_{self.bddl.stem}_{self.digest[:8]}_{address.name}"
        return SequenceDescriptor(sequence_name=name, sequence_metadata={"libero": meta, "estimated_local_size_bytes": stored_bytes}, topic_descriptors=topics)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("bddl", type=Path)
    parser.add_argument("--demo")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=6726)
    args = parser.parse_args()
    plugin = LiberoPlugin(args.source, args.bddl, args.demo)
    DatasetRegistry().register(plugin)
    for adapter in (StepAdapter, CameraAdapter):
        AdapterRegistry().register(adapter)
    with MosaicoClient.connect(args.host, args.port) as client:
        report = ManipulationRunner(host=args.host, port=args.port).ingest_root(
            args.source, client, selected_plugin_id=plugin.dataset_id)
        print(report.status, "ingested", report.ingested, "skipped", report.skipped, "failed", report.failed)
        if report.failed or report.status in ("failed", "interrupted"):
            raise SystemExit(1)
