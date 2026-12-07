"""Recreate and verify the four-suite demo-0 archive in Mosaico."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "dashboard")]

from policy_runs import NO_WINDOW, atomic_text, launch_gate, utc
from remote import DATASET, REVISION

SUITES = {
    "libero_spatial": "Spatial",
    "libero_object": "Object",
    "libero_goal": "Goal",
    "libero_10": "Long",
}


def load_manifest():
    manifest = json.loads((ROOT / "deploy/archive.json").read_text(encoding="utf-8"))
    suites = json.loads((ROOT / "dashboard/libero_suites.json").read_text(encoding="utf-8"))
    expected_tasks = {(suite, task) for suite in SUITES for task in suites[suite]}
    tasks = [(row["suite"], row["task"]) for row in manifest["recordings"]]
    with (ROOT / "libero_native/semantic.py").open("rb") as source:
        transform = file_digest(source, "sha256").hexdigest()
    if set(tasks) != expected_tasks or len(tasks) != len(expected_tasks):
        raise ValueError("The manifest must cover each of the 40 showcase tasks exactly once")
    if (manifest["dataset"], manifest["bddl_revision"], manifest["demo"], manifest["transform_sha256"]) != (
        DATASET, REVISION, "demo_0", transform
    ):
        raise ValueError("The manifest does not match the studio's LIBERO sources and semantic transformation")
    return manifest


def seed_record(record, manifest, host, port):
    from mosaicolabs import MosaicoClient
    from libero_native.semantic import enrich

    request = {
        "view": "remote_import", "suite": record["suite"], "task": record["task"],
        "demo": manifest["demo"], "host": host, "port": port, "expected": record,
        "dataset_revision": manifest["dataset_revision"],
    }
    # Alchemy's adapter registry is process-wide. Import each task in a fresh process.
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "dashboard/remote.py")],
        input=json.dumps(request), text=True, capture_output=True, timeout=1800,
        creationflags=NO_WINDOW,
    )
    if result.returncode:
        lines = (result.stdout + result.stderr).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "The LIBERO import failed")
    with MosaicoClient.connect(host, port) as client:
        verification = enrich(client, record["name"])
    if (verification["samples"] != record["samples"]
        or len(verification["topics"]) != record["semantic_topics"]
        or verification["lineage"]["timestamp_sha256"] != record["timestamp_sha256"]):
        raise ValueError(f"{record['name']} differs from the verified semantic archive")


def seed(manifest, host, port, output):
    records = manifest["recordings"]
    progress = output / "progress.json"
    state = json.loads(progress.read_text(encoding="utf-8")) if progress.is_file() else {}
    lock, done = Lock(), Event()

    def save():
        with lock:
            rows = [
                "# LIBERO Studio archive import",
                "",
                f"Last refresh {utc()}. Verified means the source identity and semantic readback matched the local showcase manifest.",
                "",
                "| Suite | Task | demo_0 status | Samples | Semantic topics |",
                "| --- | --- | --- | ---: | ---: |",
            ]
            for record in records:
                status = state.get(record["name"], "Pending")
                samples = record["samples"] if status == "Verified" else "—"
                topics = record["semantic_topics"] if status == "Verified" else "—"
                rows.append(f"| {SUITES[record['suite']]} | {record['task']} | {status} | {samples} | {topics} |")
            atomic_text(progress, json.dumps(state, indent=2) + "\n")
            atomic_text(output / "updates_table.md", "\n".join(rows) + "\n")

    def heartbeat():
        while not done.wait(60):
            save()

    failures = []
    save()
    watcher = Thread(target=heartbeat, daemon=True)
    watcher.start()
    try:
        for record in records:
            name = record["name"]
            with lock:
                state[name] = "Importing or verifying"
            save()
            try:
                seed_record(record, manifest, host, port)
                status = "Verified"
            except Exception as error:
                status = "Failed"
                failures.append(name)
                print(f"{name}: {error}", file=sys.stderr, flush=True)
            with lock:
                state[name] = status
            save()
            print(f"{name}: {status}", flush=True)
    finally:
        done.set()
        watcher.join()
        save()
    if failures:
        raise SystemExit(f"{len(failures)} of {len(records)} tasks failed archive verification")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="mosaicod")
    parser.add_argument("--port", type=int, default=6726)
    parser.add_argument("--output", type=Path, default=Path("/reports"))
    args = parser.parse_args()
    manifest = load_manifest()
    args.output.mkdir(parents=True, exist_ok=True)
    with launch_gate(args.output):
        seed(manifest, args.host, args.port, args.output)


if __name__ == "__main__":
    main()
