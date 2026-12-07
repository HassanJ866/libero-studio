import { $, button, element, jsonRequest, loading, suiteName, suiteTag, titleCase } from "./studio-ui.js";

// Snapshot of https://huggingface.co/models?author=lerobot&search=libero for offline demos.
const liberoModelRepos = [
  "lerobot/Cosmos3-Edge-Policy-LIBERO",
  "lerobot/Cosmos3-Edge-Policy-LIBERO_10",
  "lerobot/Cosmos3-Nano-Policy-LIBERO",
  "lerobot/Cosmos3-Nano-Policy-LIBERO_10",
  "lerobot/dm05_libero",
  "lerobot/fastwam_libero_uncond_2cam224",
  "lerobot/g05_libero",
  "lerobot/lingbot_va_libero_long",
  "lerobot/MolmoAct2-LIBERO-LeRobot",
  "lerobot/pi0_libero_base",
  "lerobot/pi0_libero_finetuned_v044",
  "lerobot/pi05_libero_base",
  "lerobot/pi05_libero_finetuned_quantiles_v044",
  "lerobot/pi05_libero_finetuned_v044",
  "lerobot/pi05-libero",
  "lerobot/pi0fast-libero",
  "lerobot/pi0fast-libero-v044",
  "lerobot/smolvla_libero",
  "lerobot/smolvla_libero_plus",
  "lerobot/VLA-JEPA-LIBERO",
  "lerobot/xvla-libero",
];

const complete = run => ["ready", "failed", "interrupted"].includes(run.stage);
const title = run => titleCase(run.instruction || run.task.replace(/^[A-Z]+_SCENE\d+_/, "").replaceAll("_", " "));
const stages = {queued:"Queued", loading_runtime:"Starting the policy worker", loading_model:"Loading model weights",
  starting_simulator:"Starting MuJoCo", executing:"Executing in LIBERO", archiving:"Saving to Mosaico",
  preparing_replay:"Preparing 3D and cameras", failed:"Run failed", interrupted:"Run interrupted"};
const outcome = run => run.stage === "ready" ? (run.success ? "Goal reached" :
  (run.reason === "step_limit" ? "Step limit reached" : "Episode ended")) : stages[run.stage] || run.stage;
const seconds = (step, fps) => (step / fps).toFixed(2) + " s";
const mediaUrl = (view, name, topic) => "/api/" + view + "?" + new URLSearchParams(topic ? {name, topic} : {name});

export class PolicyDesk {
  constructor() {
    this.runs = new Map();
    this.generation = 0;
    this.mediaVersion = 0;
    this.frame = 0;
    this.videos = [];
    this.view = "scene";
    $("policySuite").onchange = () => this.fillTasks();
    $("policyTask").onchange = () => this.instruction();
    $("policyModel").onchange = () => { this.error(); this.updateModel(); };
    $("policyForm").onsubmit = event => { event.preventDefault(); this.start(); };
    $("policyPlay").onclick = () => this.playing ? this.pause() : this.play();
    $("policySeek").oninput = () => { this.pause(); this.seek(Number($("policySeek").value)); };
    for (const btn of $("policyViewTabs").querySelectorAll("button")) btn.onclick = () => this.setView(btn.dataset.view);
    document.addEventListener("visibilitychange", () => { if (document.hidden) this.pause(); });
  }

