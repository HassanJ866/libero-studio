<p align="center">
  <img src="media/libero-studio-banner.webp" alt="LIBERO Studio banner showing an orbitable robot replay with synchronized scene and wrist cameras" width="100%">
</p>

<p align="center">
  Search robot demonstrations, replay the moments that match, and export the clips you want to keep.
</p>

<p align="center">
  <a href="https://hassanj866.github.io/libero-studio/">Open LIBERO Studio</a> ·
  <a href="#run-locally">Run locally</a> ·
  <a href="#repository-layout">Repository layout</a>
</p>

LIBERO Studio is a workbench for inspecting simulated robot manipulation. The showcase covers **40 demonstrations across four LIBERO suites**. Search by measured signals, inspect a match with two camera views and 3D replay, then review and export selected intervals. [LIBERO benchmark](https://github.com/Lifelong-Robot-Learning/LIBERO)

## Workflow

### Find a moment and inspect the evidence

Ask when the gripper opened while an object was raised. Each result points to an interval in the source recording. Camera frames and plots share the same playback cursor. Open the 3D view to inspect the robot and scene from another angle, or open the query recipe to see the underlying Python.

![Search results beside synchronized camera frames and the object-height and gripper signals that matched](media/search.webp)

### Review and export clips

Save matching intervals into a group, review each clip, then search within that group or export it. The ZIP contains independent clips, manifests, and checksums for the included data.

![Groups workspace showing a curated set of object-lift and gripper-open clips](media/groups.webp)

### Run a policy and replay the result

Run the LIBERO-tuned SmolVLA checkpoint on a task instruction. The studio records the simulator rollout and reads it back through Mosaico for playback. LIBERO's goal predicate determines the outcome. Runs that reach the step limit can also be replayed. [SmolVLA checkpoint](https://huggingface.co/lerobot/smolvla_libero)

![Policies workspace replaying the recorded scene and wrist cameras from a SmolVLA rollout](media/policies.webp)

## Run locally

The dashboard uses a running Mosaico daemon and its Python SDK. If you already have the studio's SDK container, mount this checkout at `/repo` and follow the [container launch instructions](dashboard/README.md#run-and-verify). For a local Python environment, start the daemon using the [Mosaico setup guide](mosaico/docs/main/docs/getting_started.md), then install the SDK and replay dependencies from this repository.

```sh
python -m pip install ./mosaico/mosaico-sdk-py -r dashboard/requirements.txt "mujoco==3.8.0" scipy
python -B dashboard/server.py --host 127.0.0.1 --port 6726 --listen-port 8771
```

Open [LIBERO Studio on port 8771](http://127.0.0.1:8771/). Connect to an existing LIBERO archive to explore recordings immediately. For a fresh archive, install the compatible Alchemy runtime before importing demonstrations. The [studio guide](dashboard/README.md) covers import, semantic enrichment, and the separate policy environment.

## Open the showcase

[Open LIBERO Studio](https://hassanj866.github.io/libero-studio/) to search and replay all 40 demos and watch three recorded SmolVLA rollouts. The public showcase runs in the browser and saves clip groups locally. Use the [local Docker setup](deploy/README.md#run-the-full-studio-with-docker) to import other demonstrations or execute a new policy run.

## Repository layout

| Path | Contents |
| --- | --- |
| [`dashboard/`](dashboard/) | Studio UI, API server, replay, clip review, and policy execution |
| [`libero_native/`](libero_native/) | LIBERO HDF5 ingestion, typed semantic enrichment, and SDK compatibility patch |
| [`mosaico/`](mosaico/) | Exact upstream Mosaico source snapshot at [`70eee61`](https://github.com/mosaico-labs/mosaico/commit/70eee61bb2ed6f462440b791ab598556baab2a75) |
| [`media/`](media/) | Banner and screenshots from the recorded studio demo |
| [`deploy/`](deploy/) | Local Docker runtime, browser archive exporter, and verified source manifest |

Mosaico supplies typed storage, native queries, and time-range streaming. The studio's code and compatibility patch live alongside the upstream snapshot. Git ignores the local run directory, Python environments, and dotenv files.

## Credits

Built on [Mosaico](https://github.com/mosaico-labs/mosaico) and [Mosaico Alchemy](https://github.com/mosaico-labs/mosaico-alchemy). Demonstrations come from [LIBERO by Liu et al.](https://arxiv.org/abs/2306.03310), and policy playback uses [LeRobot](https://github.com/huggingface/lerobot). See the [project license](LICENSE) and [upstream license](mosaico/LICENSE).
