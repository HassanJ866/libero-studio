import { $, seconds, interval, plural, titleCase, momentKey, prettyTopic, cameraLabel, conditionText, element, button, suiteTag, emptyPanel, workbench, openDialog } from "./studio-ui.js";
import { addMomentPlayer, stopMomentPlayer } from "./studio-player.js";

const evidenceCache = new Map();

function evidenceKey(record, win, query) {
  const topics = win.match_topics || win.topics || [];
  return JSON.stringify([record.name, record.revision || record.source_sha256, win.start_ns, win.end_ns, topics, query?.conditions]);
}
function storeEvidence(key, value) {
  if (!evidenceCache.has(key) && evidenceCache.size >= 32) evidenceCache.delete(evidenceCache.keys().next().value);
  evidenceCache.set(key, value);
}
function rememberEvidence(record, win, query, preview) {
  if (preview.name === record.name && preview.start_ns === win.start_ns && preview.end_ns === win.end_ns &&
      preview.source_sha256 === record.source_sha256) storeEvidence(evidenceKey(record, win, query), preview);
}
function readEvidence(record, win, query) {
  const key = evidenceKey(record, win, query);
  if (!evidenceCache.has(key)) {
    const topics = win.match_topics || win.topics || [];
    const pending = workbench("explain", {name:record.name, start_ns:win.start_ns, end_ns:win.end_ns, topics, query})
      .catch(e => { if(evidenceCache.get(key) === pending)evidenceCache.delete(key); throw e; });
    storeEvidence(key, pending);
  }
  return evidenceCache.get(key);
}

function signalPlot(signal, evidence, win, seek, cursors) {
  const svg = svgNode("svg", {viewBox:"0 0 490 102", role:"img", "aria-label":`${signal.field.label} before, during and after the interval`});
  const points = signal.points;
  if (!points.length) return svg;
  const from = seconds(evidence.context_start_ns), to = seconds(evidence.context_end_ns);
  const measured = points.map(p => Number(p[1]));
  const c = signal.condition;
  const hasThreshold = c.value !== undefined && !c.aggregate;
  if (hasThreshold) measured.push(Number(c.value));
  let lo = Math.min(...measured), hi = Math.max(...measured);
  if (lo === hi) { lo -= 0.5; hi += 0.5; }
  const x = t => 48 + 428 * (t - from) / (to - from || 1);
  const y = value => 75 - 58 * (Number(value) - lo) / (hi - lo);
  const label = (px, py, value, anchor) => {
    const t = svgNode("text", {x:px, y:py, "text-anchor":anchor});
    t.textContent = value;
    svg.append(t);
  };
  svg.append(svgNode("rect", {x:x(seconds(win.start_ns)), y:7, width:Math.max(1,x(seconds(win.end_ns))-x(seconds(win.start_ns))), height:75, class:"match-band"}));
  for (const v of [lo, hi]) {
    svg.append(svgNode("line", {x1:48, x2:476, y1:y(v), y2:y(v), class:"plot-grid"}));
    label(41, y(v)+3, Number(v.toPrecision(3)), "end");
  }
  if (hasThreshold) svg.append(svgNode("line", {x1:48, x2:476, y1:y(c.value), y2:y(c.value), class:"plot-threshold"}));
  const path = points.map(([ts,v], i) => !i ? `M ${x(seconds(ts))} ${y(v)}` :
    signal.field.kind === "boolean" ? `H ${x(seconds(ts))} V ${y(v)}` : `L ${x(seconds(ts))} ${y(v)}`).join(" ");
  svg.append(svgNode("path", {d:path, class:"plot-trace"}));
  for (const [ts,v,pass] of points) {
    if (pass || points.length === 1) svg.append(svgNode("circle", {cx:x(seconds(ts)), cy:y(v), r:2.1, class:"plot-point"}));
  }
  label(48, 97, `${from.toFixed(2)} s`, "start");
  label(476, 97, `${to.toFixed(2)} s`, "end");
  const cursor=svgNode("line",{y1:6,y2:82,class:"moment-cursor",visibility:"hidden"});
  svg.append(cursor);
  cursors.push(stamp=>{
    cursor.setAttribute("visibility",stamp===null?"hidden":"visible");
    if(stamp!==null){cursor.setAttribute("x1",x(stamp));cursor.setAttribute("x2",x(stamp));}
  });
  svg.addEventListener("click", e => {
    const local = new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
    const stamp = from + (local.x-48)/428*(to-from);
    const [nearest] = points.reduce((a,b) => Math.abs(seconds(a[0])-stamp) <= Math.abs(seconds(b[0])-stamp) ? a : b);
    seek(nearest);
  });
  return svg;
}

