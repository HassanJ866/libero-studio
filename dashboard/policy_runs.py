"""Durable, single-flight policy attempts shared by the studio and its worker."""

from datetime import datetime, timezone
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Lock
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
COLLECTION = "https://huggingface.co/collections/lerobot/benchmarks-69df512286c373635b25b0af"
MODELS = {
    "smolvla": dict(
        id="smolvla",
        label="SmolVLA",
        repo="lerobot/smolvla_libero",
        revision="a24f1f380461b665158d52acd140152c79e8b36d",
        weights_sha256="9a9f6413e42c0f332fccbce9a0dc796af2790f82cf002f791cdbf7e01e1afca8",
        backbone="HuggingFaceTB/SmolVLM2-500M-Video-Instruct",
        backbone_revision="7b375e1b73b11138ff12fe22c8f2822d8fe03467",
        action_steps=10,
        denoising_steps=1,
    )
}
SUITES = {
    s: tasks for s, tasks in json.loads((ROOT / "libero_suites.json").read_text()).items() if s != "libero_90"
}
OUTPUT = Path(
    os.environ.get("MOSAICO_POLICY_RUNS", Path.home() / ".cache" / "mosaico-libero" / "policy-runs")
)
FINAL = {"ready", "failed", "interrupted"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def atomic_text(path, content):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp.write(content)
    for attempt in range(6):
        try:
            os.replace(temp.name, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.04)


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def launch_gate(root):
    """Serialize starts across studio ports sharing the same local simulator."""
    with (root / ".start.lock").open("a+b") as gate:
        if os.name == "nt":
            import msvcrt

            if gate.tell() == 0:
                gate.write(b"0")
                gate.flush()
            gate.seek(0)
            msvcrt.locking(gate.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(gate.fileno(), fcntl.LOCK_EX)
        # Closing the descriptor releases the OS lock, including on process exit.
        yield


def status(folder):
    return json.loads((folder / "run.json").read_text(encoding="utf-8"))


def save(folder, run):
    run["updated"] = utc()
    atomic_text(folder / "run.json", json.dumps(run, indent=2))
    refresh_table(folder.parent)


def refresh_table(root):
    attempts = sorted((status(f.parent) for f in root.glob("*/run.json")), key=lambda r: r["created"])
    rows = [
        "# LIBERO policy runs",
        "",
        "Last verified refresh " + utc(),
        "",
        "| Milestone | " + " | ".join(r["id"][:8] for r in attempts) + " |",
        "| --- | " + " --- |" * len(attempts),
    ]
    for label, value in [
        ("Suite", lambda r: {"libero_10": "LIBERO-Long"}.get(r["suite"], r["suite"].replace("_", "-"))),
        ("Task", lambda r: r.get("instruction") or r["task"].replace("_", " ")),
        ("Model", lambda r: r["model"]["repo"] + "@" + r["model"]["revision"][:8]),
        ("Seed", lambda r: str(r["seed"])),
        ("Stage", lambda r: r["stage"]),
        ("Initial layout", lambda r: str(r.get("initial_state_index", "Pending"))),
        ("Applied actions / step limit", lambda r: f"{r.get('steps',0)} / {r.get('max_steps','pending')}"),
        ("Closed-loop predictions", lambda r: str(r.get("predictions", "Pending"))),
        ("Terminal geometry poses checked", lambda r: str(r.get("verified_geoms", "Pending"))),
        (
            "LIBERO goal / completed episodes",
            lambda r: (
                ("1 / 1" if r["success"] else "0 / 1")
                if r.get("success") is not None
                else ("Partial" if r["stage"] in FINAL else "Pending")
            ),
        ),
        ("3D replay", lambda r: "Verified" if r["stage"] == "ready" else r.get("error") or "Pending"),
    ]:
        rows.append(
            "| "
            + label
            + " | "
            + " | ".join(value(r).replace("|", "/").replace("\n", " ") for r in attempts)
            + " |"
        )
    atomic_text(root / "updates_table.md", "\n".join(rows) + "\n")


def studio_python():
    python = Path(sys.executable)
    if os.name == "nt" and python.name.lower() == "pythonw.exe":
        return python.with_name("python.exe")
    return python


def runtime_python():
    override = os.environ.get("MOSAICO_POLICY_PYTHON")
    if override:
        path = Path(override)
        if not path.is_file():
            raise ValueError("MOSAICO_POLICY_PYTHON must point to the policy environment's Python executable")
        return path
    candidates = [
        ROOT.parent / ".venv-policy" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
        Path.home() / "anaconda3/envs/vla_bench_py312" / ("python.exe" if os.name == "nt" else "bin/python"),
    ]
    return next((p for p in candidates if p.is_file()), studio_python())


class PolicyRuns:
    def __init__(self, host, port, container, studio_port, root=OUTPUT):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.connection = dict(
            host=host,
            port=port,
            container=container,
            studio_port=studio_port,
            sdk_python=str(studio_python()),
        )
        self.lock = Lock()
        self.processes = {}

    def get(self, identity):
        if (
            not re.fullmatch(r"[0-9a-f]{32}", identity or "")
            or not (self.root / identity / "run.json").is_file()
        ):
            raise ValueError("Unknown policy run")
        run = status(self.root / identity)
        proc = self.processes.get(identity)
        exited = proc is not None and proc.poll() is not None
        if exited:
            self.processes.pop(identity, None)
        if run["stage"] not in FINAL:
            stale = proc is None and time.time() - (self.root / identity / "run.json").stat().st_mtime > 240
            if exited or stale:
                run = status(self.root / identity)
                if run["stage"] not in FINAL:
                    run.update(
                        stage="interrupted", error="The rollout worker stopped before publishing its result."
                    )
                    save(self.root / identity, run)
        run["can_retry_replay"] = run["stage"] in {"failed", "interrupted"} and (
            self.root / identity / "trajectory.h5"
        ).is_file()
        return run

    def list(self):
        return sorted(
            (self.get(f.parent.name) for f in self.root.glob("*/run.json")),
            key=lambda r: r["created"],
            reverse=True,
        )

    def start(self, request):
        model, suite, task = (request.get(k) for k in ("model", "suite", "task"))
        seed = request.get("seed", 0)
        if (
            not all(isinstance(v, str) for v in (model, suite, task))
            or model not in MODELS
            or task not in SUITES.get(suite, [])
        ):
            raise ValueError("Choose an available policy and LIBERO task")
        if type(seed) is not int or not 0 <= seed <= 2**31 - 1:
            raise ValueError("Seed must be an integer between 0 and 2147483647")
        with self.lock, launch_gate(self.root):
            for active in self.list():
                if active["stage"] not in FINAL:
                    if (active["model"]["id"], active["suite"], active["task"], active["seed"]) == (
                        model,
                        suite,
                        task,
                        seed,
                    ):
                        return active
                    raise ValueError(
                        "A policy run is already using the simulator. Its progress is in Recent runs."
                    )
            python = runtime_python()
            identity = uuid4().hex
            folder = self.root / identity
            folder.mkdir()
            run = dict(
                id=identity,
                created=utc(),
                stage="queued",
                model=MODELS[model],
                suite=suite,
                task=task,
                seed=seed,
                steps=0,
                success=None,
                fps=20,
                python=str(python),
            )
            return self.launch(folder, run, python)

    def retry_replay(self, identity):
        with self.lock, launch_gate(self.root):
            run = self.get(identity)
            folder = self.root / identity
            if run["stage"] == "ready" or run["stage"] not in FINAL:
                return run
            if not (folder / "trajectory.h5").is_file():
                raise ValueError("This attempt did not finish recording a trajectory")
            if any(item["stage"] not in FINAL for item in self.list()):
                raise ValueError("Wait for the current run to finish before retrying")
            run.update(stage="archiving", error=None)
            run.pop("can_retry_replay", None)
            return self.launch(folder, run, runtime_python())

    def launch(self, folder, run, python):
        atomic_text(folder / "connection.json", json.dumps(self.connection))
        save(folder, run)
        env = os.environ.copy()
        if os.name == "nt":
            env["PATH"] = os.pathsep.join(
                [
                    str(python.parent / "Library/bin"),
                    str(python.parent / "Scripts"),
                    str(python.parent),
                    env["PATH"],
                ]
            )
        try:
            with (folder / "worker.log").open("ab") as log:
                self.processes[run["id"]] = subprocess.Popen(
                    [str(python), "-B", "-u", str(ROOT / "policy_worker.py"), str(folder)],
                    cwd=ROOT.parent,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=NO_WINDOW,
                )
        except OSError as exc:
            run.update(stage="failed", error=str(exc))
            save(folder, run)
            raise
        return run
