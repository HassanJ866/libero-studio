"""Native SDK operations behind the query, schema and clip studio.

All field expressions come from a fixed, typed registry. User text is never
evaluated as code. Search returns native temporal clusters; clip reads use
the SDK's inclusive-start/exclusive-end streaming bounds.
"""
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from itertools import product
import base64
import fnmatch
import json
import math
from pathlib import Path
import sys
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mosaicolabs import (CompressedImage, MosaicoClient, Pose, QueryOntologyCatalog,
                         QuerySequence, QueryTopic, RobotJoint)
from libero_native.semantic import (PREFIX, LiberoCommand, LiberoMotion,
                                    LiberoObjectMotion, LiberoOutcome, payload)
from library import library


def field(key, label, topic, model, path, units, kind="number", origin="recorded"):
    return dict(id=key, label=label, topic=PREFIX + topic, model=model, path=path,
                units=units, kind=kind, origin=origin)


FIELDS = [
    field("ee_z", "End-effector height", "/robot/ee_pose", Pose, "position.z", "m"),
    field("ee_x", "End-effector X", "/robot/ee_pose", Pose, "position.x", "m"),
    field("ee_y", "End-effector Y", "/robot/ee_pose", Pose, "position.y", "m"),
    field("speed", "End-effector speed", "/motion", LiberoMotion, "speed_mm_s", "mm/s", origin="derived"),
    field("quiet", "Low movement", "/motion", LiberoMotion, "low_movement", "≤20 mm/s", "boolean", "derived"),
    field("opening", "Gripper opening onset", "/motion", LiberoMotion, "opening_onset", "after a close command", "boolean", "derived"),
    field("moving", "Arm movement commanded", "/motion", LiberoMotion, "moving_command", "magnitude ≥0.1", "boolean", "derived"),
    field("gripper", "Gripper command", "/command", LiberoCommand, "gripper", "−1 open / +1 close"),
    field("magnitude", "Arm command magnitude", "/command", LiberoCommand, "magnitude", "normalized input", origin="derived"),
    field("reward", "Recorded reward", "/outcome", LiberoOutcome, "reward", "dataset label"),
    field("done", "Recorded termination", "/outcome", LiberoOutcome, "done", "dataset label"),
    field("object_rise", "Object rise from initial height", "/objects/*", LiberoObjectMotion, "rise_m", "m", origin="simulator-derived"),
    field("object_height", "Object height", "/objects/*", LiberoObjectMotion, "height_m", "m", origin="simulator-derived"),
    field("lift", "Object lift onset", "/objects/*", LiberoObjectMotion, "lift_onset", "2 cm excursion", "boolean", "simulator-derived"),
    field("lower", "Object lowering onset", "/objects/*", LiberoObjectMotion, "lower_onset", "2 cm excursion", "boolean", "simulator-derived"),
    *[field(f"joint{i}", f"Arm joint {i+1}", "/robot/joints", RobotJoint, f"positions.{i}", "rad") for i in range(7)],
    field("finger", "Gripper finger 1 position", "/robot/gripper", RobotJoint, "positions.0", "m"),
]
BY_ID = {item["id"]: item for item in FIELDS}
PRESETS = [
    dict(id="raised_open", label="Raised + open", title="When is the gripper told to open while an object is raised?", description="Find overlaps of at least 0.1 s between an object raised over 2 cm and a command to open the gripper.", conditions=[dict(field="object_rise", op="gt", value=.02), dict(field="gripper", op="lt", value=0)], minimum=.1),
    dict(id="lift", label="Object lifts", title="When does an object start to lift?", description="Find the sample where an object rises 2 cm from its local low point.", conditions=[dict(field="lift", op="eq", value=True)], minimum=0),
    dict(id="lower", label="Object lowers", title="When does an object start to lower?", description="Find the sample where an object drops 2 cm from its local high point.", conditions=[dict(field="lower", op="eq", value=True)], minimum=0),
    dict(id="opening", label="Gripper opens", title="When does the gripper command switch from close to open?", description="Find the first open command following a close command.", conditions=[dict(field="opening", op="eq", value=True)], minimum=0),
    dict(id="quiet_closed", label="Slow + close", title="When is the arm moving slowly during a close command?", description="Find at least half a second of low end-effector speed during a gripper close command.", conditions=[dict(field="quiet", op="eq", value=True), dict(field="gripper", op="gt", value=0)], minimum=.5),
    dict(id="move", label="Arm motion", title="When does the arm receive a sustained movement command?", description="Find commands with a magnitude of at least 0.1 for 150 ms or longer.", conditions=[dict(field="moving", op="eq", value=True)], minimum=.15),
    dict(id="reward", label="Reward", title="Which samples have a recorded reward of 1?", description="Find the samples that carry a reward of 1 in the original demonstration.", conditions=[dict(field="reward", op="eq", value=1)], minimum=0),
    dict(id="high", label="High reach", title="When is the end effector above 1 metre?", description="Find intervals where the recorded end-effector height exceeds one metre.", conditions=[dict(field="ee_z", op="gt", value=1)], minimum=.1),
    dict(id="joints", label="Joint angle", title="When is joint 4 below −2 radians?", description="Find intervals where the fourth arm joint is below −2 rad for at least 0.2 s.", conditions=[dict(field="joint3", op="lt", value=-2)], minimum=.2),
    dict(id="bounded", label="Command limit", title="Which recordings stay within the arm command limit?", description="Select recordings whose maximum arm command magnitude is at most 1.", conditions=[dict(field="magnitude", op="leq", value=1, aggregate="max")], minimum=0),
    dict(id="no_reward", label="No reward", title="Which recordings have no recorded reward?", description="Select recordings whose maximum recorded reward is zero.", conditions=[dict(field="reward", op="eq", value=0, aggregate="max")], minimum=0),
]