function cameraFrame(frame) {
  const figure = element("figure", "camera-frame");
  const img = element("img");
  img.src = frame.image;
  img.alt = `${cameraLabel(frame.topic)} at ${seconds(frame.timestamp_ns).toFixed(2)} seconds`;
  const caption = element("figcaption");
  figure.dataset.topic=frame.topic;figure.dataset.stamp=`${seconds(frame.timestamp_ns).toFixed(2)} s`;
  caption.append(element("span", "", cameraLabel(frame.topic)), element("time", "", figure.dataset.stamp));
  figure.append(img, caption);
  return figure;
}

async function renderEvidence(host, options) {
  stopMomentPlayer();
  const {record, win, query, label, onReplay, onStreams, onBack, onSelect, previous, next} = options;
  const article = element("article", "evidence");
  const toolbar = element("div", "evidence-toolbar");
  if (onBack) toolbar.append(button("‹ Results", onBack, "mobile-back text-button"));
  toolbar.append(suiteTag(record.suite), element("span", "counter-label", label));
  if (previous || next) {
    const nav = element("div", "step-buttons");
    for (const [symbol, name, action] of [["‹","Previous",previous],["›","Next",next]]) {
      const btn = button(symbol, action || (()=>{}));
      btn.setAttribute("aria-label", `${name} result`);
      btn.disabled = !action;
      nav.append(btn);
    }
    toolbar.append(nav);
  }
  const intro = element("div", "evidence-intro");
  intro.append(toolbar, element("h2", "", titleCase(record.title)));
  const context = element("p", "clip-identity");
  context.append(element("strong","",interval(win)), element("span","", `${(seconds(win.end_ns)-seconds(win.start_ns)).toFixed(2)} s duration`));
  if (options.note) context.append(element("span","",options.note));
  intro.append(context);
  const actions = element("div","action-row");
  actions.append(button("Open 3D replay ↗", () => onReplay()));
  if (onSelect) {
    const select = button(options.selected ? "Selected ✓" : "+ Select moment", onSelect, "choose-moment");
    select.dataset.selectKey = momentKey(win);
    select.setAttribute("aria-pressed", String(Boolean(options.selected)));
    actions.append(select);
  }
  intro.append(actions);
  const body = element("div", "evidence-body");
  article.append(intro, body);
  host.replaceChildren(article);
  try {
    const data = await readEvidence(record, win, query);
    if (!host.contains(article)) return;
    const frames = element("div", "camera-pair");
    for (const frame of [...(data.frames || [])].sort((a,b)=>a.topic.localeCompare(b.topic))) frames.append(cameraFrame(frame));
    if (frames.childElementCount) body.append(frames);
    else body.append(element("p","field-help","No camera sample falls inside this interval."));
    const head = element("div","evidence-section-head");
    head.append(element("h3","",query?.conditions?.length ? "Why this matched" : "Recorded signals"), element("span","plot-legend","Match interval"));
    const signals = element("div","signal-stack"), cursors=[];
    signals.append(head);
    for (const signal of data.signals) {
      const s = element("section","signal-block"), h = element("div","signal-head");
      const hasPredicate = signal.condition.value !== undefined;
      const title = hasPredicate ? conditionText(signal.condition, [signal.field]) : signal.field.label;
      h.append(element("h4","",title), element("span","sample-count", signal.condition.aggregate ? "Recording statistic" :
        hasPredicate ? `${signal.matching_samples}/${signal.window_samples} samples matched` : plural(signal.window_samples,"sample")));
      s.append(h, element("div","signal-meta",`${prettyTopic(signal.topic)} · ${signal.field.units}`),
        signalPlot(signal, data, win, ts => onReplay(ts), cursors));
      if (signal.condition.aggregate) s.append(element("p","field-help","Mosaico applies this statistic to the whole recording. The plot shows the values around this clip."));
      signals.append(s);
    }
    body.append(signals);
    addMomentPlayer(actions,frames,cursors,record,win,data);
    const source = element("details","fold provenance");
    source.append(element("summary","","Source data"), button("Inspect streams", onStreams), element("p","field-help", data.alignment));
    source.append(element("pre","",`Source SHA-256\n${data.source_sha256}`));
    for (const signal of data.signals) source.append(element("pre","",`${signal.topic}\n${signal.schema}\n${JSON.stringify(signal.metadata,null,2)}`));
    body.append(source);
  } catch (e) {
    if (host.contains(article)) body.replaceChildren(emptyPanel("Evidence unavailable", e.message, button("Retry", () => renderEvidence(host, options))));
  }
}

