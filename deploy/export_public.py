"""Export the verified LIBERO showcase from the native Mosaico archive."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct
import sys
import time
from urllib.parse import quote
from xml.etree import ElementTree

ROOT = Path.cwd()
sys.path[:0] = [str(ROOT), str(ROOT / "dashboard")]

from mosaicolabs import CompressedImage, MosaicoClient
from libero_native.semantic import PREFIX, payload
from policy_runs import COLLECTION, MODELS, SUITES, atomic_text
from workbench import FIELDS, PRESETS, Workbench, encoded, flatten, search, slice_data

CAMERAS = "/observation/images/"
METADATA = ("units", "origin", "frame", "thresholds", "state_index", "description",
            "orientation_audit_max_error", "image_convention")


def write(path, data):
    atomic_text(path, json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


def topic_info(topic, handler):
    metadata = handler.user_metadata or {}
    return dict(name=topic, ontology=handler.ontology_tag, schema=str(handler.ontology_schema),
                metadata={key: metadata[key] for key in (*METADATA, "lineage") if key in metadata},
                storage_bytes=handler.total_size_bytes, start_ns=str(handler.timestamp_ns_min),
                end_ns=str(handler.timestamp_ns_max))


def export_episode(client, entry, identity, manifest, directory):
    name = entry["name"]
    base = directory / "episodes"
    base.mkdir(exist_ok=True)
    sequence = client.sequence_handler(name)
    if sequence is None:
        raise ValueError(f"{name} is missing from Mosaico")
    try:
        native = sequence.user_metadata["libero"]
        for key in ("source_sha256", "bddl_sha256", "samples"):
            if native[key] != identity[key]:
                raise ValueError(f"{name}: source {key} mismatch")
        if native["demo"] != manifest["demo"]:
            raise ValueError(f"{name}: unexpected demonstration")
        source_url = (f'https://huggingface.co/datasets/{manifest["dataset"]}/resolve/'
                      f'{manifest["dataset_revision"]}/{entry["suite"]}/{quote(entry["task"])}_demo.hdf5')
        public = {key: native[key] for key in ("source_sha256", "bddl_sha256", "bddl", "demo", "fps", "samples",
                                              "goal", "task", "image_convention", "intervals_json")}
        public["source_url"] = source_url
        model = native["model_xml"]
        xml = ElementTree.fromstring(model)
        robot = xml.find(".//body[@name='robot0_base']")
        # The viewer needs the recorded base height and an identity for scene reuse.
        # Source asset paths in the full XML are machine-specific.
        position = robot.get("pos", "0 0 .912") if robot is not None else "0 0 .912"
        model_sha = hashlib.sha256(model.encode()).hexdigest()
        public["model_xml"] = f'<mujoco model="{model_sha}"><worldbody><body name="robot0_base" pos="{position}"/></worldbody></mujoco>'
        columns, streams, cameras, schemas = {}, {}, {}, []
        timestamps = None
        for topic in sorted(sequence.topics):
            if topic != "/timeseries" and not topic.startswith((PREFIX + "/", CAMERAS)):
                continue
            handler = sequence.get_topic_handler(topic)
            info = topic_info(topic, handler)
            schemas.append(info)
            stream = handler.get_data_streamer()
            if topic.startswith(CAMERAS):
                view = topic.removeprefix(CAMERAS)
                frames = []
                asset = base / (entry["id"] + "-" + view + ".frames")
                with asset.open("wb") as target:
                    for message in stream:
                        frame = message.get_data(CompressedImage)
                        frames.append([str(message.timestamp_ns), target.tell(), len(frame.data), frame.format.value.lower()])
                        target.write(frame.data)
                cameras[topic] = dict(file=f"episodes/{asset.name}", frames=frames)
                continue
            if topic.startswith(PREFIX + "/"):
                lineage = info["metadata"].get("lineage", {})
                for key in ("source_sha256", "bddl_sha256", "timestamp_sha256", "samples"):
                    if lineage.get(key) != identity[key]:
                        raise ValueError(f"{name}: {topic} lineage mismatch for {key}")
                if lineage.get("transform_sha256") != manifest["transform_sha256"]:
                    raise ValueError(f"{name}: {topic} transform mismatch")
            rows = [[str(message.timestamp_ns), payload(message)] for message in stream]
            stamps = [stamp for stamp, _ in rows]
            digest = hashlib.sha256(b"".join(struct.pack("<q", int(stamp)) for stamp in stamps)).hexdigest()
            if len(stamps) != identity["samples"] or digest != identity["timestamp_sha256"]:
                raise ValueError(f"{name}: {topic} timestamp mismatch")
            if timestamps is not None and timestamps != stamps:
                raise ValueError(f"{name}: {topic} is out of sync")
            timestamps = stamps
            streams[topic] = [[stamp, json.dumps(row, separators=(",", ":"), allow_nan=False)] for stamp, row in rows]
            fields = [field for field in FIELDS if topic == field["topic"] or
                      (field["topic"].endswith("*") and topic.startswith(field["topic"][:-1]))]
            if fields:
                shaped = [flatten(row) for _, row in rows]
                columns[topic] = {field["id"]: [row[field["path"]] for row in shaped] for field in fields}
        if (len(cameras) != 2 or any([row[0] for row in camera["frames"]] != timestamps for camera in cameras.values())
                or len(columns) != identity["semantic_topics"]):
            raise ValueError(f"{name}: both cameras and all semantic topics must align with the raw timestamps")
        output = base / (entry["id"] + ".json")
        write(output, dict(name=name, source=public, streams=streams, topics=schemas, cameras=cameras))
        return dict(stamps=timestamps, topics=columns)
    finally:
        sequence.close()


def reference(bench, destination):
    cases = []
    for preset in PRESETS:
        request = dict(conditions=preset["conditions"], minimum=preset["minimum"], gap=.051)
        result = search(bench.client, request, bench.archive["recordings"])
        cases.append(dict(id=preset["id"], query=request, windows=result["windows"]))
    for label, criteria in (
        ("scoped", dict(suite="libero_goal", conditions=[dict(field="reward", op="eq", value=1)])),
        ("combined", dict(conditions=[dict(field="joint3", op="lt", value=-2.25),
                                      dict(field="gripper", op="lt", value=0)], gap=.11)),
        ("threshold", dict(conditions=[dict(field="speed", op="geq", value=15),
                                       dict(field="magnitude", op="leq", value=.3)], minimum=.15)),
        ("count-and-rate", dict(conditions=[dict(field="reward", op="gt", value=0, aggregate="count"),
                                            dict(field="speed", op="geq", value=0, aggregate="rate")])),
    ):
        result = search(bench.client, criteria, bench.archive["recordings"])
        cases.append(dict(id=label, query=criteria, windows=result["windows"]))
    selection = {key: cases[0]["windows"][0][key] for key in ("name", "start_ns", "end_ns")}
    selection["topics"] = [PREFIX + "/command", CAMERAS + "agentview_rgb", CAMERAS + "eye_in_hand_rgb"]
    result = slice_data(bench.client, selection, export=True)
    import base64
    import zipfile
    with zipfile.ZipFile(BytesIO(base64.b64decode(result["archive"]))) as zipped:
        checksums = json.loads(zipped.read("sha256.json"))
    write(destination, dict(cases=cases, clip=selection, clip_manifest=result["manifest"], checksums=checksums))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="mosaicod")
    parser.add_argument("--port", type=int, default=6726)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    data = output / "data"
    data.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(args.manifest.read_text())
    records = {row["name"]: row for row in manifest["recordings"]}
    completed = set()

    def report(stage):
        rows = ["# Public LIBERO Studio archive", "", "Updated " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
                "", stage, "", "| Suite | Task | Native source | Samples | Semantic topics |",
                "| --- | --- | --- | ---: | ---: |"]
        for name, row in records.items():
            state = "Verified" if name in completed else "Pending"
            rows.append(f'| {row["suite"]} | {row["task"]} | {state} | {row["samples"]} | {row["semantic_topics"]} |')
        atomic_text(output / "updates_table.md", "\n".join(rows) + "\n")

    report("Reading the Mosaico catalog.")
    with MosaicoClient.connect(args.host, args.port) as client:
        bench = Workbench(client)
        catalog = bench.run({"action": "catalog"})
        if {row["name"] for row in catalog["recordings"]} != set(records):
            raise ValueError("The live demo library differs from the verified manifest")
        index = {}
        for entry in catalog["recordings"]:
            identity = records[entry["name"]]
            entry["id"] = str(len(index))
            index[entry["name"]] = export_episode(client, entry, identity, manifest, data)
            completed.add(entry["name"])
            report("Reading verified semantic streams and both original camera streams.")
        reference(bench, output / "native-reference.json")
        runs = json.loads(args.runs.read_text())
        for item in runs:
            sequence = client.sequence_handler(item["sequence"])
            if sequence is None:
                raise ValueError(f'Missing archived policy replay {item["sequence"]}')
            try:
                native = sequence.user_metadata["libero"]
                if native["samples"] != item["steps"] or native["demo"] != "rollout_0":
                    raise ValueError("Stored rollout differs from its manifest")
                item["source_sha256"] = native["source_sha256"]
            finally:
                sequence.close()
        catalog.update(format_version=1, source=manifest,
                       policies=dict(models=list(MODELS.values()), collection=COLLECTION, suites=SUITES, runs=runs))
        write(data / "catalog.json", catalog)
        write(data / "search.json", index)
        report("Native archive export complete. Exact search windows and clip checksums recorded.")
        print(f"Verified {len(index)} demonstrations and {len(runs)} archived policy runs.", flush=True)


if __name__ == "__main__":
    main()
