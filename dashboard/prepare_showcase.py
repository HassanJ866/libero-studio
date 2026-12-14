"""Warm and verify all replay assets through the running studio, without a console."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlencode
from urllib.request import urlopen

OUTPUT = Path(__file__).resolve().parent / "runs" / "showcase"
OUTPUT.mkdir(parents=True, exist_ok=True)
PATH = OUTPUT / "media_progress.json"
state = json.loads(PATH.read_text()) if PATH.exists() else {}
lock = threading.Lock()
done = threading.Event()
BASE = "http://127.0.0.1:8771"


def save():
    with lock:
        rows = ["# Mosaico LIBERO demo preparation", "", "Last verified-artifact refresh: " + datetime.now(timezone.utc).isoformat(), "",
                "Each resource is read through the live studio and checked for its binary format. Original imports and semantic enrichment remain separate, preserved artifacts.", "",
                "| Suite | Task | 3D replay | Scene video | Wrist video |", "|---|---|---|---|---|"]
        for record in recordings:
            entry = state.get(record["name"], {})
            cells = [entry.get(view, {}).get("status", "Pending") for view in ("scene", "scene_video", "wrist_video")]
            rows.append("| " + " | ".join([record["suite"], record["task"], *cells]) + " |")
        for path, content in ((PATH, json.dumps(state, indent=2)), (OUTPUT / "updates_table.md", "\n".join(rows)+"\n")):
            pending = path.with_suffix(".tmp")
            pending.write_text(content, encoding="utf-8")
            pending.replace(path)


def heartbeat():
    while not done.wait(60):
        save()


def prepare(record):
    for key, view, extra in (("scene", "scene", {}), ("scene_video", "video", dict(topic="/observation/images/agentview_rgb")), ("wrist_video", "video", dict(topic="/observation/images/eye_in_hand_rgb"))):
        if state.get(record["name"], {}).get(key, {}).get("status") == "Verified":
            continue
        with lock:
            state.setdefault(record["name"], {})[key] = dict(status="Preparing")
        save()
        for attempt in range(2):
            try:
                start = time.perf_counter()
                url = BASE + "/api/" + view + "?" + urlencode(dict(name=record["name"], **extra))
                with urlopen(url, timeout=360) as response:
                    header = response.read(32)
                    assert (header[:4] == b"glTF") if view == "scene" else (header[4:8] == b"ftyp"), "Invalid media format"
                    size = len(header)
                    while chunk := response.read(65536):
                        size += len(chunk)
                result = dict(status="Verified", bytes=size, elapsed_s=round(time.perf_counter()-start, 2))
                break
            except Exception as error:
                result = dict(status="Failed", error=str(error))
                time.sleep(2)
        with lock:
            state[record["name"]][key] = result
        save()


if __name__ == "__main__":
    with urlopen(BASE + "/api/library", timeout=90) as response:
        recordings = json.load(response)["recordings"]
    save()
    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(prepare, recordings))
    finally:
        done.set()
        save()
    from prepare_review_group import main as prepare_review_group
    prepare_review_group()