  async open() {
    const token = ++this.generation;
    this.active = true;
    // Hide stale controls from an earlier visit while their history is revalidated.
    $("policyWorkspace").inert = true;
    let data;
    try { data = await jsonRequest("/api/policy", null, "Reading policy runs…"); }
    finally { if (token === this.generation) $("policyWorkspace").inert = false; }
    if (token !== this.generation) return;
    this.data = data;
    this.runs = new Map(data.runs.map(r => [r.id, r]));
    const oldSuite = $("policySuite").value, oldTask = $("policyTask").value;
    $("policySuite").replaceChildren(...Object.keys(data.suites).map(s => new Option("LIBERO-" + suiteName(s), s)));
    if (data.suites[oldSuite]) $("policySuite").value = oldSuite;
    this.fillTasks(oldTask);
    const picker = $("policyModel"), previous = picker.value;
    const modelValues = new Map(liberoModelRepos.map(repo => [repo, repo]));
    for (const {repo, id} of data.models) modelValues.set(repo, id);
    const options = Array.from(modelValues, ([repo, value]) => new Option(repo.replace(/^lerobot\//, ""), value));
    options.sort((a, b) => a.label.localeCompare(b.label, "en"));
    picker.replaceChildren(...options);
    if (options.some(option => option.value === previous)) picker.value = previous;
    else if (data.models.length) picker.value = data.models[0].id;
    $("policyCollection").href = data.collection;
    $("status").textContent = "● Connected";
    const id = new URL(location.href).searchParams.get("run");
    const featured = data.runs.find(r => r.stage === "ready" && r.success) || data.runs.find(r => r.stage === "ready");
    const selected = id ? this.runs.get(id) : this.runs.get(this.selected) || featured || data.runs[0];
    this.renderHistory();
    if (selected) this.select(selected);
    else this.message(id ? "This run could not be found" : "Ready for a first run",
      "Choose a task and run the policy to record a new episode.");
    if (id && !selected) this.error("This run is no longer available in this studio.");
    this.schedule();
  }

  leave() {
    this.active = false;
    $("policyWorkspace").inert = false;
    this.generation++;
    clearTimeout(this.timer);
    this.unmount();
  }

  updateModel() {
    const option = $("policyModel").selectedOptions[0];
    if (!option) return;
    const runner = this.data.models.find(m => m.id === option.value);
    const repo = runner?.repo ?? option.value;
    const busy = [...this.runs.values()].some(r => !complete(r));
    $("policyModelHandle").textContent = option.label;
    $("policyFormTitle").textContent = runner ? "New run" : "Browse model";
    $("policyTaskFields").disabled = !runner;
    $("policyModelLink").href = "https://huggingface.co/" + repo;
    $("policyModelLink").textContent = runner ? "Model card ↗" : "View on Hugging Face ↗";
    $("runPolicy").hidden = !runner;
    $("runPolicy").disabled = !runner || this.starting || busy;
    if (runner) $("runPolicy").textContent = busy ? "Simulator in use" : "Run " + runner.label;
  }
  fillTasks(previous) {
    const tasks = this.data.suites[$("policySuite").value];
    $("policyTask").replaceChildren(...tasks.map(task => new Option(title({task}), task)));
    if (tasks.includes(previous)) $("policyTask").value = previous;
    this.instruction();
  }
  instruction() {
    // The native select menu can truncate a long instruction when closed.
    $("policyInstruction").textContent = $("policyTask").selectedOptions[0]?.textContent || "";
  }
  error(message = "") {
    $("policyFormError").hidden = !message;
    $("policyFormError").textContent = message;
  }
  async start() {
    if ($("runPolicy").disabled) return;
    this.error();
    this.starting = true;
    $("runPolicy").disabled = true;
    try {
      const run = await jsonRequest("/api/policy/run", {model:$("policyModel").value, suite:$("policySuite").value,
        task:$("policyTask").value, seed:$("policySeed").valueAsNumber}, "Starting a policy run…");
      this.runs.set(run.id, run);
      if (this.active) { this.select(run); this.schedule(); }
    } catch (e) { this.error(e.message); }
    finally { this.starting = false; this.renderHistory(); }
  }
  renderHistory() {
    const list = [...this.runs.values()].sort((a,b) => b.created.localeCompare(a.created));
    $("policyCount").textContent = list.length;
    this.updateModel();
    $("policyHistory").replaceChildren(...list.map(run => {
      const row = button("", () => {
        this.select(this.runs.get(run.id));
        if (matchMedia("(max-width:650px)").matches) $("policyResult").scrollIntoView({block:"start"});
      }, "policy-history-row");
      row.setAttribute("aria-pressed", String(run.id === this.selected));
      row.append(element("span", "policy-history-title", title(run)), element("small", "",
        [suiteName(run.suite), "Seed " + run.seed, outcome(run)].join(" · ")));
      return row;
    }));
    if (!list.length) $("policyHistory").append(element("p", "policy-history-empty", "Completed runs will appear here."));
  }
  select(run) {
    this.error();
    this.selected = run.id;
    const url = new URL(location.href);
    url.searchParams.set("run", run.id);
    history.replaceState(null, "", url);
    this.renderHistory();
    this.renderRun(run);
  }
  schedule() {
    clearTimeout(this.timer);
    if (!this.active) return;
    const live = [...this.runs.values()].find(r => !complete(r));
    if (!live) return;
    const token = this.generation;
    this.timer = setTimeout(async () => {
      try {
        const response = await fetch("/api/policy/run?" + new URLSearchParams({id:live.id}));
        if (!response.ok) throw Error("Waiting for the studio to reconnect.");
        const run = await response.json();
        if (!this.active || token !== this.generation) return;
        const changedStage = live.stage !== run.stage || live.success !== run.success;
        this.runs.set(run.id, run);
        if (this.selected === run.id && (changedStage || live.steps !== run.steps || live.error !== run.error))
          this.renderRun(run);
        if (changedStage) this.renderHistory();
      } catch (e) { if (this.active && token === this.generation) this.error(e.message); }
      finally { if (this.active && token === this.generation) this.schedule(); }
    }, 2200);
  }
  renderRun(run) {
    if (this.mediaRun && this.mediaRun !== run.id) this.unmount();
    const pill = element("span", "policy-outcome", outcome(run));
    pill.dataset.outcome = run.stage === "ready" && run.success ? "success" : run.stage;
    $("policyRunMeta").replaceChildren(suiteTag(run.suite), pill);
    $("policyRunTitle").textContent = title(run);
    $("policyRunSubtitle").textContent = [run.model.repo, "Seed " + run.seed,
      run.steps ? run.steps + " actions" : "", run.device ? run.device.toUpperCase() : ""].filter(Boolean).join(" · ");
    const facts = [["Checkpoint", run.model.repo + " @ " + run.model.revision.slice(0, 10)],
      ["Starting layout", run.initial_state_index == null ? null : "#" + run.initial_state_index],
      ["Policy predictions", run.predictions], ["Control rate", run.fps + " Hz"],
      ["Action horizon", run.model.action_steps && run.model.action_steps + " actions per prediction"],
      ["Denoising steps per prediction", run.model.denoising_steps], ["Execution time", run.inference_seconds == null ? null : run.inference_seconds + " s"],
      ["Mosaico sequence", run.sequence]];
    $("policyFacts").replaceChildren(...facts.filter(([,v]) => v != null).flatMap(([k,v]) => [element("dt", "", k), element("dd", "", String(v))]));
    $("policyDetails").hidden = false;
    if (run.stage === "ready") {
      if (this.mediaRun !== run.id) this.mount(run);
      return;
    }
    $("policyTransport").hidden = $("policyViewTabs").hidden = true;
    $("policyOrbitHint").hidden = true;
    let help = run.error || "The worker runs in the background. You can keep using the studio.";
    if (run.stage === "executing") help = run.steps + " of up to " + run.max_steps + " actions applied";
    this.message(outcome(run), help, run);
  }
  message(heading, text, run) {
    const nodes = [element("h3", "", heading), element("p", "", text)];
    if (run && !complete(run)) {
      const meter = element("progress");
      meter.setAttribute("aria-label", "Simulation actions applied");
      if (run.stage === "executing") { meter.max = run.max_steps; meter.value = run.steps; }
      nodes.push(meter);
    }
    if (run?.preview_step && !complete(run)) {
      const image = element("img", "policy-snapshot");
      image.alt = "Latest scene and wrist cameras from the running simulation";
      image.src = "/api/policy/frame?" + new URLSearchParams({id:run.id, step:run.preview_step});
      nodes.push(image, element("small", "", "Scene camera  /  Wrist camera"));
    }
    if (run?.can_retry_replay) {
      nodes.push(button("Retry saving replay", async () => {
        try {
          const result = await jsonRequest("/api/policy/retry", {id:run.id}, "Reopening the saved trajectory…");
          this.runs.set(result.id, result);
          if (this.active) { this.select(result); this.schedule(); }
        } catch (e) { this.error(e.message); }
      }, "accent"));
    }
    $("policyProgress").hidden = false;
    $("policyProgress").replaceChildren(...nodes);
  }
  async mount(run) {
    this.unmount();
    const version = this.mediaVersion;
    this.mediaRun = run.id;
    this.run = run;
    this.view = "scene";
    $("policyViewTabs").hidden = $("policyTransport").hidden = false;
    $("policySeek").max = run.steps - 1;
    $("policyEnd").textContent = seconds(run.steps - 1, run.fps);
    const labels = {first_close:"First close command", first_reopen:"First reopen command", goal:"Goal reached"};
    const events = Object.entries(run.moments || {}).filter(([key]) => labels[key]);
    $("policyMoments").replaceChildren(element("span", "", "Jump to"), ...events.map(([key, frame]) =>
      button(labels[key] + " · " + seconds(frame, run.fps), () => { this.pause(); this.seek(frame); }, "text-button")));
    $("policyMoments").hidden = !events.length;
    $("policySeek").disabled = true;
    this.seek(0);
    this.setView("scene");
    try {
      await loading("Opening policy replay…", async () => {
        await import("/assets/model-viewer.min.js");
        if (version !== this.mediaVersion) return;
        const model = recordedScene(run.base_height ?? .912, title(run) + " executed by " + run.model.label);
        model.setAttribute("camera-target", replayCameraTarget((run.base_height ?? .912) + .09));
        model.setAttribute("camera-orbit", "56deg 53deg 3.15m");
        this.modelNode = model;
        await new Promise((resolve, reject) => {
          this.cancelLoad = resolve;
          model.addEventListener("load", resolve, {once:true});
          model.addEventListener("error", () => reject(Error("3D could not open. Both recorded cameras are available.")), {once:true});
          model.src = mediaUrl("scene", run.sequence);
          $("policyScene").replaceChildren(model);
        });
        if (version !== this.mediaVersion) return;
        this.cancelLoad = null;
        this.mounted = run.id;
        model.pause();
        this.seek(this.frame);
      });
    } catch (e) { if (version === this.mediaVersion) this.sceneError = e.message; }
    if (version === this.mediaVersion) this.controls();
  }
  unmount() {
    this.pause();
    this.mediaVersion++;
    this.cancelLoad?.();
    this.cancelLoad = null;
    this.mounted = this.mediaRun = this.modelNode = this.run = this.sceneError = null;
    setLoading("policy-cameras", null);
    this.videos.forEach(v => { v.removeAttribute("src"); v.load(); });
    this.videos = [];
    $("policyScene").replaceChildren(); $("policyCameras").replaceChildren();
    $("policyMoments").hidden = $("policyOrbitHint").hidden = true;
    $("policyTransport").hidden = $("policyViewTabs").hidden = true;
  }
  setView(view) {
    this.pause();
    this.view = view;
    $("policyScene").hidden = view !== "scene";
    $("policyCameras").hidden = view !== "cameras";
    for (const b of $("policyViewTabs").querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.view === view));
    if (view === "cameras" && !this.videos.length && this.run) {
      for (const [key, label] of [["agentview_rgb", "Scene camera"], ["eye_in_hand_rgb", "Wrist camera"]]) {
        const figure = element("figure"), video = element("video");
        this.videos.push(video);
        video.muted = true; video.playsInline = true; video.preload = "auto";
        video.addEventListener("loadeddata", () => { if (this.run) video.currentTime = this.frame / this.run.fps; this.controls(); });
        for (const event of ["canplay", "seeked"]) video.addEventListener(event, () => this.controls());
        video.addEventListener("error", () => this.controls());
        video.src = mediaUrl("video", this.run.sequence, "/observation/images/" + key);
        figure.append(video, element("figcaption", "", label));
        $("policyCameras").append(figure);
      }
    }
    this.seek(this.frame);
    this.controls();
  }
  controls() {
    if (!this.run) return;
    const scene = this.view === "scene";
    const error = scene ? this.sceneError : this.videos.some(v => v.error) && "A camera preview could not be opened.";
    const ready = scene ? !!this.mounted : this.videos.length === 2 && this.videos.every(v => v.readyState >= 2);
    $("policyOrbitHint").hidden = !scene || !ready;
    setLoading("policy-cameras", !scene && !ready && !error ? "Opening both policy cameras…" : null);
    $("policyPlay").disabled = $("policySeek").disabled = !ready;
    $("policyProgress").hidden = ready;
    if (!ready) this.message(error ? "Media unavailable" : "Opening " + (scene ? "3D replay" : "both cameras"), error || "");
  }
  seek(step, advancing = false) {
    if (!this.run) return;
    this.frame = Math.min(this.run.steps - 1, Math.max(0, step));
    const t = this.frame / this.run.fps;
    if (this.mounted && this.view === "scene") this.modelNode.currentTime = Math.fround(t);
    if (!advancing && this.view === "cameras")
      for (const v of this.videos) if (v.readyState >= 1 && Math.abs(v.currentTime - t) > .0001) v.currentTime = t;
    $("policySeek").value = this.frame;
    $("policyTime").textContent = seconds(this.frame, this.run.fps);
  }
  play() {
    if (!this.run || $("policyPlay").disabled) return;
    if (this.frame >= this.run.steps - 1) this.seek(0);
    this.playing = true;
    $("policyPlay").textContent = "Pause"; $("policyPlay").setAttribute("aria-label", "Pause policy replay");
    if (this.view === "cameras") for (const v of this.videos) v.play().catch(() => this.pause());
    const start = performance.now(), first = this.frame;
    const tick = now => {
      if (!this.playing) return;
      const frame = this.view === "cameras" ? Math.round(this.videos[0].currentTime * this.run.fps)
        : first + Math.floor((now - start) * this.run.fps / 1000);
      if (frame !== this.frame) this.seek(frame, true);
      if (this.frame >= this.run.steps - 1) this.pause();
      else this.raf = requestAnimationFrame(tick);
    };
    this.raf = requestAnimationFrame(tick);
  }
  pause() {
    this.playing = false;
    cancelAnimationFrame(this.raf);
    this.videos.forEach(v => v.pause());
    $("policyPlay").textContent = "Play"; $("policyPlay").setAttribute("aria-label", "Play policy replay");
  }
}