def public_field(item):
    return {**{k: v for k, v in item.items() if k != "model"}, "ontology": item["model"].__name__}


def preview_image(data, convention):
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        if convention == "opengl":
            image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        image.thumbnail((180, 180))
        packed = BytesIO()
        image.convert("RGB").save(packed, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(packed.getvalue()).decode()


def select_recordings(recordings, request):
    selected = [r for r in recordings if (not request.get("suite") or r["suite"] == request["suite"])
                and (not request.get("name") or r["name"] == request["name"])
                and (not request.get("task") or r["task"] == request["task"])]
    if request.get("scope_windows") is not None:
        names = {w["name"] for w in request["scope_windows"]}
        selected = [r for r in selected if r["name"] in names]
    if request.get("name") and not any(r["name"] == request["name"] for r in recordings):
        raise ValueError("Recording is outside the imported four-suite catalog")
    return selected


def expression(condition):
    item = BY_ID.get(condition.get("field"))
    if item is None:
        raise ValueError("Unknown query field")
    proxy = item["model"].Q
    for segment in item["path"].split("."):
        proxy = proxy[int(segment)] if segment.isdigit() else getattr(proxy, segment)
    aggregate = condition.get("aggregate")
    if aggregate:
        if aggregate not in ("min", "max", "mean", "rate", "count") or any(s.isdigit() for s in item["path"].split(".")) or item["kind"] == "boolean":
            raise ValueError("Unsupported aggregation for this field")
        proxy = getattr(proxy, aggregate)()
    op = condition.get("op", "eq")
    if op not in ("eq", "gt", "lt", "geq", "leq", "neq"):
        raise ValueError("Unsupported query operator")
    value = condition.get("value")
    if item["kind"] == "boolean":
        if type(value) is not bool:
            raise ValueError("Boolean field requires true or false")
    elif type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Numeric field requires a finite number")
    return item, getattr(proxy, op)(value)


def recipe(request, recordings):
    lines = ["import json", "from itertools import product", "from mosaicolabs import MosaicoClient, QuerySequence, QueryTopic, QueryOntologyCatalog, Pose, RobotJoint",
             "from libero_native.semantic import LiberoCommand, LiberoMotion, LiberoObjectMotion, LiberoOutcome", "",
             f"PINNED_WINDOWS = {merged_intervals(request.get('scope_windows', []))!r}",
             "def emit(window):", "    bounds = PINNED_WINDOWS.get(window['name'], []) if PINNED_WINDOWS else [(window['start_ns'], window['end_ns'])]",
             "    for first, last in bounds:", "        start, end = max(first, window['start_ns']), min(last, window['end_ns'])",
             f"        if start < end and (end-start)/1e9 + 1e-9 >= {float(request.get('minimum', 0))!r}:",
             "            print(json.dumps(dict(window, start_ns=start, end_ns=end)))", "",
             "with MosaicoClient.connect('localhost', 6726) as client:",
             "    scope = QuerySequence().with_user_metadata('libero.demo', eq='demo_0')"]
    lines.append(f"    scope.with_user_metadata('libero.bddl', in_={sorted({r['bddl'] for r in recordings})!r})")
    if request.get("name"):
        lines.append(f"    scope.with_name({request['name']!r})")
    if request.get("scope_windows"):
        lines += ["    domain = client.query(scope)",
                  f"    domain.items = [item for item in domain if item.sequence.name in {sorted({r['name'] for r in recordings})!r}]",
                  "    scope = domain.to_query_sequence()"]
    groups = defaultdict(list)
    for condition in request.get("conditions", []):
        f = BY_ID[condition["field"]]
        path = "".join("["+part+"]" if part.isdigit() else "."+part for part in f["path"].split("."))
        agg = "."+condition["aggregate"]+"()" if condition.get("aggregate") else ""
        groups[(f["topic"], bool(condition.get("aggregate")))].append(f"{f['model'].__name__}.Q{path}{agg}.{condition.get('op','eq')}({condition['value']!r})")
    lines.append("    groups = []")
    for i, ((topic, aggregate), expressions) in enumerate(groups.items()):
        method = "with_name_match" if "*" in topic else "with_name"
        lines.append(f"    result_{i} = client.query(scope, QueryTopic().{method}({topic!r}), QueryOntologyCatalog({', '.join(expressions)}))")
        lines.append(f"    if result_{i} is None: raise RuntimeError('Mosaico query failed')")
        lines.append(f"    groups.append(({aggregate!r}, {{item.sequence.name: item for item in result_{i}}}))")
    lines += ["    names = set.intersection(*(set(items) for _, items in groups))",
              "    for name in sorted(names):", "        sequence = client.sequence_handler(name)", "        try:",
              "            period = round(1e9 / sequence.user_metadata['libero']['fps'])",
              "            sample_groups = [items[name].topics for aggregated, items in groups if not aggregated]",
              "            if not sample_groups:",
              "                emit(dict(name=name, start_ns=sequence.timestamp_ns_min, end_ns=sequence.timestamp_ns_max + period))",
              "            for topics in product(*sample_groups) if sample_groups else []:",
              f"                windows = topics[0].clusterize(clustering_dt_ns={round(float(request.get('gap', .051))*1e9)}) if len(topics) == 1 else topics[0].intersect(*topics[1:], override_clustering_dt_ns={round(float(request.get('gap', .051))*1e9)})",
              "                for window in windows:", "                    start_ns = window.timerange.start",
              "                    end_ns = min(window.timerange.end + period, sequence.timestamp_ns_max + period)",
              f"                    if (end_ns - start_ns) / 1e9 + 1e-9 >= {float(request.get('minimum', 0))!r}:",
              "                        emit(dict(name=name, start_ns=start_ns, end_ns=end_ns, topics=[t.name for t in topics]))",
              "        finally:", "            sequence.close()"]
    return "\n".join(lines)


def search(client, request, recordings):
    started = time.perf_counter()
    recordings = select_recordings(recordings, request)
    allowed = {r["name"]: r for r in recordings}
    conditions = request.get("conditions", [])
    if not 1 <= len(conditions) <= 6:
        raise ValueError("Choose between one and six conditions")
    minimum = float(request.get("minimum", 0))
    if not math.isfinite(minimum) or not 0 <= minimum <= 120:
        raise ValueError("Invalid minimum duration")
    gap_s = float(request.get("gap", .051))
    if not math.isfinite(gap_s) or not .001 <= gap_s <= 2:
        raise ValueError("Gap tolerance must be between .001 and 2 seconds")
    gap = round(gap_s * 1e9)
    groups = defaultdict(list)
    for condition in conditions:
        item, expr = expression(condition)
        groups[(item["topic"], bool(condition.get("aggregate")))].append(expr)
    if not recordings:
        return dict(windows=[], matched_recordings=0, searched_recordings=0, native_calls=0,
                    emptyScope=request.get("scope_windows") == [],
                    elapsed_ms=round((time.perf_counter()-started)*1000, 1), query=request,
                    recipe="# No recordings are inside the selected scope.", engine="Mosaico native query", bounds="inclusive start, exclusive end")
    scope = QuerySequence().with_user_metadata("libero.demo", eq="demo_0")
    # Earlier native imports lack source_suite. BDDL identity exists on every
    # recording, so scope through the official catalog rather than dropping them.
    scope.with_user_metadata("libero.bddl", in_=sorted({r["bddl"] for r in recordings}))
    if request.get("name"):
        scope.with_name(request["name"])
    if request.get("scope_windows"):
        # Use the public native chaining primitive to lock the sequence domain.
        domain = client.query(scope)
        if domain is None:
            raise RuntimeError("Cannot resolve the group's native query domain")
        domain.items = [item for item in domain if item.sequence.name in allowed]
        scope = domain.to_query_sequence()
    responses = []
    for (topic, aggregate), expressions in groups.items():
        topic_query = QueryTopic().with_name_match(topic) if "*" in topic else QueryTopic().with_name(topic)
        response = client.query(scope, topic_query, QueryOntologyCatalog(*expressions))
        if response is None:
            raise RuntimeError("Mosaico query returned an error; see daemon logs")
        by_sequence = {item.sequence.name: item for item in response if item.sequence.name in allowed}
        allowed = {name: r for name, r in allowed.items() if name in by_sequence}
        responses.append((aggregate, by_sequence))
    windows = []
    native_calls = len(responses) + int(bool(request.get("scope_windows")))
    sample_responses = [r for aggregate, r in responses if not aggregate]
    for name, recording in allowed.items():
        period = round(1e9 / recording["fps"])
        end_limit = int(recording["end_ns"])
        if not sample_responses:
            windows.append(dict(name=name, start_ns=recording["start_ns"], end_ns=recording["end_ns"],
                                topics=[], kind="recording"))
            continue
        choices = [r[name].topics for r in sample_responses]
        if math.prod(len(c) for c in choices) > 100:
            raise ValueError("Too many topic combinations; narrow the object query")
        for topics in product(*choices):
            if len(topics) == 1:
                clusters = topics[0].clusterize(clustering_dt_ns=gap)
            else:
                clusters = topics[0].intersect(*topics[1:], override_clustering_dt_ns=gap)
            native_calls += 1
            for cluster in clusters:
                start = cluster.timerange.start
                end = min(cluster.timerange.end + period, end_limit)
                if (end - start) / 1e9 + 1e-9 >= minimum:
                    windows.append(dict(name=name, start_ns=str(start), end_ns=str(end),
                                        topics=[t.name for t in topics], kind="window"))
    if request.get("scope_windows") is not None:
        bounds = merged_intervals(request["scope_windows"])
        clipped = []
        for window in windows:
            for start, end in bounds.get(window["name"], []):
                a, b = max(start, int(window["start_ns"])), min(end, int(window["end_ns"]))
                if a < b and (b-a)/1e9 + 1e-9 >= minimum:
                    clipped.append(dict(window, start_ns=str(a), end_ns=str(b)))
        windows = clipped
    windows.sort(key=lambda w: (w["name"], int(w["start_ns"]), w["topics"]))
    return dict(windows=windows, matched_recordings=len({w["name"] for w in windows}),
                searched_recordings=len(recordings), elapsed_ms=round((time.perf_counter()-started)*1000, 1),
                engine="Mosaico native query + temporal clustering/intersection", native_calls=native_calls,
                recipe=recipe(request, recordings), query=request,
                bounds="inclusive start, exclusive end; matching final sample extended by one source period")


def merged_intervals(windows):
    grouped = defaultdict(list)
    for window in windows:
        grouped[window["name"]].append((int(window["start_ns"]), int(window["end_ns"])))
    result = {}
    for name, ranges in grouped.items():
        result[name] = []
        for start, end in sorted(ranges):
            if result[name] and start <= result[name][-1][1]:
                result[name][-1] = (result[name][-1][0], max(end, result[name][-1][1]))
            else:
                result[name].append((start, end))
    return result


def explain(client, request):
    """Read only the evidence around a selected match, with predicate masks."""
    sequence = client.sequence_handler(request["name"])
    try:
        native = sequence.user_metadata["libero"]
        period = round(1e9/native["fps"])
        start, end = int(request["start_ns"]), int(request["end_ns"])
        if start < 0 or end <= start or end > sequence.timestamp_ns_max + period:
            raise ValueError("Invalid explanation window")
        a, b = max(0, start-750_000_000), min(sequence.timestamp_ns_max+period, end+750_000_000)
        query = request.get("query") or {}
        conditions = query.get("conditions") or [dict(field="ee_z"), dict(field="gripper")]
        if len(conditions) > 6:
            raise ValueError("Too many explanation conditions")
        signals, cache = [], {}
        for condition in conditions:
            item = BY_ID.get(condition.get("field"))
            if item is None:
                raise ValueError("Unknown explanation field")
            if "value" in condition:
                expression(condition)  # Validate types and operators through the registry.
            topics = [t for t in sequence.topics if fnmatch.fnmatchcase(t, item["topic"])]
            matching = [t for t in topics if t in request.get("topics", [])]
            if matching:
                topics = matching
            for topic in topics[:8]:
                if topic not in cache:
                    cache[topic] = [(m.timestamp_ns, flatten(payload(m))) for m in sequence.get_topic_handler(topic).get_data_streamer(a, b)]
                op, threshold = condition.get("op", "eq"), condition.get("value")
                def passed(value):
                    if threshold is None or condition.get("aggregate"):
                        return None
                    return {"eq": lambda: value == threshold, "neq": lambda: value != threshold,
                            "gt": lambda: value > threshold, "lt": lambda: value < threshold,
                            "geq": lambda: value >= threshold, "leq": lambda: value <= threshold}[op]()
                points = [[str(t), row[item["path"]], passed(row[item["path"]])] for t, row in cache[topic] if item["path"] in row]
                inside = [p for p in points if start <= int(p[0]) < end]
                handler = sequence.get_topic_handler(topic)
                signals.append(dict(field=public_field(item), condition=condition, topic=topic,
                                    points=points, matching_samples=sum(p[2] is True for p in inside),
                                    window_samples=len(inside), metadata=handler.user_metadata, schema=str(handler.ontology_schema)))
        frames = []
        cameras = [topic for topic in ("/observation/images/agentview_rgb", "/observation/images/eye_in_hand_rgb")
                   if topic in sequence.topics]
        if cameras:
            for topic, message in sequence.get_data_streamer(cameras, start, min(end, start + period)):
                camera = message.get_data(CompressedImage)
                if camera:
                    frames.append(dict(topic=topic, timestamp_ns=str(message.timestamp_ns),
                                       image=preview_image(camera.data, native["image_convention"])))
        return dict(name=sequence.name, start_ns=str(start), end_ns=str(end), context_start_ns=str(a), context_end_ns=str(b),
                    signals=signals, frames=frames, query=query, source_sha256=native["source_sha256"],
                    alignment="Original source index: observations post-action; object motion from recorded simulator states.")
    finally:
        sequence.close()


def flatten(value, prefix=""):
    result = {}
    if isinstance(value, dict):
        for key, child in value.items():
            result.update(flatten(child, prefix + ("." if prefix else "") + key))
    elif isinstance(value, list):
        for i, child in enumerate(value):
            if i < 80:
                result.update(flatten(child, prefix + "." + str(i)))
    elif isinstance(value, (int, float, bool)) and value is not None:
        result[prefix] = value
    return result


def schema(client, request):
    sequence = client.sequence_handler(request["name"])
    try:
        topics = []
        for name in sorted(sequence.topics):
            handler = sequence.get_topic_handler(name)
            topics.append(dict(name=name, ontology=handler.ontology_tag,
                               schema=str(handler.ontology_schema), metadata=handler.user_metadata,
                               storage_bytes=handler.total_size_bytes,
                               start_ns=str(handler.timestamp_ns_min), end_ns=str(handler.timestamp_ns_max)))
        native = {k: v for k, v in sequence.user_metadata["libero"].items() if k not in ("model_xml", "init_state")}
        return dict(name=sequence.name, topics=topics, source=native)
    finally:
        sequence.close()


def series(client, request):
    sequence = client.sequence_handler(request["name"])
    try:
        topic = request["topic"]
        if topic not in sequence.topics or topic.startswith("/observation/images/"):
            raise ValueError("Choose an available numeric topic")
        rows = [[str(m.timestamp_ns), flatten(payload(m))] for m in sequence.get_topic_handler(topic).get_data_streamer()]
        return dict(topic=topic, rows=rows, fields=sorted({k for _, row in rows for k in row}),
                    metadata=sequence.get_topic_handler(topic).user_metadata)
    finally:
        sequence.close()


def slice_data(client, request, export=False, manifest_only=False):
    started = time.perf_counter()
    sequence = client.sequence_handler(request["name"])
    try:
        topics = request.get("topics", [])
        if not isinstance(topics, list) or not topics or len(topics) > 20 or len(set(topics)) != len(topics):
            raise ValueError("Choose one to twenty distinct streams")
        if any(t not in sequence.topics for t in topics):
            raise ValueError("Selected stream is not available")
        start, end = int(request["start_ns"]), int(request["end_ns"])
        native = sequence.user_metadata["libero"]
        if request.get("source_sha256") and request["source_sha256"] != native["source_sha256"]:
            raise ValueError("Pinned source hash differs from the current recording")
        limit = sequence.timestamp_ns_max + round(1e9/native["fps"])
        if start < sequence.timestamp_ns_min or end > limit or start >= end or end-start > 30_000_000_000:
            raise ValueError("Clip must be within the recording, nonempty and at most 30 seconds")
        counts = {t: 0 for t in topics}
        rows, camera_frames = [], defaultdict(list)
        image_bytes, files = 0, {}
        stream = sequence.get_data_streamer(topics=topics, start_timestamp_ns=start, end_timestamp_ns=end)
        for total, (topic, message) in enumerate(stream, 1):
            if not start <= message.timestamp_ns < end:
                raise RuntimeError("SDK returned a sample outside the requested bounds")
            counts[topic] += 1
            if total > 20000:
                raise ValueError("Clip contains too many messages; narrow the selection")
            if manifest_only:
                continue
            if topic.startswith("/observation/images/"):
                frame = message.get_data(CompressedImage)
                image_bytes += len(frame.data)
                if export:
                    name = topic.rsplit("/", 1)[-1]
                    files[f"cameras/{name}/{message.timestamp_ns}.{frame.format.value.lower()}"] = frame.data
                else:
                    camera_frames[topic].append((message.timestamp_ns, frame.data))
            else:
                rows.append(dict(topic=topic, timestamp_ns=str(message.timestamp_ns), data=payload(message)))
        if not any(counts.values()) or any(count == 0 for count in counts.values()):
            raise ValueError("Every selected stream must have samples inside the clip")
        identity = dict(name=sequence.name, start_ns=str(start), end_ns=str(end), topics=sorted(topics), source_sha256=native["source_sha256"])
        manifest = dict(version=1, id=sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24],
                        **identity, counts=counts, duration_s=(end-start)/1e9, fps=native["fps"],
                        source_url=native.get("source_url"), bddl_sha256=native["bddl_sha256"],
                        bounds="start inclusive; end exclusive", alignment="original LIBERO source index",
                        query=request.get("query"),
                        topic_lineage={t: sequence.get_topic_handler(t).user_metadata for t in topics},
                        image_convention=native["image_convention"],
                        camera_export="original compressed images; display thumbnails corrected for OpenGL convention")
        if manifest_only:
            return dict(manifest=manifest)
        numeric = "".join(json.dumps(r, separators=(",", ":"))+"\n" for r in rows)
        if export:
            files["telemetry.jsonl"] = numeric.encode()
            files["manifest.json"] = json.dumps(manifest, indent=2).encode()
            hashes = {name: sha256(content).hexdigest() for name, content in files.items()}
            files["sha256.json"] = json.dumps(hashes, indent=2).encode()
            buffer = BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, data in files.items():
                    archive.writestr(name, data)
            return dict(archive=base64.b64encode(buffer.getvalue()).decode(), manifest=manifest)
        thumbs = []
        for topic, frames in camera_frames.items():
            for index in sorted({0, len(frames)//2, len(frames)-1}):
                stamp, data = frames[index]
                thumbs.append(dict(topic=topic, timestamp_ns=str(stamp), image=preview_image(data, native["image_convention"])))
        return dict(manifest=manifest, rows=rows, thumbnails=thumbs,
                    metrics=dict(messages=sum(counts.values()), numeric_jsonl_bytes=len(numeric.encode()),
                                 compressed_camera_bytes=image_bytes, sdk_elapsed_ms=round((time.perf_counter()-started)*1000, 1),
                                 method="SequenceHandler.get_data_streamer(selected topics, start, end)"))
    finally:
        sequence.close()


def collect(client, request, recordings):
    windows = request.get("windows", [])
    if not isinstance(windows, list) or not 1 <= len(windows) <= 100:
        raise ValueError("Choose between one and 100 moments")
    context = float(request.get("context_s", .5))
    if not math.isfinite(context) or not 0 <= context <= 5:
        raise ValueError("Context must be between zero and five seconds")
    allowed = {r["name"]: r for r in recordings}
    clips = {}
    for window in windows:
        if window.get("name") not in allowed:
            raise ValueError("Moment is outside the four-suite archive")
        record = allowed[window["name"]]
        match_start, match_end = int(window["start_ns"]), int(window["end_ns"])
        first, limit = int(record["start_ns"]), int(record["end_ns"])
        if not first <= match_start < match_end <= limit:
            raise ValueError("Moment bounds are outside the recording")
        start = max(first, match_start-round(context*1e9))
        end = min(limit, match_end+round(context*1e9))
        topics = list(dict.fromkeys([PREFIX+"/robot/ee_pose", PREFIX+"/command", *window.get("topics", [])]))
        if request.get("include_cameras"):
            topics += ["/observation/images/agentview_rgb", "/observation/images/eye_in_hand_rgb"]
        topics = list(dict.fromkeys(topics))
        result = slice_data(client, dict(name=window["name"], start_ns=str(start), end_ns=str(end), topics=topics,
                                        query=window.get("query") or request.get("query"), source_sha256=record["source_sha256"]),
                            manifest_only=True)
        manifest = result["manifest"]
        manifest.update(title=record["title"], suite=record["suite"], task=record["task"],
                        match_start_ns=str(match_start), match_end_ns=str(match_end), match_topics=window.get("topics", []),
                        context_s=context)
        if window.get("source_query") and not manifest.get("query"):
            manifest["source_query"] = window["source_query"]
        clips[manifest["id"]] = manifest
    return dict(items=list(clips.values()))


def group_export(client, request, recordings):
    items = request.get("items", [])
    if not items or len(items) > 100:
        raise ValueError("Group export requires one to 100 included moments")
    allowed = {r["name"] for r in recordings}
    buffer, hashes, budget = BytesIO(), {}, 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in items:
            if item["name"] not in allowed:
                raise ValueError("Group member is outside the archive")
            result = slice_data(client, item, export=True)
            if result["manifest"]["id"] != item["id"] or result["manifest"]["counts"] != item["counts"]:
                raise ValueError("Pinned clip identity or sample counts changed")
            packed = base64.b64decode(result["archive"])
            budget += len(packed)
            if budget > 128*1024*1024:
                raise ValueError("Export exceeds 128 MiB; use smaller groups or omit cameras")
            with zipfile.ZipFile(BytesIO(packed)) as clip:
                for entry in clip.namelist():
                    path = "clips/" + item["id"] + "/" + entry
                    content = clip.read(entry)
                    archive.writestr(path, content)
                    hashes[path] = sha256(content).hexdigest()
        content = json.dumps(dict(group=request["group"], included_items=items,
                                  episode_boundaries="Each clip is independent; no concatenation across recordings."), indent=2).encode()
        archive.writestr("group.json", content)
        hashes["group.json"] = sha256(content).hexdigest()
        archive.writestr("sha256.json", json.dumps(hashes, indent=2).encode())
    return dict(archive=base64.b64encode(buffer.getvalue()).decode(), clips=len(items))


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class Workbench:
    """One SDK connection and a revision-checked index of the imported archive."""

    def __init__(self, client):
        self.client = client
        self.archive = {}
        self.by_name = {}
        self.revision = None
        self.generation = None
        self.check_after = 0
        self.search_result = lru_cache(maxsize=64)(self._search)
        self.evidence_result = lru_cache(maxsize=32)(self._explain)

    def refresh(self, generation, thumbnails):
        changed = generation != self.generation
        if changed or time.monotonic() >= self.check_after:
            def inspect(row, sequence, meta):
                topics = sorted(t for t in sequence.topics if t.startswith(PREFIX + "/"))
                period = round(1e9 / meta["fps"])
                row.update(samples=meta["samples"], fps=meta["fps"], duration_s=(meta["samples"]-1)/meta["fps"],
                           start_ns=str(sequence.timestamp_ns_min), end_ns=str(sequence.timestamp_ns_max + period),
                           semantic_topics=len(topics), ready=PREFIX + "/motion" in topics,
                           objects=[t.rsplit("/", 1)[-1].replace("_", " ") for t in topics if "/objects/" in t],
                           source_sha256=meta["source_sha256"], goal=meta["goal"])
                identity = [row, meta.get("bddl_sha256"), sequence.created_timestamp, sequence.updated_timestamps,
                            sequence.total_size_bytes, sorted(sequence.topics)]
                row["revision"] = sha256(encoded(identity).encode()).hexdigest()
                previous = self.by_name.get(row["name"], {})
                if not changed and previous.get("revision") == row["revision"] and "thumbnail" in previous:
                    row["thumbnail"] = previous["thumbnail"]
                elif thumbnails:
                    row["thumbnail"] = self.thumbnail(sequence, meta)

            archive = library(self.client, inspect)
            records = archive["recordings"]
            revision = sha256(encoded([(r["name"], r["revision"]) for r in records]).encode()).hexdigest()
            if changed or revision != self.revision:
                self.search_result.cache_clear()
                self.evidence_result.cache_clear()
            self.archive = archive
            self.by_name = {r["name"]: r for r in records}
            self.generation, self.revision = generation, revision
            self.check_after = time.monotonic() + 60

        if thumbnails:
            for row in self.archive["recordings"]:
                if "thumbnail" not in row:
                    sequence = self.client.sequence_handler(row["name"])
                    try:
                        row["thumbnail"] = self.thumbnail(sequence, sequence.user_metadata["libero"])
                    finally:
                        sequence.close()

    @staticmethod
    def thumbnail(sequence, meta):
        camera = "/observation/images/agentview_rgb"
        if camera not in sequence.topics:
            return None
        start = sequence.timestamp_ns_min
        stream = sequence.get_topic_handler(camera).get_data_streamer(start, start + 1)
        first = next(iter(stream), None)
        return preview_image(first.get_data(CompressedImage).data, meta["image_convention"]) if first else None

    def _search(self, key):
        return search(self.client, json.loads(key), self.archive["recordings"])

    def _explain(self, key):
        return explain(self.client, json.loads(key))

    def evidence(self, request):
        query = request.get("query") or {}
        key = {k: request[k] for k in ("name", "start_ns", "end_ns", "topics") if k in request}
        key["query"] = {"conditions": query.get("conditions")}
        return dict(self.evidence_result(encoded(key)), query=query)

    def run(self, request, generation=0):
        request = dict(request)
        action = request["action"]
        include_preview = request.pop("include_preview", False)
        self.refresh(generation, thumbnails=action in ("catalog", "warm"))
        records = self.archive["recordings"]
        if action == "library":
            keys = ("name", "suite", "task", "title", "native", "demo", "cameras", "bddl")
            return dict(suites=self.archive["suites"], recordings=[{k: r[k] for k in keys} for r in records])
        if action in ("catalog", "warm"):
            result = dict(**self.archive, fields=[public_field(f) for f in FIELDS], presets=PRESETS,
                          semantic_version=PREFIX, revision=self.revision)
            initial = next((p for p in PRESETS if p["id"] == request.get("initial_preset")), None)
            if initial:
                result["initial"] = self.run(dict(action="search", host=request["host"], port=request["port"],
                                                  conditions=initial["conditions"], minimum=initial["minimum"],
                                                  gap=.051, suite="", name="", group_id="", include_preview=include_preview),
                                             generation)
            return {"presets": [p["id"] for p in PRESETS]} if action == "warm" else result
        if action == "search":
            result = self.search_result(encoded(request))
            if include_preview and result["windows"]:
                win = result["windows"][0]
                query = {k: v for k, v in request.items() if k not in ("host", "port", "action", "scope_windows")}
                try:
                    preview = self.evidence(dict(win, query=query))
                except Exception as error:
                    # The matches remain usable if an individual stream needs to be retried.
                    return dict(result, revision=self.revision, preview_error=str(error))
                return dict(result, revision=self.revision, preview=preview)
            return dict(result, revision=self.revision)
        if action == "collect":
            return collect(self.client, request, records)
        if action == "group_export":
            return group_export(self.client, request, records)
        if request.get("name") not in self.by_name:
            raise ValueError("Recording is outside the imported four-suite catalog")
        if action == "explain":
            return self.evidence(request)
        if action == "schema":
            return schema(self.client, request)
        if action == "series":
            return series(self.client, request)
        if action in ("slice", "manifest", "export"):
            return slice_data(self.client, request, export=action == "export", manifest_only=action == "manifest")
        raise ValueError("Unknown workbench operation")


def execute(request):
    with MosaicoClient.connect(request["host"], request["port"]) as client:
        return Workbench(client).run(request)


def serve(host, port):
    with MosaicoClient.connect(host, port) as client:
        session = Workbench(client)
        for line in sys.stdin.buffer:
            try:
                request = json.loads(line)
                result = session.run(request, request.pop("_generation", 0))
            except (ValueError, KeyError, TypeError) as error:
                result = {"error": str(error)}
            except Exception as error:
                result = {"service_error": str(error)}
            print(json.dumps(result, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(sys.argv[2], int(sys.argv[3]))
        raise SystemExit(0)
    try:
        print(json.dumps(execute(json.load(sys.stdin)), separators=(",", ":")))
    except Exception as error:
        print(json.dumps({"error": str(error)}))
        raise SystemExit(1)
