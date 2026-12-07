const $ = id => document.getElementById(id);
const seconds = stamp => Number(BigInt(stamp)) / 1e9;
const interval = w => `${seconds(w.start_ns).toFixed(2)}–${seconds(w.end_ns).toFixed(2)} s`;
const plural = (n, one, many = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const suiteName = id => ({libero_10:"Long", libero_goal:"Goal", libero_object:"Object", libero_spatial:"Spatial"})[id] || id;
const suiteOrder = ["libero_spatial", "libero_object", "libero_goal", "libero_10"];
const titleCase = title => title ? title[0].toUpperCase() + title.slice(1) : "";
const momentKey = w => JSON.stringify([w.name, w.start_ns, w.end_ns, [...(w.topics || [])].sort()]);
const opLabels = {eq:"=", neq:"≠", lt:"<", leq:"≤", gt:">", geq:"≥"};
const prettyTopic = name => name.replace(/^\/semantic\/v1\//, "").replace(/^\/observation\/images\//, "").replaceAll("_", " ");
const cameraLabel = name => name.endsWith("agentview_rgb") ? "Scene camera" : "Wrist camera";

function conditionText(c, fields) {
  const f = fields.find(f => f.id === c.field);
  const unit = c.aggregate === "count" ? "" : c.aggregate === "rate" ? "Hz" :
    ["m", "rad", "mm/s", "m/s"].includes(f?.units) ? f.units : "";
  const name = f?.label || c.field;
  return `${c.aggregate ? `${c.aggregate}(${name})` : name} ${opLabels[c.op] || "="} ${c.value}${unit ? " " + unit : ""}`;
}

function conditionSummary(c, fields) {
  if (!c.aggregate && c.op === "eq" && c.value === true) {
    if (c.field === "lift") return "Object rises 2 cm from a local low";
    if (c.field === "lower") return "Object drops 2 cm from a local high";
    if (c.field === "opening") return "Gripper switches to an open command";
    if (c.field === "quiet") return "End-effector speed ≤ 20 mm/s";
    if (c.field === "moving") return "Arm command magnitude ≥ 0.1";
  }
  if (!c.aggregate && c.field === "object_rise" && c.op === "gt")
    return `Object raised over ${Number((c.value * 100).toFixed(3))} cm`;
  if (!c.aggregate && c.field === "gripper" && c.value === 0) {
    if (c.op === "lt") return "Gripper commanded open";
    if (c.op === "gt") return "Gripper commanded closed";
  }
  if (!c.aggregate && c.op === "eq" && c.value === true) return fields.find(f=>f.id===c.field)?.label || c.field;
  return conditionText(c,fields);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function button(label, action, className = "") {
  const node = element("button", className, label);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}
function suiteTag(id) {
  const tag = element("span", "suite-tag", suiteName(id));
  tag.dataset.suite = id;
  return tag;
}
function emptyPanel(title, message, action) {
  const panel = element("div", "empty-panel");
  panel.append(element("h3", "", title), element("p", "", message));
  if (action) panel.append(action);
  return panel;
}

let requestId = 0;
async function loading(message, operation) {
  const key = `workbench-${++requestId}`;
  setLoading(key, message);
  try { return await operation(); }
  finally { setLoading(key, null); }
}
async function jsonRequest(path, payload, message) {
  return loading(message, async () => {
    const options = payload === null ? {} : {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)
    };
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) throw Error(data.error || response.statusText);
    return data;
  });
}
const messages = {catalog:"Reading the LIBERO archive…", search:"Finding matching intervals…", explain:"Reading signals and camera frames…", schema:"Reading the recording’s streams…", slice:"Reading the selected stream data…"};
function workbench(action, params = {}) {
  return jsonRequest("/api/workbench", {action, ...params}, messages[action]);
}
function download(name, value, type = "application/json") {
  const blob = value instanceof Blob ? value : new Blob([typeof value === "string" ? value : JSON.stringify(value, null, 2)], {type});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function showError(message = "") {
  $("workError").textContent = message;
  $("workError").hidden = !message;
}
function openDialog(id) {
  const dialog = $(id);
  if (!dialog.open) dialog.showModal();
}
document.querySelectorAll("[data-dismiss]").forEach(b => b.addEventListener("click", () => b.closest("dialog").close()));
export { $, seconds, interval, plural, suiteName, suiteOrder, titleCase, momentKey, prettyTopic, cameraLabel, conditionText, conditionSummary, element, button, suiteTag, emptyPanel, loading, jsonRequest, workbench, download, showError, openDialog };
