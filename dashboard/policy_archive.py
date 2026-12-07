"""Publish a policy-generated HDF5 through Alchemy, then verify its native streams."""

import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import h5py
import numpy as np
from mosaicolabs import CompressedImage, MosaicoClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from libero_native.ingest import (
    AdapterRegistry,
    CameraAdapter,
    DatasetRegistry,
    LiberoPlugin,
    ManipulationRunner,
    StepAdapter,
)


def publish(source, host, port):
    with h5py.File(source) as h5:
        data = h5["data"]
        manifest = json.loads(data.attrs["policy_run"])
        if not manifest.get("verified_geoms"):
            raise ValueError("The recording has no verified simulator fixture transforms")
        # Mosaico uses dots as metadata path separators. Keep module names as individual keys.
        manifest["code_sha256"] = {
            Path(name).stem: digest for name, digest in manifest["code_sha256"].items()
        }
        bddl = source.parent / Path(data.attrs["bddl_file_name"]).name
        bddl.write_text(data.attrs["bddl_text"], encoding="utf-8")
        terminal = data["rollout_0/states"][-1]
        base = ET.fromstring(data["rollout_0"].attrs["model_file"]).find(".//body[@name='robot0_base']")
        base_height = float(base.get("pos", "0 0 0.912").split()[2]) if base is not None else 0.912

    class PolicyRecording(LiberoPlugin):
        def create_ingestion_plan(self, address):
            plan = super().create_ingestion_plan(address)
            plan.sequence_metadata["policy_run"] = manifest
            plan.sequence_metadata["libero"]["source_suite"] = manifest["suite"]
            return plan

    plugin = PolicyRecording(source, bddl, "rollout_0")
    name = plugin.create_ingestion_plan(source / "rollout_0").sequence_name
    DatasetRegistry().register(plugin)
    for adapter in (StepAdapter, CameraAdapter):
        AdapterRegistry().register(adapter)
    counts, moments = {}, {}
    with MosaicoClient.connect(host, port) as client:
        if name not in client.list_sequences():
            report = ManipulationRunner(host=host, port=port).ingest_root(
                source, client, selected_plugin_id=plugin.dataset_id
            )
            if report.failed or report.status in ("failed", "interrupted"):
                raise ValueError(f"Alchemy could not commit the policy recording: {report}")
        sequence = client.sequence_handler(name)
        if sequence is None:
            raise ValueError("Mosaico did not return the published sequence")
        try:
            if sequence.user_metadata["policy_run"]["id"] != manifest["id"]:
                raise ValueError("Archived policy identity mismatch")
            for topic in (
                "/timeseries",
                "/observation/images/agentview_rgb",
                "/observation/images/eye_in_hand_rgb",
            ):
                count = 0
                for msg in sequence.get_topic_handler(topic).get_data_streamer():
                    if msg.timestamp_ns != round(count * 1e9 / manifest["fps"]):
                        raise ValueError(f"Unexpected timestamp in {topic}")
                    if topic == "/timeseries":
                        payload = msg.data.model_dump()
                        step = payload.get("raw_data", payload)
                        gripper = step["action"][6]
                        if gripper > 0:
                            moments.setdefault("first_close", count)
                        elif gripper < 0 and "first_close" in moments:
                            moments.setdefault("first_reopen", count)
                    count += 1
                if count != manifest["steps"]:
                    raise ValueError(f"Expected {manifest['steps']} samples in {topic}, read {count}")
                if topic == "/timeseries":
                    if not np.array_equal(terminal, step["states"]):
                        raise ValueError("Archived final state differs from the simulator")
                    if manifest["success"] and step["done"]:
                        moments["goal"] = count - 1
                elif not msg.get_data(CompressedImage).data:
                    raise ValueError(f"Missing terminal camera frame in {topic}")
                counts[topic] = count
        finally:
            sequence.close()
    return dict(
        sequence=name,
        source_sha256=plugin.digest,
        verified_samples=counts,
        base_height=base_height,
        moments=moments,
    )


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        source = Path(temp) / "trajectory.h5"
        with source.open("wb") as file:
            shutil.copyfileobj(sys.stdin.buffer, file)
        print("POLICY_RESULT=" + json.dumps(publish(source, sys.argv[1], int(sys.argv[2]))))
