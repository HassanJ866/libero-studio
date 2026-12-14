"""Real API checks for explanations, frozen groups, native refinement and export."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import urllib.request
import zipfile

from groups import GroupStore
from verify_showcase import BASE, call, request


def main():
    # Check compatibility on a throwaway store; original saved v1 records survive.
    with TemporaryDirectory() as directory:
        path = Path(directory) / "collections-v1.json"
        original = dict(version=1, items=[dict(id="original", name="sequence", start_ns="0", end_ns="10")])
        path.write_text(json.dumps(original))
        store = GroupStore(path)
        data = store.read()
        assert data["groups"][0]["clip_ids"] == ["original"]
        group = store.create(data, "Named selection", "An investigation", original["items"], None)
        assert json.loads(path.with_name("collections-v1.pre-groups.json").read_text()) == original
        assert store.read()["items"] == original["items"]
        assert store.get(store.read(), "legacy")["clip_ids"] == ["original"]
        store.review(data, group["id"], "original", "keep")
        store.add(data, group["id"], [dict(original["items"][0], query={"conditions": []}),
                                      dict(id="second", name="sequence", query={"conditions": ["second query"]})])
        assert group["clip_ids"] == ["original", "second"] and group["reviews"] == {"original": "keep"}
        assert store.members(data, group)[1]["query"] == {"conditions": ["second query"]}
        seed = store.create(data, "Prepared", "", original["items"], None, "fixture-v1", "keep")
        assert seed["reviews"] == {"original": "keep"}
        store.review(data, seed["id"], "original", "exclude")
        repeat = store.create(data, "Prepared", "", original["items"], None, "fixture-v1", "keep")
        assert repeat["id"] == seed["id"] and repeat["reviews"] == {"original": "exclude"}
    report = dict(started=datetime.now(timezone.utc).isoformat(), checks=[])
    existing = request("/api/groups")
    before_ids = {g["id"] for g in existing["groups"]}
    catalog = call("catalog")
    recordings = {r["name"]: r for r in catalog["recordings"]}
    lifted = call("search", conditions=[dict(field="lift", op="eq", value=True)])
    opened = call("search", conditions=[dict(field="opening", op="eq", value=True)])
    assert {g["id"] for g in request("/api/groups")["groups"]} == before_ids, "Queries must never create groups"
    windows = []
    for i, suite in enumerate(catalog["suites"]):
        result = lifted if i % 2 == 0 else opened
        window = next(w for w in result["windows"] if recordings[w["name"]]["suite"] == suite)
        windows.append(dict(window, query=result["query"]))
    response = request("/api/groups", dict(title="Verification working set", description="Explicit multi-query selections across four suites.", windows=windows, context_s=.25))
    identity, data = response["group_id"], response["data"]
    group = GroupStore.get(data, identity)
    members = GroupStore.members(data, group)
    assert len(members) == 4 and len({r["suite"] for r in members}) == 4
    assert len({json.dumps(c["query"]["conditions"]) for c in members}) == 2
    try:
        broad = [dict(field="ee_z", op="gt", value=-100)]
        result = call("search", group_id=identity, conditions=broad)
        assert len(result["windows"]) == 4 and result["searched_recordings"] == 4
        ranges = {c["name"]: (c["start_ns"], c["end_ns"]) for c in members}
        assert all((w["start_ns"], w["end_ns"]) == ranges[w["name"]] for w in result["windows"])
        request("/api/groups", dict(operation="review", id=identity, clip_id=members[0]["id"], decision="keep"))
        data = request("/api/groups", dict(operation="review", id=identity, clip_id=members[1]["id"], decision="exclude"))["data"]
        group = GroupStore.get(data, identity)
        assert len(group["clip_ids"]) == 4, "Review must preserve original membership"
        narrowed = call("search", group_id=identity, conditions=broad)
        assert len(narrowed["windows"]) == 3 and all(w["name"] != members[1]["name"] for w in narrowed["windows"])
        empty = call("search", group_id=identity, suite=members[1]["suite"], conditions=broad)
        assert empty["windows"] == [] and empty["searched_recordings"] == 0
        excluded_task = call("search", group_id=identity, name=members[1]["name"], conditions=broad)
        assert excluded_task["windows"] == [] and excluded_task["searched_recordings"] == 0
        whole = call("search", group_id=identity, conditions=[dict(field="magnitude", op="leq", value=1, aggregate="max")])
        assert len(whole["windows"]) == 3
        assert all(int(w["start_ns"]) >= int(ranges[w["name"]][0]) and int(w["end_ns"]) <= int(ranges[w["name"]][1]) for w in whole["windows"])
        with urllib.request.urlopen(BASE+"/api/group-export?id="+identity, timeout=180) as response:
            packed = response.read()
        with zipfile.ZipFile(BytesIO(packed)) as archive:
            hashes = json.loads(archive.read("sha256.json"))
            assert all(sha256(archive.read(name)).hexdigest() == digest for name, digest in hashes.items())
            manifest = json.loads(archive.read("group.json"))
            included_ids = {c["id"] for c in GroupStore.members(data, group, included_only=True)}
            assert {c["id"] for c in manifest["included_items"]} == included_ids
            assert {name.split("/")[1] for name in archive.namelist() if name.startswith("clips/")} == included_ids
            report["export_verified_files"] = len(hashes)
        # A result explanation must use source values and the actual predicates.
        pair = call("search", conditions=[dict(field="object_rise", op="gt", value=.02), dict(field="gripper", op="lt", value=0)], minimum=.1)
        window = pair["windows"][0]
        evidence = call("explain", **window, query=pair["query"])
        assert len(evidence["signals"]) == 2
        assert {f["topic"].split("/")[-1] for f in evidence["frames"]} == {"agentview_rgb", "eye_in_hand_rgb"}
        assert all(f["timestamp_ns"] == window["start_ns"] and f["image"].startswith("data:image/jpeg;base64,")
                   for f in evidence["frames"])
        for signal in evidence["signals"]:
            expected = lambda value: value > .02 if signal["field"]["id"] == "object_rise" else value < 0
            assert all(point[2] == expected(point[1]) for point in signal["points"])
            assert signal["matching_samples"] == signal["window_samples"] > 0
        # Restore an exclusion, proving review is reversible, then archive the test group.
        restored = request("/api/groups", dict(operation="review", id=identity, clip_id=members[1]["id"], decision="reset"))["data"]
        assert len(GroupStore.members(restored, GroupStore.get(restored, identity), included_only=True)) == 4
        for member in members:
            request("/api/groups", dict(operation="review", id=identity, clip_id=member["id"], decision="exclude"))
        empty_group = call("search", group_id=identity, conditions=broad, include_preview=True)
        assert empty_group["emptyScope"] and not empty_group["windows"] and not empty_group["native_calls"]
        request("/api/groups", dict(operation="review", id=identity, clip_id=members[0]["id"], decision="reset"))
        assert len(call("search", group_id=identity, conditions=broad)["windows"]) == 1
        report["checks"] = ["v1 clip compatibility and migration backup", "explicit additions preserve membership order and prior reviews",
                            "queries never create groups", "explicit selection across two queries and four suites",
                            "reversible exclusions", "native chained group domain", "exact saved-window refinement including aggregates",
                            "excluded tasks and fully excluded groups return empty results", "restoring a clip updates a cached query",
                            "disjoint scope returns an empty result", "group export excludes rejected members and passes every checksum",
                            "explanation predicate masks match source signal values", "both camera frames carry the matched source timestamp"]
        report["status"] = "Passed"
    finally:
        request("/api/groups", dict(operation="archive", id=identity))
    report["finished"] = datetime.now(timezone.utc).isoformat()
    output = Path(__file__).resolve().parent / "runs" / "showcase" / "groups_verification.json"
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("PASS", json.dumps(report))


if __name__ == "__main__":
    main()