let clip, clipVersion = 0;
async function openStreams(record, win, query, select) {
  const version = ++clipVersion;
  clip = {record, query, select, matchStart:win.match_start_ns || win.start_ns, matchEnd:win.match_end_ns || win.end_ns};
  $("clipRecording").textContent = titleCase(record.title);
  $("clipFrom").value = seconds(win.start_ns).toFixed(3);
  $("clipTo").value = seconds(win.end_ns).toFixed(3);
  $("clipTopics").replaceChildren();
  $("clipEvidence").replaceChildren();
  $("clipStatus").textContent = "";
  $("retrieveClip").disabled = $("saveClip").disabled = true;
  openDialog("clipDialog");
  try {
    const schema = await workbench("schema", {name:record.name});
    if (version !== clipVersion) return;
    const preferred = new Set([...(win.topics || []), "/semantic/v1/robot/ee_pose", "/semantic/v1/command"]);
    for (const t of schema.topics) {
      const choice = element("label","checkbox-label");
      const box = element("input"); box.type = "checkbox"; box.value = t.name; box.checked = preferred.has(t.name);
      choice.append(box, document.createTextNode(prettyTopic(t.name)));
      $("clipTopics").append(choice);
    }
    $("retrieveClip").disabled = $("saveClip").disabled = false;
  } catch (e) { if (version === clipVersion) $("clipStatus").textContent = e.message; }
}
function clipParameters() {
  const a = $("clipFrom").valueAsNumber, b = $("clipTo").valueAsNumber;
  if (!Number.isFinite(a) || !Number.isFinite(b) || a < 0 || b <= a || b-a > 30 || b > clip.record.samples / clip.record.fps + 1e-8)
    throw Error("Choose an interval inside the recording, up to 30 seconds long.");
  const topics = [...$("clipTopics").querySelectorAll(":checked")].map(i=>i.value);
  if (!topics.length || topics.length > 20) throw Error("Choose between 1 and 20 streams.");
  const start_ns=String(Math.round(a*1e9)), end_ns=String(Math.round(b*1e9));
  const original=start_ns===clip.matchStart && end_ns===clip.matchEnd;
  return {name:clip.record.name, start_ns, end_ns, topics, query:original?clip.query:null, source_query:clip.query};
}
$("clipContext").onclick = () => {
  $("clipFrom").value = Math.max(0, $("clipFrom").valueAsNumber-0.5).toFixed(3);
  $("clipTo").value = Math.min(clip.record.samples/clip.record.fps, $("clipTo").valueAsNumber+0.5).toFixed(3);
  $("clipEvidence").replaceChildren(); $("clipStatus").textContent = "";
};
$("clipDialog").addEventListener("close", () => { clipVersion++; });
$("clipDialog").addEventListener("input", () => { $("clipEvidence").replaceChildren(); $("clipStatus").textContent = ""; });
$("saveClip").onclick = () => {
  try { clip.select(clipParameters()); $("clipDialog").close(); }
  catch (e) { $("clipStatus").textContent = e.message; }
};
$("retrieveClip").onclick = async () => {
  const version = clipVersion;
  try {
    const result = await workbench("slice", clipParameters());
    if (version !== clipVersion) return;
    const m = result.metrics;
    $("clipStatus").textContent = `${plural(m.messages,"message")} · ${(m.numeric_jsonl_bytes/1024).toFixed(1)} KiB telemetry · ${(m.compressed_camera_bytes/1024).toFixed(1)} KiB camera data`;
    const counts = element("dl","stream-counts");
    for (const [topic,count] of Object.entries(result.manifest.counts)) counts.append(element("dt","",prettyTopic(topic)), element("dd","",plural(count,"sample")));
    const thumbs = element("div","slice-frames");
    result.thumbnails.forEach(t=>thumbs.append(cameraFrame(t)));
    $("clipEvidence").replaceChildren(counts, thumbs);
  } catch (e) { if (version === clipVersion) $("clipStatus").textContent = e.message; }
};
export { renderEvidence, openStreams, rememberEvidence };
