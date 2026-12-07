"""Resumable semantic enrichment; every displayed count is read back from Mosaico."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import threading

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "runs" / "semantic-v1"
OUTPUT.mkdir(parents=True, exist_ok=True)
STATE = OUTPUT / "progress.json"
lock = threading.Lock()
state = json.loads(STATE.read_text()) if STATE.exists() else {}
tasks = json.loads((ROOT / "libero_suites.json").read_text())
finished = threading.Event()


def save():
    with lock:
        now = datetime.now(timezone.utc).isoformat()
        rows = ["# LIBERO semantic v1 enrichment", "", f"Last artifact refresh: {now}", "",
                "Original recordings are preserved. Verified means every semantic row was read back and compared with its source transformation.", "",
                "| Suite | Task | Status | Verified samples per topic | Typed topics |", "|---|---|---|---:|---:|"]
        for suite, names in tasks.items():
            if suite == "libero_90":
                continue
            for task in names:
                entry = state.get(suite + "/" + task, {})
                rows.append(f"| {suite} | {task} | {entry.get('status', 'Pending')} | {entry.get('samples', 'Pending')} | {len(entry['topics']) if 'topics' in entry else 'Pending'} |")
        for path, content in ((STATE, json.dumps(state, indent=2)), (OUTPUT / "updates_table.md", "\n".join(rows) + "\n")):
            temp = path.with_suffix(".tmp")
            temp.write_text(content, encoding="utf-8")
            temp.replace(path)


def heartbeat():
    while not finished.wait(60):
        save()


def call(code):
    proc = subprocess.run(["docker", "exec", "-i", "mosaico-libero-client", "python", "-B", "-c", code],
                          capture_output=True, text=True, timeout=600,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    with (OUTPUT / "enrichment.log").open("a", encoding="utf-8") as log:
        log.write(proc.stdout + proc.stderr + "\n")
    if proc.returncode:
        raise RuntimeError(proc.stderr[-1600:] or proc.stdout[-1600:])
    return json.loads(proc.stdout.splitlines()[-1])


def main():
    save()
    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        recordings = call("import sys,json;sys.path[:0]=['/repo','/repo/dashboard'];from mosaicolabs import MosaicoClient;from library import library;\nwith MosaicoClient.connect('mosaicod',6726) as c: print(json.dumps(library(c)['recordings']))")
        for row in recordings:
            key = row["suite"] + "/" + row["task"]
            if state.get(key, {}).get("status") == "Verified":
                continue
            state[key] = dict(status="Enriching and verifying", name=row["name"])
            save()
            try:
                state[key] = call("import sys,json;sys.path[:0]=['/repo','/repo/dashboard'];from mosaicolabs import MosaicoClient;from libero_native.semantic import enrich;\nwith MosaicoClient.connect('mosaicod',6726) as c: print(json.dumps(enrich(c," + repr(row["name"]) + ")))")
            except Exception as error:
                state[key] = dict(status="Failed", error=str(error), name=row["name"])
            save()
    finally:
        finished.set()
        save()


if __name__ == "__main__":
    main()
