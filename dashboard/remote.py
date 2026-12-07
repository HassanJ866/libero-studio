"""On-demand original LIBERO sources, materialized through the Alchemy plugin."""
import contextlib
import hashlib
import json
from pathlib import Path
from shutil import copyfileobj
import subprocess
import sys
import tempfile
from urllib.parse import quote
from urllib.request import urlopen

REVISION = "8f1084e3132a39270c3a13ebe37270a43ece2a01"
DATASET = "yifengzhu-hf/LIBERO-datasets"

def validate(suite, task):
    suites = json.loads(Path(__file__).with_name("libero_suites.json").read_text())
    if task not in suites.get(suite, []):
        raise ValueError("Unknown LIBERO suite/task")

@contextlib.contextmanager
def source(suite, task, *, dataset_revision="main"):
    import fsspec
    import h5py
    validate(suite, task)
    url = f"https://huggingface.co/datasets/{DATASET}/resolve/{dataset_revision}/{suite}/{quote(task)}_demo.hdf5"
    # Resolve signed redirects afresh, then read HDF5 blocks as requested.
    with urlopen(url, timeout=90) as response:
        resolved = response.url
    # Keep at most 64 MiB of source blocks in memory. A disk-backed mapping
    # can reserve the full multi-gigabyte HDF5 on a non-sparse filesystem.
    fs = fsspec.filesystem("http")
    with fs.open(resolved, "rb", block_size=4 * 1024 * 1024,
                 cache_type="blockcache", cache_options={"maxblocks": 16}) as stream:
        with h5py.File(stream, "r") as file:
            yield file, url

def demos(suite, task):
    validate(suite, task)
    cache = Path.home() / ".cache" / "mosaico-libero" / "remote" / suite / task / "demos.json"
    if cache.exists():
        return json.loads(cache.read_text())
    with source(suite, task) as (file, _):
        result = sorted(file["data"], key=lambda key: int(key.split("_")[-1]))
    cache.write_text(json.dumps(result))
    return result

def materialize(suite, task, demo, root, *, dataset_revision="main", original=False):
    import h5py
    local = root / (task + "_demo.hdf5")
    with source(suite, task, dataset_revision=dataset_revision) as (remote, url):
        if demo not in remote["data"]:
            raise ValueError(f"Unknown demonstration: {demo}")
        if not original:
            with h5py.File(local, "w") as output:
                data = output.create_group("data")
                for key, value in remote["data"].attrs.items():
                    data.attrs[key] = value
                remote.copy(remote["data"][demo], data, name=demo)
    if original:
        # A few local demo-0 recordings were imported directly from full
        # source files. Keep those exact identities while selecting demo_0.
        with urlopen(url, timeout=120) as response, local.open("wb") as target:
            copyfileobj(response, target, length=1024 * 1024)
    bddl = root / (task + ".bddl")
    with urlopen(f"https://raw.githubusercontent.com/Lifelong-Robot-Learning/LIBERO/{REVISION}/libero/libero/bddl_files/{suite}/{quote(task)}.bddl", timeout=60) as response:
        bddl.write_bytes(response.read())
    return local, bddl, url


def verify_identity(name, metadata, expected):
    if name != expected["name"]:
        raise ValueError(f"Expected {expected['name']}, found {name}")
    for field in ("source_sha256", "bddl_sha256", "samples"):
        if metadata.get(field) != expected[field]:
            raise ValueError(f"{name} differs from the verified archive ({field})")


def ingest(request, *, expected=None, dataset_revision="main"):
    suite, task, demo = (request[key] for key in ("suite", "task", "demo"))
    validate(suite, task)
    from mosaicolabs import MosaicoClient
    from library import library
    with MosaicoClient.connect(request["host"], request["port"]) as client:
        for recording in library(client)["recordings"]:
            if recording["native"] and (recording["suite"], recording["task"], recording["demo"]) == (suite, task, demo):
                if expected is not None:
                    sequence = client.sequence_handler(recording["name"])
                    try:
                        verify_identity(recording["name"], sequence.user_metadata["libero"], expected)
                    finally:
                        sequence.close()
                return {"name":recording["name"]}
    with tempfile.TemporaryDirectory(prefix="libero-demand-") as directory:
        original = expected is not None and expected.get("source_format") == "original_hdf5"
        local, bddl, url = materialize(suite, task, demo, Path(directory),
                                      dataset_revision=dataset_revision, original=original)
        # Record the immutable identity of the materialized episode in Mosaico.
        from mosaicolabs import MosaicoClient
        from mosaico_alchemy.manipulation.adapters.registry import AdapterRegistry
        from mosaico_alchemy.manipulation.datasets.registry import DatasetRegistry
        from mosaico_alchemy.manipulation.runner.runner import ManipulationRunner
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from libero_native.ingest import LiberoPlugin, StepAdapter, CameraAdapter
        plugin = LiberoPlugin(local, bddl, demo)
        original_plan = plugin.create_ingestion_plan
        def plan(address):
            result = original_plan(address)
            if expected is not None:
                verify_identity(result.sequence_name, result.sequence_metadata["libero"], expected)
            result.sequence_metadata["libero"].update(source_url=url, source_suite=suite,
                source_demo=demo, materialization="original HDF5 file" if original else "selected original HDF5 demo",
                bddl_revision=REVISION)
            return result
        plugin.create_ingestion_plan = plan
        DatasetRegistry().register(plugin)
        for adapter in (StepAdapter, CameraAdapter):
            AdapterRegistry().register(adapter)
        with MosaicoClient.connect(request["host"], request["port"]) as client:
            report = ManipulationRunner(host=request["host"], port=request["port"]).ingest_root(
                local, client, selected_plugin_id=plugin.dataset_id)
            if report.failed or report.status in ("failed", "interrupted"):
                raise RuntimeError("Alchemy import failed")
            name = f"libero_native_{task}_{plugin.digest[:8]}_{demo}"
            sequence = client.sequence_handler(name)
            sequence.close()
        return {"name": name}

if __name__ == "__main__":
    request = json.load(sys.stdin)
    try:
        if request["view"] == "remote_demos":
            result = demos(request["suite"], request["task"])
        else:
            result = ingest(request, expected=request.get("expected"),
                            dataset_revision=request.get("dataset_revision", "main"))
        print("REMOTE_RESULT=" + json.dumps(result))
    except Exception as error:
        print("REMOTE_ERROR=" + str(error))
        raise SystemExit(1)
