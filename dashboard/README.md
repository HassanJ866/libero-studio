# Mosaico LIBERO Studio

The studio at **http://127.0.0.1:8771/** demonstrates Mosaico's native typed queries, temporal windows, topic inspection and selective streaming using demo 0 of all 40 tasks in LIBERO-Spatial, Object, Goal and Long. The Policies workspace runs SmolVLA on those task instructions and records each new simulation in Mosaico.

## Demo walkthrough

1. Open **Search**. It runs a real query for an open gripper command while an object is raised. Each row is one matching interval. Choose another row to see camera frames and typed signals at that time. On a phone, **Results** returns to the list.
2. Click any of the eleven **Preset moments** tabs. The current recording scope carries across tabs. Arrow keys move between tabs and Enter runs the focused preset. The address bar links back to that preset and its scope. The suite counts above the matches filter the current results immediately. **Edit query** changes the signals and timing and includes the Python recipe. An edited combination gets a **Custom query** tab.
3. The evidence panel starts with both recorded cameras at the first in-range sample. **Play moment** plays both cameras through the highlighted interval with a shared signal cursor and up to 0.75 s of context on either side. Brief events play at half speed. **Open 3D replay** opens that exact interval in the simulator scene. **Source data** contains schemas, provenance and the optional stream reader.
4. Use **Select moment** for one result or **Select multiple** for a batch. Selections survive searches and reloads in the same browser tab. **Save to group** lets you remove individual choices and create a named group or append to an existing one. The default clip uses the exact interval. Surrounding context and camera export are optional.
5. Open **Groups** to review saved clips. **Review next** starts with the first pending decision. Inspect the evidence or open 3D replay, then choose **Keep & next** or **Exclude & next**. The **Excluded** filter offers **Restore**.
6. **Query these clips** runs a new query restricted to the included intervals. **Export** shows the included clip count and downloads a ZIP with independent clips, manifests and checksums. Both operations include kept clips and clips awaiting review.
7. Open **Policies**. The **Model** dropdown above **Task suite** lists LeRobot’s LIBERO checkpoints alphabetically by model name. It opens with `smolvla_libero` selected. Choose a suite and instruction and press **Run SmolVLA**. The scene and wrist cameras update during execution. When the run is ready, orbit the 3D replay, jump to a gripper command or verified goal, or switch to **Both cameras**. Recent runs offer the same controls immediately. To explore another checkpoint, select its name and choose **View on Hugging Face**.

For a live demonstration, open **Raised + open** and press **Play moment** on the first Long-suite result. The moka pot remains above the height threshold during the open command at 13.10–13.60 s. Select **Object lowers**, choose **Spatial** in the results list, and play a one-sample event at half speed. The suite counts, cameras and plots come from the loaded recordings.

## Hugging Face policy execution

The studio runs the public LIBERO-finetuned SmolVLA from LeRobot's Benchmarks collection. It pins the evaluation checkpoint and tokenizer, verifies the weights by SHA-256 and uses the checkpoint's normalization and action postprocessor. The UI offers the 40 benchmark instructions from Spatial, Object, Goal and Long. LIBERO's BDDL predicate determines whether the model reached the goal. Runs that reach their step limit also produce a playable episode. [Checkpoint](https://huggingface.co/lerobot/smolvla_libero/tree/a24f1f380461b665158d52acd140152c79e8b36d) · [Collection](https://huggingface.co/collections/lerobot/benchmarks-69df512286c373635b25b0af) · [LeRobot simulation guide](https://huggingface.co/docs/lerobot/simulation)

- **Inputs and controls.** Each prediction receives the task instruction, a 256 × 256 scene and wrist image, and eight measured end-effector and gripper values. LeRobot applies its LIBERO image and rotation transforms. The demo profile takes one flow denoising step and executes ten predicted relative OSC actions at a time before taking a fresh observation. LIBERO applies each action at 20 Hz of simulator time. A local CPU can take minutes to generate a few seconds of motion.
- **Evidence.** Each HDF5 sample pairs the applied action with its resulting simulator state, reward, termination flag, observations and two camera frames. The initial settled state is stored separately. Replay time zero is the first post-action sample. The runner captures reset-time fixture transforms in the scene XML and verifies every terminal geometry position and rotation against the live MuJoCo model. Alchemy ingests a dedicated `rollout_0` sequence with policy provenance. The studio reads the three streams back before preparing the animated GLB and two MP4s.
- **Runtime.** Use an isolated Python 3.12 policy environment with the SmolVLA dependencies, LIBERO benchmark assets and MuJoCo rendering. The exercised setup uses LeRobot commit `d656da8ccca5989ff0a2207e81fbfa2c2d5bafb1`, LIBERO commit `8f1084e3132a39270c3a13ebe37270a43ece2a01`, PyTorch 2.10.0, Transformers 5.3.0, robosuite 1.4.0 and MuJoCo 3.8.0. Point `MOSAICO_POLICY_PYTHON` at its Python executable or use a repository-local `.venv-policy`. The studio also discovers the existing Windows `vla_bench_py312` environment. CUDA is used when PyTorch reports it available. The SDK and Alchemy use the studio's configured client container or SDK interpreter.
- **Persistence.** Attempts, original HDF5 recordings, logs and the refreshed `updates_table.md` live under `~/.cache/mosaico-libero/policy-runs`. Set `MOSAICO_POLICY_RUNS` to change the location. Closing the tab leaves its worker running. Saved run URLs reopen without inference. A completed HDF5 can be republished by running `policy_worker.py <run-directory>` in the policy environment while the studio is running.
- **Additional models.** Register a pinned model in `policy_runs.py` and an `ActionPolicy` implementation in `policy_models.py`. Each adapter consumes a measured observation and instruction and returns one seven-dimensional LIBERO action. The shared simulator, goal check, archiver and player handle the episode. A world model producing only predicted video would need its own trajectory producer and an explicit predicted-media view. The current 3D view plays measured simulator states.

