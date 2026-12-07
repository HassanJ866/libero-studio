"""Prepare the four-suite lift-to-open comparison once through the live studio."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile

BASE = "http://127.0.0.1:8771"
KEY = "libero-demo0-lift-to-next-open-v1"
SUITES = ("libero_spatial", "libero_object", "libero_goal", "libero_10")


def request(path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    with urlopen(Request(BASE + path, data=body, headers={"Content-Type": "application/json"}), timeout=180) as response:
        return json.load(response)


def workbench(action, **kwargs):
    return request("/api/workbench", dict(action=action, **kwargs))


def selected_pairs(recordings):
    by_suite = defaultdict(list)
    for record in recordings:
        by_suite[record["suite"]].append(record)
    matches = {}
    for field in ("lift", "opening"):
        query = dict(conditions=[dict(field=field, op="eq", value=True)], minimum=0, gap=.051)
        by_name = defaultdict(list)
        for window in workbench("search", **query)["windows"]:
            by_name[window["name"]].append(dict(window, query=query))
        matches[field] = by_name
    for suite in SUITES:
        for record in sorted(by_suite[suite], key=lambda r: r["title"]):
            name = record["name"]
            lifts = sorted(matches["lift"][name], key=lambda w: int(w["start_ns"]))
            opens = sorted(matches["opening"][name], key=lambda w: int(w["start_ns"]))
            pair = next(((lift, opened) for lift in lifts for opened in opens
                         if int(opened["start_ns"]) >= int(lift["end_ns"])), None)
            if pair:
                yield suite, record["title"], pair
                break
        else:
            raise ValueError(f"No lift followed by an open command in {suite}")


def verify_export(identity):
    with urlopen(BASE+"/api/group-export?"+urlencode({"id":identity}), timeout=180) as response:
        packed = response.read()
    with ZipFile(BytesIO(packed)) as archive:
        manifest = json.loads(archive.read("group.json"))
        included = manifest["included_items"]
        if len(included) != 8 or {c["suite"] for c in included} != set(SUITES):
            raise ValueError("Export must contain two verified clips from every suite")
        hashes = json.loads(archive.read("sha256.json"))
        if any(sha256(archive.read(path)).hexdigest() != digest for path, digest in hashes.items()):
            raise ValueError("Export checksum mismatch")
    print(f"Verified {len(hashes)} files in the eight-clip export. Group: {identity}")


def main():
    existing = next((g for g in request("/api/groups")["groups"] if g.get("creation_key") == KEY), None)
    if existing:
        if not existing.get("archived") and len(existing["clip_ids"]) == 8 and all(
                existing.get("reviews", {}).get(key) == "keep" for key in existing["clip_ids"]):
            verify_export(existing["id"])
        print(f"Prepared group already exists: {existing['id']}")
        return
    windows = []
    for suite, task, pair in selected_pairs(request("/api/library")["recordings"]):
        for window in pair:
            evidence = workbench("explain", **window)
            signals = evidence["signals"]
            if not signals or any(s["window_samples"] == 0 or s["matching_samples"] != s["window_samples"] for s in signals):
                raise ValueError(f"Recorded signal disagrees with selected event in {task}")
            frames = evidence["frames"]
            if ({f["topic"].rsplit("/", 1)[-1] for f in frames} != {"agentview_rgb", "eye_in_hand_rgb"}
                    or any(f["timestamp_ns"] != window["start_ns"] for f in frames)):
                raise ValueError(f"Missing synchronized camera evidence for {task}")
            windows.append(window)
        elapsed = (int(pair[1]["start_ns"]) - int(pair[0]["start_ns"])) / 1e9
        print(f"{suite}: {task} | lift to next open {elapsed:.2f} s", flush=True)
    response = request("/api/groups", dict(
        creation_key=KEY, initial_review="keep", title="Lift-to-open timing across suites",
        description="Compare one object lift and the next gripper-open command in each of the four suites. Both signals and both camera timestamps were checked. Each clip includes up to 0.5 s of surrounding footage.",
        windows=windows, include_cameras=True, context_s=.5))
    identity = response["group_id"]
    verify_export(identity)


if __name__ == "__main__":
    main()
