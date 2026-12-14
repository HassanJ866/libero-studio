"""Exercise the running studio against its real 40-task Mosaico archive.

Runs all published examples, checks four-suite scoping and precise slice bounds,
seeds one usable example clip per suite, and validates exported ZIP checksums.
"""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import urllib.error
import urllib.request
import zipfile

BASE = "http://127.0.0.1:8771"
OUTPUT = Path(__file__).resolve().parent / "runs" / "showcase"


def call(action, **params):
    return request("/api/workbench", dict(action=action, **params))


def request(path, body=None):
    headers = {"Content-Type": "application/json"}
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=180) as response:
        return json.load(response)


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    report = dict(started=datetime.now(timezone.utc).isoformat(), examples=[], suites={}, exports=[], checks=[])

    def save():
        temp = OUTPUT / "verification.tmp"
        temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
        temp.replace(OUTPUT / "verification.json")

    data = call("catalog")
    records = data["recordings"]
    by_name = {r["name"]: r for r in records}
    counts = Counter(r["suite"] for r in records)
    assert len(records) == 40 and len(counts) == 4 and set(counts.values()) == {10}, counts
    assert all(r["ready"] and r["thumbnail"] for r in records)
    report["archive"] = dict(recordings=40, suites=dict(counts), steps=sum(r["samples"] for r in records), semantic_topics=sum(r["semantic_topics"] for r in records))
    save()
    examples = {}
    for preset in data["presets"]:
        result = call("search", conditions=preset["conditions"], minimum=preset["minimum"], include_preview=True)
        examples[preset["id"]] = result
        if result["windows"]:
            first = result["windows"][0]
            preview = result["preview"]
            assert preview["name"] == first["name"] and preview["source_sha256"] == by_name[first["name"]]["source_sha256"]
            assert {frame["topic"].rsplit("/", 1)[-1] for frame in preview["frames"]} == {"agentview_rgb", "eye_in_hand_rgb"}
            assert all(frame["timestamp_ns"] == first["start_ns"] for frame in preview["frames"])
        else:
            assert "preview" not in result
        for window in result["windows"]:
            r = by_name[window["name"]]
            assert 0 <= int(window["start_ns"]) < int(window["end_ns"]) <= round(r["samples"] / r["fps"] * 1e9)
        report["examples"].append(dict(id=preset["id"], windows=len(result["windows"]), recordings=result["matched_recordings"], native_calls=result["native_calls"], elapsed_ms=result["elapsed_ms"]))
        print(preset["id"], len(result["windows"]), "windows", flush=True)
        save()
    assert examples["no_reward"]["windows"] == [], "Every imported demo should have its original terminal reward label"
    assert len(examples["reward"]["windows"]) == 40
    assert examples["raised_open"]["windows"] and all(len(w["topics"]) == 2 for w in examples["raised_open"]["windows"])
    assert examples["lower"]["windows"] and all(s["field"]["id"] == "lower" and s["matching_samples"] > 0
                                               for s in examples["lower"]["preview"]["signals"])

    for suite in counts:
        result = call("search", suite=suite, conditions=[dict(field="reward", op="eq", value=1)])
        assert result["searched_recordings"] == 10 and len(result["windows"]) == 10
        assert all(by_name[w["name"]]["suite"] == suite for w in result["windows"])
        report["suites"][suite] = dict(recordings=10, terminal_reward_windows=10)
        # Include the last recorded sample; exclusive clip end must not omit it.
        w = result["windows"][0]
        record = by_name[w["name"]]
        terminal = call("slice", name=w["name"], start_ns=w["start_ns"], end_ns=w["end_ns"], topics=["/semantic/v1/outcome"])
        assert terminal["manifest"]["counts"]["/semantic/v1/outcome"] == 1
        assert terminal["rows"][0]["data"]["reward"] == 1
        assert int(terminal["rows"][0]["timestamp_ns"]) == round(record["duration_s"] * 1e9)

        # Non-grid bounds verify actual temporal slicing, independently of replay seeking.
        topics = ["/semantic/v1/robot/ee_pose", "/semantic/v1/robot/joints", "/observation/images/agentview_rgb", "/observation/images/eye_in_hand_rgb"]
        selection = dict(name=w["name"], start_ns="123000000", end_ns="623000000", topics=topics)
        sliced = call("slice", **selection)
        expected = sum(123_000_000 <= round(i * 1e9 / record["fps"]) < 623_000_000 for i in range(record["samples"]))
        assert set(sliced["manifest"]["counts"].values()) == {expected}
        assert len(sliced["thumbnails"]) == 6
        assert all(123_000_000 <= int(row["timestamp_ns"]) < 623_000_000 for row in sliced["rows"])
        assert sliced["metrics"]["compressed_camera_bytes"] > 0

        # Seed a meaningful lift or release example for the demo, using measured windows.
        candidate = next((x for x in examples["raised_open"]["windows"] if by_name[x["name"]]["suite"] == suite), None)
        if candidate is None:
            candidate = next(x for x in examples["lift"]["windows"] if by_name[x["name"]]["suite"] == suite)
        chosen = by_name[candidate["name"]]
        start = max(0, int(candidate["start_ns"]) - 500_000_000)
        end = min(round(chosen["samples"] / chosen["fps"] * 1e9), start + 2_000_000_000)
        clip = dict(name=candidate["name"], start_ns=str(start), end_ns=str(end), topics=list(dict.fromkeys(topics + candidate["topics"])),
                    title=suite.replace("libero_", "").title() + " · " + chosen["title"], query=examples["raised_open"]["query"] if candidate in examples["raised_open"]["windows"] else examples["lift"]["query"])
        collection = request("/api/collections", clip)
        pinned = next(item for item in collection["items"] if item["name"] == clip["name"] and item["start_ns"] == clip["start_ns"] and set(item["topics"]) == set(clip["topics"]))
        with urllib.request.urlopen(BASE + "/api/clip-export?id=" + pinned["id"], timeout=180) as response:
            archive_bytes = response.read()
        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            hashes = json.loads(archive.read("sha256.json"))
            assert all(sha256(archive.read(name)).hexdigest() == digest for name, digest in hashes.items())
            manifest = json.loads(archive.read("manifest.json"))
            rows = [json.loads(line) for line in archive.read("telemetry.jsonl").splitlines()]
            assert manifest["id"] == pinned["id"] and manifest["counts"] == pinned["counts"]
            assert all(start <= int(row["timestamp_ns"]) < end for row in rows)
            camera_files = [name for name in archive.namelist() if name.startswith("cameras/")]
            assert len(camera_files) == sum(n for topic, n in manifest["counts"].items() if topic.startswith("/observation/images/"))
            report["exports"].append(dict(suite=suite, id=pinned["id"], verified_files=len(hashes), verified_messages=sum(manifest["counts"].values()), archive_sha256=sha256(archive_bytes).hexdigest()))
        save()

    record = records[0]
    for bad in [dict(action="search", conditions=[dict(field="__import__",op="eq",value=1)]),
                dict(action="slice",name=record["name"],start_ns="-1",end_ns="100",topics=["/timeseries"]),
                dict(action="slice",name=record["name"],start_ns="0",end_ns="50000000",topics=["/nonexistent"]),
                dict(action="slice",name=record["name"],start_ns="0",end_ns="50000000",topics=[]),
                dict(action="search",conditions=[dict(field="quiet",op="eq",value="true")])]:
        try:
            request("/api/workbench",bad)
        except urllib.error.HTTPError as error:
            assert error.code == 400, error.code
            assert json.load(error)["error"]
        else:
            raise AssertionError("Invalid request was accepted")
    report["checks"] = ["40 recordings / 4 suites / semantic readiness", f"all {len(examples)} native query presets and in-range first previews", "object lowering from recorded state", "cross-topic intersection", "whole-recording aggregate filters", "four-suite scoping", "terminal sample inclusive-start/exclusive-end retrieval", "non-grid clip bounds", "multi-camera counts and previews", "persistent collection manifests", "four exported datasets and all checksums", "invalid inputs return actionable errors"]
    report["finished"] = datetime.now(timezone.utc).isoformat()
    report["status"] = "Passed"
    save()
    print("PASS", json.dumps(report["archive"]), flush=True)


if __name__ == "__main__":
    main()