Run `python -B dashboard/verify_policy.py <run-id>` with the policy interpreter to compare the source recording against the live studio. The check reads native timestamps, actions and states, decodes every video timestamp, compares camera pixels at three points, and checks each visible mesh against MuJoCo at the start, midpoint and end.

The published policy metadata also makes successful, geometry-verified rollouts discoverable directly from Mosaico.

```python
from mosaicolabs import MosaicoClient, QuerySequence

scope = (QuerySequence()
         .with_user_metadata("policy_run.model.repo", eq="lerobot/smolvla_libero")
         .with_user_metadata("policy_run.verified_geoms", gt=0)
         .with_user_metadata("policy_run.success", eq=True))
with MosaicoClient.connect("127.0.0.1", 6726) as client:
    for match in client.query(scope) or []:
        print(match.sequence.name)
```



The studio reuses an SDK connection and an index of recording bounds, source hashes and native update timestamps. It checks archive revisions at most one minute apart during use. An import invalidates the index immediately. At startup the default result is prepared first, then the reader prepares the other published presets when idle. Group queries resolve current membership and exclusions on the server. Bounded caches reuse successful reads. The browser fetches a desktop result and its first two camera frames together and defers the 3D engine until replay opens.

All foreground queries and preview loads use the shared circular loading screen. It appears after 150 ms of pending work. Returning to a recent archive preset can use the result and its evidence already in the tab.

**Lift-to-open timing across suites** is a prepared group with eight camera-backed clips. Each pair comes from the same recording and contains an object lift onset followed by its next gripper-open command. Group rows show the time between the two match starts. The preparation checks every predicate and both camera timestamps before including a clip, then verifies the exported files against their checksums.

Showcase preparation builds this group after preparing the replay media. Its stable creation key preserves later review decisions when preparation is repeated. The standalone `prepare_review_group.py` uses the same preparation path.

## Native operations

- Queries use `QuerySequence`, `QueryTopic` and typed `QueryOntologyCatalog` expressions. Conditions on one topic are combined before temporal clustering. Conditions across topics use the SDK's `intersect()` API.
- Aggregate predicates select complete recordings using native statistics. Sample queries and temporal window queries remain a separate phase. The downloadable Python recipes execute the same native operations.
- Clip retrieval uses `SequenceHandler.get_data_streamer(topics, start_timestamp_ns, end_timestamp_ns)`, with an inclusive start and exclusive end. This is separate from the full-episode replay cache. Clip bounds may fall between recorded samples.
- Match explanations read the relevant numeric topics through SDK time-range streamers, evaluate each displayed predicate against the returned values, and show its measured matching-sample count. Aggregate predicates are explicitly labeled as whole-recording filters.
- Groups are curated working sets, distinct from the starter query examples. Only an explicit save adds verified clips to a group. Each membership pins its source interval and query. Adding the same clip again preserves the existing review decision. Group names and reviews live in a small studio metadata store at `~/.cache/mosaico-libero/dashboard/collections-v1.json`; recordings stay in Mosaico.
- Group refinement uses Mosaico's native `QueryResponse.to_query_sequence()` chaining primitive to lock the recording domain. The studio then intersects the native temporal results with the exact saved member intervals. Overlapping member intervals are merged for search coverage. Aggregate filters cannot widen that scope.
- Export rechecks pinned source hashes, clip identities and message counts. A group ZIP contains `group.json`, independent `clips/<id>/` datasets, and file checksums. Excluded clips are omitted. This is curated extraction, not an automatically training-ready format.
- Earlier v1 clips remain available as **Previously saved moments**. The first extended metadata write preserves `collections-v1.pre-groups.json`. No original recording or previous clip is deleted during this change.

## Semantic enrichment contract

