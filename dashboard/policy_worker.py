"""One isolated closed-loop simulation. Its durable recording can be republished independently."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib.metadata import version
from importlib.util import find_spec
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from threading import Event, Lock, Thread
import time
import traceback
from urllib.parse import urlencode
from urllib.request import urlopen

from policy_runs import NO_WINDOW, ROOT, atomic_text, save, status


class Progress:
    def __init__(self, folder):
        self.folder = folder
        self.run = status(folder)
        self.lock = Lock()
        self.stop = Event()
        self.heartbeat = Thread(target=self.refresh, daemon=True)
        self.heartbeat.start()

    def update(self, **fields):
        with self.lock:
            self.run.update(fields)
            save(self.folder, self.run)

    def refresh(self):
        while not self.stop.wait(40):
            try:
                self.update()
            except OSError as exc:
                print(f"Progress refresh will retry: {exc}", flush=True)


def configure_libero(folder):
    """An unattended fresh LIBERO install must never prompt for dataset paths."""
    configured = Path(os.environ.get("LIBERO_CONFIG_PATH", Path.home() / ".libero"))
    if (configured / "config.yaml").is_file():
        return
    package = find_spec("libero.libero")
    if not package or not package.submodule_search_locations:
        raise ImportError("The policy runtime needs the LIBERO benchmark package and assets")
    root = Path(next(iter(package.submodule_search_locations)))
    paths = dict(
        benchmark_root=root,
        bddl_files=root / "bddl_files",
        init_states=root / "init_files",
        assets=root / "assets",
        datasets=root.parent / "datasets",
    )
    for key in ("bddl_files", "init_states", "assets"):
        if not paths[key].is_dir():
            raise FileNotFoundError(f"LIBERO {key} missing from {root}")
    local = folder / "libero-config"
    local.mkdir(exist_ok=True)
    atomic_text(local / "config.yaml", json.dumps({k: str(v) for k, v in paths.items()}))
    os.environ["LIBERO_CONFIG_PATH"] = str(local)


def simulate(progress):
    configure_libero(progress.folder)
    import h5py
    import numpy as np
    import torch
    from PIL import Image
    from lerobot.envs.libero import LiberoEnv, TASK_SUITE_MAX_STEPS
    from libero.libero import benchmark
    from robosuite import macros
    from robosuite.utils.transform_utils import quat2axisangle
    from policy_models import ADAPTERS
    from policy_scene import capture_scene, verify_scene

    run = progress.run
    # The checkpoint's LIBERO processor expects raw OpenGL camera frames.
    # This applies to this isolated process, including installations with custom robosuite macros.
    macros.IMAGE_CONVENTION = "opengl"
    seed = run["seed"]
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    suite = benchmark.get_benchmark_dict()[run["suite"]]()
    task_id = next(i for i in range(suite.n_tasks) if suite.get_task(i).name == run["task"])
    limit = TASK_SUITE_MAX_STEPS[run["suite"]]
    progress.update(
        stage="loading_model",
        max_steps=limit,
        versions={p: version(p) for p in ("torch", "lerobot", "mujoco", "robosuite", "transformers")},
        code_sha256={
            s: sha256((ROOT / s).read_bytes()).hexdigest()
            for s in ("policy_worker.py", "policy_models.py", "policy_scene.py")
        },
    )
    adapter = ADAPTERS[run["model"]["id"]](run["model"])
    progress.update(stage="starting_simulator", device=adapter.device)
    env = LiberoEnv(suite, task_id, run["suite"], obs_type="pixels_agent_pos", episode_index=seed)
    try:
        obs, _ = env.reset(seed=seed)
        sim = env._env
        bddl = Path(env._task_bddl_file)
        fps = sim.env.control_freq
        progress.update(
            stage="executing",
            instruction=env.task_description,
            task_id=task_id,
            initial_state_index=seed % len(env._init_states),
            fps=int(fps),
        )
        tmp = progress.folder / "trajectory.partial.h5"
        with h5py.File(tmp, "w") as h5:
            data = h5.create_group("data")
            data.attrs.update(
                bddl_file_name=bddl.name,
                bddl_text=bddl.read_text(encoding="utf-8"),
                macros_image_convention=macros.IMAGE_CONVENTION,
                env_args=json.dumps(
                    {
                        "env_name": sim.env.__class__.__name__,
                        "env_kwargs": {
                            "control_freq": int(fps),
                            "controller": "OSC_POSE",
                            "control_delta": True,
                            "camera_names": env.camera_name,
                            "camera_widths": 256,
                            "camera_heights": 256,
                        },
                    }
                ),
            )
            demo = data.create_group("rollout_0")
            demo.create_group("obs")
            demo.attrs["init_state"] = sim.get_sim_state()
            scene = capture_scene(sim.env)
            demo.attrs["model_file"] = scene
            datasets = {}
            start = time.perf_counter()
            for index in range(limit):
                action = np.asarray(adapter.act(obs, env.task_description), dtype=np.float32)
                if action.shape != (7,) or not np.isfinite(action).all():
                    raise ValueError("Policy produced an invalid 7-D LIBERO action")
                # LiberoEnv.step auto-resets after success. Capture the terminal physics state first.
                raw, reward, done, _ = sim.step(action)
                success = bool(sim.check_success())
                terminated = bool(done or success)
                obs = env._format_raw_obs(raw)
                ori = quat2axisangle(raw["robot0_eef_quat"].copy())
                row = {
                    "actions": action,
                    "states": sim.get_sim_state(),
                    "robot_states": sim.env.get_robot_state_vector(raw),
                    "rewards": np.uint8(reward),
                    "dones": np.uint8(terminated),
                    "obs/joint_states": raw["robot0_joint_pos"],
                    "obs/gripper_states": raw["robot0_gripper_qpos"],
                    "obs/ee_pos": raw["robot0_eef_pos"],
                    "obs/ee_ori": ori,
                    "obs/ee_states": np.r_[raw["robot0_eef_pos"], ori],
                    "obs/agentview_rgb": raw["agentview_image"],
                    "obs/eye_in_hand_rgb": raw["robot0_eye_in_hand_image"],
                }
                for name, value in row.items():
                    if index == 0:
                        a = np.asarray(value)
                        datasets[name] = demo.create_dataset(
                            name,
                            shape=(0, *a.shape),
                            maxshape=(limit, *a.shape),
                            dtype=a.dtype,
                            chunks=(1, *a.shape) if a.ndim == 3 else True,
                            compression="lzf" if a.ndim == 3 else None,
                        )
                    ds = datasets[name]
                    ds.resize(index + 1, axis=0)
                    ds[index] = value
                steps = index + 1
                if steps == 1 or steps % 10 == 0:
                    h5.flush()
                    pair = np.concatenate(
                        [raw[k] for k in ("agentview_image", "robot0_eye_in_hand_image")], axis=1
                    )
                    if macros.IMAGE_CONVENTION == "opengl":
                        pair = pair[::-1]
                    preview = progress.folder / "cameras.partial.jpg"
                    Image.fromarray(pair).save(preview, quality=86)
                    preview.replace(progress.folder / "cameras.jpg")
                    progress.update(steps=steps, predictions=adapter.predictions, preview_step=steps)
                if terminated:
                    break
            geoms = verify_scene(sim.env, scene, datasets["states"][-1])
            result = dict(
                steps=steps,
                predictions=adapter.predictions,
                success=success,
                verified_geoms=geoms,
                reason="goal" if success else ("terminated" if terminated else "step_limit"),
                inference_seconds=round(time.perf_counter() - start, 2),
            )
            data.attrs["policy_run"] = json.dumps(
                {
                    **{
                        k: run[k]
                        for k in (
                            "id",
                            "model",
                            "suite",
                            "task",
                            "instruction",
                            "seed",
                            "initial_state_index",
                            "fps",
                            "versions",
                            "code_sha256",
                            "device",
                        )
                    },
                    **result,
                    "sample_alignment": "post-action state and both cameras; time zero follows the first applied action",
                }
            )
        tmp.replace(progress.folder / "trajectory.h5")
        progress.update(stage="archiving", **result)
    finally:
        env.close()


def recover_recorded_outcome(progress):
    """The HDF5 commit can survive a worker exit just before the status-file update."""
    import h5py

    with h5py.File(progress.folder / "trajectory.h5") as h5:
        manifest = json.loads(h5["data"].attrs["policy_run"])
    for key in ("id", "suite", "task", "seed"):
        if manifest[key] != progress.run[key]:
            raise ValueError(f"Recorded {key} differs from the requested run")
    if manifest["model"] != progress.run["model"]:
        raise ValueError("The recorded model differs from the requested policy")
    fields = ("steps", "success", "reason", "predictions", "inference_seconds", "verified_geoms")
    progress.update(stage="archiving", **{key: manifest[key] for key in fields})


def publish(progress):
    run = progress.run
    cfg = json.loads((progress.folder / "connection.json").read_text())
    command = (
        ["docker", "exec", "-i", cfg["container"], "python", "-B", "/repo/dashboard/policy_archive.py"]
        if cfg["container"]
        else [cfg.get("sdk_python", sys.executable), "-B", str(ROOT / "policy_archive.py")]
    )
    with (progress.folder / "trajectory.h5").open("rb") as recording:
        proc = subprocess.run(
            [*command, cfg["host"], str(cfg["port"])],
            stdin=recording,
            capture_output=True,
            timeout=900,
            creationflags=NO_WINDOW,
        )
    if proc.returncode:
        raise RuntimeError((proc.stderr or proc.stdout).decode(errors="replace").strip()[-1500:])
    archived = next(
        json.loads(line.removeprefix("POLICY_RESULT="))
        for line in proc.stdout.decode().splitlines()
        if line.startswith("POLICY_RESULT=")
    )
    progress.update(stage="preparing_replay", **archived)

    def prepare(spec):
        view, topic = spec
        params = {"name": run["sequence"]}
        if topic:
            params["topic"] = "/observation/images/" + topic
        url = f"http://127.0.0.1:{cfg['studio_port']}/api/{view}?" + urlencode(params)
        with urlopen(url, timeout=400) as response:
            head = response.read(12)
            valid = head.startswith(b"glTF") if view == "scene" else head[4:8] == b"ftyp"
            if not valid:
                raise ValueError("Invalid prepared replay media")
            while response.read(1024 * 1024):
                pass

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(prepare, [("scene", None), ("video", "agentview_rgb"), ("video", "eye_in_hand_rgb")]))
    progress.update(stage="ready", error=None)


def main(folder):
    progress = Progress(folder)
    try:
        if not (folder / "trajectory.h5").is_file():
            progress.update(stage="loading_runtime", error=None)
            simulate(progress)
        else:
            recover_recorded_outcome(progress)
        for attempt in range(3):
            try:
                progress.update(stage="archiving", publish_attempt=attempt + 1, error=None)
                publish(progress)
                break
            except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
                if attempt == 2:
                    raise
                print(f"Retrying publication of the recorded trajectory: {exc}", flush=True)
                time.sleep(3 * (attempt + 1))
    except Exception as exc:
        traceback.print_exc()
        progress.update(stage="failed", error=f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        progress.stop.set()
        progress.heartbeat.join()
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
