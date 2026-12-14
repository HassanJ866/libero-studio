"""Map archived episodes to official LIBERO suites and find observed movement.

Suite names come from libero_suite_task_map.py at LIBERO revision
8f1084e3132a39270c3a13ebe37270a43ece2a01. Keep ambiguous matches unassigned.
"""
from functools import lru_cache
import json
from pathlib import Path
import re


def normalize(value):
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def library(client, inspect_record=None):
    from mosaicolabs import QuerySequence

    official = json.loads(Path(__file__).with_name("libero_suites.json").read_text())
    aliases = {}
    for suite, tasks in official.items():
        for task in tasks:
            short = re.sub(r"^.*?_SCENE\d+_", "", task)
            for alias in (short, task):
                aliases.setdefault(normalize(alias), set()).add((suite, task))
    rows = []
    domain = client.query(QuerySequence().with_user_metadata("libero.demo", eq="demo_0"))
    if domain is None:
        raise RuntimeError("Mosaico could not list the imported demonstrations")
    for name in sorted(item.sequence.name for item in domain):
        seq = client.sequence_handler(name)
        try:
            native = seq.user_metadata.get("libero", {})
            if native.get("demo") != "demo_0":
                continue
            bridge_tasks = seq.user_metadata.get("_lerobot_", {}).get("episode", {}).get("tasks", [])
            bddl_name = Path(native.get("bddl") or "").stem
            title = native.get("task") or next(iter(bridge_tasks), None) or bddl_name or name
            key = bddl_name or title
            choices = aliases.get(normalize(key), set())
            env = json.loads(native.get("env_args", "{}"))
            source_suite = Path(env.get("bddl_file", "")).parent.name
            suite = source_suite if source_suite in official else None
            matched = [pair for pair in choices if not suite or pair[0] == suite]
            suite, task = matched[0] if len(matched)==1 else (suite or "unassigned", key)
            if suite not in ("libero_spatial","libero_object","libero_goal","libero_10"):
                continue
            row = dict(name=name, suite=suite, task=task, title=title, native=True, demo=native["demo"],
                       cameras=sum(t.startswith("/observation/images/") for t in seq.topics), bddl=native.get("bddl"))
            if inspect_record is not None:
                inspect_record(row, seq, native)
            rows.append(row)
        finally:
            seq.close()
    return dict(suites=[s for s in official if s!="libero_90"],recordings=rows)


@lru_cache(maxsize=2)
def free_objects(xml):
    import mujoco
    from replay import load_model
    model = load_model(xml)
    return [(model.body(int(model.jnt_bodyid[j])).name.removesuffix("_main").replace("_"," "),
             1+int(model.jnt_qposadr[j])+2)
            for j in range(model.njnt) if model.jnt_type[j]==mujoco.mjtJoint.mjJNT_FREE]


def motion_events(client, names, event):
    import numpy as np
    found = []
    for name in names:
        seq = client.sequence_handler(name)
        try:
            native = seq.user_metadata.get("libero")
            objects = free_objects(native["model_xml"]) if native and event in ("lift","lower") else []
            if event in ("lift","lower") and not objects:
                continue
            stamps, values = [], []
            for message in seq.get_topic_handler("/timeseries").get_data_streamer():
                payload = message.data.model_dump()
                row = payload.get("raw_data",payload)
                stamps.append(message.timestamp_ns)
                values.append([row["states"][k] for _,k in objects] if objects else row["action"][:6])
            if len(stamps)<2:
                continue
            if objects:
                # Report each directional excursion once. Rearm after a 2 cm reversal.
                for column,(label,_) in enumerate(objects):
                    heights=np.asarray(values)[:,column] * (1 if event=="lift" else -1)
                    low=peak=heights[0]
                    armed=True
                    for i,v in enumerate(heights[1:],1):
                        low=min(low,v)
                        if armed and v-low>=0.02:
                            found.append(dict(name=name,timestamp=str(stamps[i]),object=label))
                            peak=v
                            armed=False
                        elif not armed:
                            peak=max(peak,v)
                            if peak-v>=0.02:
                                low=v
                                armed=True
            else:
                # Suppress joystick jitter and report sustained command onsets.
                moving=np.max(np.abs(values),axis=1)>=0.1
                edges=np.diff(np.r_[False,moving,False].astype(int))
                for a,b in zip(np.flatnonzero(edges==1),np.flatnonzero(edges==-1)):
                    if stamps[b-1]-stamps[a]>=150_000_000:
                        found.append(dict(name=name,timestamp=str(stamps[a])))
        finally:
            seq.close()
    return found