`libero_native/semantic.py` adds topics under `/semantic/v1/` through an SDK sequence update session. The original `/timeseries`, camera topics and sequence metadata are preserved.

- Arm joints use canonical `RobotJoint`, named from the recorded scene, with positions in radians. Gripper joints use metres. Unrecorded velocities and efforts are empty arrays.
- EE poses use canonical `Pose` in the right-handed, Z-up MuJoCo world. LIBERO's recorded axis-angle orientation is converted to an xyzw quaternion and checked against the recorded robot-state quaternion.
- Source reference: [LIBERO create_dataset.py at 8f1084e](https://github.com/Lifelong-Robot-Learning/LIBERO/blob/8f1084e3132a39270c3a13ebe37270a43ece2a01/scripts/create_dataset.py#L184).
- Original source-index alignment is preserved: EE observations are post-action; simulator states retain their original indexed state. These streams are recorded simulator data, not vision estimates or newly executed policies.
- Controller inputs remain normalized commands. A positive gripper command means close, and a negative command means open; this is distinct from measured gripper position.
- EE speed is derived from recorded positions and timestamp differences. Its first value is a zero sentinel with `speed_valid=false`. Low movement requires a valid speed at most 20 mm/s. Object height comes from the recorded free-joint Z position; lift/lower onsets use 2 cm excursions. Object vertical speed uses a zero first-sample sentinel.
- Reward and done are original dataset labels; they are not new success evaluations.
- Each topic records source sequence/topic, source and BDDL hashes, transformation hash, timestamp hash, units, origin and sample count. Every persisted row is read back and compared with its expected source transformation.
- Semantic v1 is immutable. A changed transformation or schema requires a new versioned destination; an existing v1 topic with a different transformation hash is rejected. Enrichment session locators are retained in `runs/semantic-v1/progress.json` for targeted rollback through Mosaico's session APIs.

Enrichment writes a local summary to `runs/semantic-v1/updates_table.md`. The current archive contains 7,091 source steps and 440 additional typed topics across the 40 recordings.

## Run and verify

To import LIBERO HDF5 files or archive policy rollouts from a local SDK environment, install Mosaico Alchemy from commit [`1b702ce`](https://github.com/mosaico-labs/mosaico-alchemy/commit/1b702ce60a3f8a04327948f2d0c3c842c7ccc130). Apply [`alchemy-sdk.patch`](../libero_native/alchemy-sdk.patch) in that Alchemy checkout before installing it into the same environment as the Mosaico SDK. The patch adapts Alchemy to the vendored SDK.

Import a downloaded LIBERO demonstration by pairing its HDF5 with the corresponding BDDL file.

```sh
python -B -m libero_native.ingest /path/to/task_demo.hdf5 /path/to/task.bddl --demo demo_0
```

For the 40-task showcase, the SDK container can run `python -B dashboard/bulk_import.py` and then `python -B dashboard/enrich_all.py` from the host with the container arrangement below. The first helper imports demo 0 for each task. The second writes the typed signals used by Search.

The existing `mosaico-libero-client`, `mosaico-libero-mosaicod-1` and database containers supply the SDK and backend. Configure the client to mount the LIBERO Studio checkout at `/repo` read-only, with `dashboard/` and `libero_native/` directly below it. Start or restart port 8771 from the repository with:

```powershell
.\dashboard\start_studio.ps1
```

The launcher uses windowless Python, redirects logs to `runs/studio/`, and only replaces the matching studio process on the selected port. Worker launches suppress Windows console allocation.

```powershell
python -B dashboard/verify_showcase.py
```

This uses the running API to verify every published preset and both first-frame timestamps, four-suite scoping, terminal samples, non-grid intervals, camera counts, exported ZIP checksums and invalid requests. It saves one example clip per suite and reuses existing clip identities. Results are in `runs/showcase/verification.json`.

```powershell
python -B dashboard/verify_groups.py
```

This checks old-clip compatibility, explicit additions, multi-query grouping across four suites, reversible exclusions, scoped queries, camera timestamps, signal predicates and included-only exports. Its verification group is archived afterwards; no canned query groups are added to the user's workspace. Results are in `runs/showcase/groups_verification.json`.

`enrich_all.py` resumes enrichment with atomic progress files and an independent minute heartbeat. `prepare_showcase.py` prepares and verifies all 40 GLBs and 80 camera videos through the live service; its stable table is `runs/showcase/updates_table.md`. Launch unattended helpers with windowless Python as in `start_studio.ps1`.

## Current bounds

Clips are limited to 30 seconds and 20 distinct streams, with a 20,000-message retrieval limit. The imported demonstrations all fit within those bounds. ZIP camera frames preserve the source's image convention; browser thumbnails are corrected for the recorded OpenGL convention. Byte counters describe returned payload representations, not internal storage scan savings. The native LeRobot exporter requires a separate mapping for these native LIBERO imports; this demo exports JSONL, original camera files and manifests.
