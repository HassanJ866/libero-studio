import { comparison, findWindows, matchesTopic } from "./query.mjs";

const cameraPrefix = "/observation/images/";
const encoder = new TextEncoder();
const known = (obj, key) => Object.hasOwn(obj, key) ? obj[key] : undefined;
const secondsPerSample = source => Math.round(1e9 / source.fps);
const inRange = (stamp, start, end) => Number(stamp) >= start && Number(stamp) < end;
const decoded = rows => rows.map(([stamp, source]) => [stamp, JSON.parse(source)]);
const digest = async data => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)),
  byte => byte.toString(16).padStart(2, "0")).join("");

function flatten(value, prefix = "", result = {}) {
  if (value !== null && typeof value === "object") {
    for (const [key, nested] of Object.entries(value)) flatten(nested, prefix ? prefix + "." + key : key, result);
  } else if (typeof value === "number" || typeof value === "boolean") {
    result[prefix] = value;
  }
  return result;
}

function requestBounds(request, episode, maxDuration) {
  const start = Number(request.start_ns), end = Number(request.end_ns);
  const rows = episode.streams["/timeseries"];
  const first = Number(rows[0][0]);
  const last = Number(rows.at(-1)[0]) + secondsPerSample(episode.source);
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < first || end > last
      || start >= end || end - start > maxDuration) {
    throw Error("Clip must be within the recording, nonempty and at most 30 seconds");
  }
  return [start, end];
}

function pythonIdentity(identity) {
  const quote = value => JSON.stringify(value);
  return "{" + Object.keys(identity).sort().map(key => {
    const value = identity[key];
    return quote(key) + ": " + (Array.isArray(value) ? "[" + value.map(quote).join(", ") + "]" : quote(value));
  }).join(", ") + "}";
}

export class Archive {
  constructor(base, fetch = globalThis.fetch.bind(globalThis)) {
    this.base = base;
    this.fetch = fetch;
    this.assets = new Map();
    this.episodes = new Map();
    this.packs = new Map();
  }

  async load(path) {
    const response = await this.fetch(new URL(path, this.base));
    if (!response.ok) throw Error("Archive asset unavailable: " + path);
    return response;
  }

  cached(cache, key, read, limit) {
    const existing = cache.get(key);
    if (existing) {
      cache.delete(key);
      cache.set(key, existing);
      return existing;
    }
    const pending = read().catch(error => {
      if (cache.get(key) === pending) cache.delete(key);
      throw error;
    });
    cache.set(key, pending);
    if (cache.size > limit) cache.delete(cache.keys().next().value);
    return pending;
  }

  async catalog() {
    return this.cached(this.assets, "catalog", async () => {
      const catalog = await (await this.load("data/catalog.json")).json();
      if (catalog.format_version !== 1) throw Error("Unsupported archive version");
      return catalog;
    }, Infinity);
  }

  async index() {
    return this.cached(this.assets, "search", async () => (await this.load("data/search.json")).json(), Infinity);
  }

  async episode(name) {
    const catalog = await this.catalog();
    const id = known(catalog.media, name);
    if (id === undefined || !catalog.recordings.some(row => row.name === name)) {
      throw Error("Recording is outside the four-suite archive");
    }
    return this.cached(this.episodes, name, async () => (await this.load("data/episodes/" + id + ".json")).json(), 6);
  }

  async mediaPath(name, topic) {
    const catalog = await this.catalog();
    const id = known(catalog.media, name);
    if (id === undefined) throw Error("Recording is outside the archive");
    if (topic === undefined) return id;
    if (!["agentview_rgb", "eye_in_hand_rgb"].some(camera => topic === cameraPrefix + camera)) {
      throw Error("Camera is unavailable");
    }
    return new URL("data/episodes/" + id + "-" + topic.slice(cameraPrefix.length) + ".mp4", this.base);
  }

  async scene(name) {
    const id = await this.mediaPath(name);
    const model = await (await this.load("data/scenes/" + id + ".json")).json();
    const pieces = new Uint8Array(model.size);
    pieces.set(Uint8Array.from(atob(model.head), value => value.charCodeAt(0)));
    const groups = new Map();
    for (const part of model.parts) {
      if (!groups.has(part[0])) groups.set(part[0], []);
      groups.get(part[0]).push(part);
    }
    await Promise.all([...groups].map(async ([pack, parts]) => {
      const source = await this.cached(this.packs, pack, async () =>
        new Uint8Array(await (await this.load("data/scenes/" + pack + ".bin")).arrayBuffer()), 20);
      for (const [, start, length, destination] of parts) {
        pieces.set(source.subarray(start, start + length), destination);
      }
    }));
    if (await digest(pieces) !== model.sha256) throw Error("The recorded scene checksum differs");
    return pieces;
  }

  async frames(camera, selected) {
    if (!selected.length) return [];
    const start = selected[0][1], end = selected.at(-1)[1] + selected.at(-1)[2];
    const response = await this.fetch(new URL("data/" + camera.file, this.base),
      {headers: {Range: "bytes=" + start + "-" + (end - 1)}});
    if (response.status !== 206 && !response.ok) throw Error("Original camera frames are unavailable");
    const buffer = new Uint8Array(await response.arrayBuffer());
    const base = response.status === 206 ? start : 0;
    return selected.map(([stamp, offset, length, format]) => {
      const data = buffer.subarray(offset - base, offset - base + length);
      if (data.length !== length) throw Error("Camera stream was incomplete");
      return {stamp, format, data};
    });
  }

  async search(request) {
    const [catalog, index] = await Promise.all([this.catalog(), this.index()]);
    const result = findWindows(catalog, index, request);
    if (request.include_preview && result.windows.length) {
      try {
        result.preview = await this.explain({...result.windows[0], query: result.query});
      } catch (error) {
        result.preview_error = error.message;
      }
    }
    return result;
  }

  async explain(request) {
    const [episode, catalog] = await Promise.all([this.episode(request.name), this.catalog()]);
    const [start, end] = requestBounds(request, episode, Infinity);
    const period = secondsPerSample(episode.source);
    const a = Math.max(0, start - 750_000_000);
    const last = Number(episode.streams["/timeseries"].at(-1)[0]) + period;
    const b = Math.min(last, end + 750_000_000);
    const conditions = request.query?.conditions || [{field: "ee_z"}, {field: "gripper"}];
    if (conditions.length > 6) throw Error("Too many explanation conditions");
    const signals = [];
    for (const condition of conditions) {
      const field = catalog.fields.find(item => item.id === condition.field);
      if (!field) throw Error("Unknown explanation field");
      let topics = episode.topics.filter(topic => matchesTopic(field.topic, topic.name));
      const selected = topics.filter(topic => request.topics?.includes(topic.name));
      if (selected.length) topics = selected;
      for (const topic of topics.slice(0, 8)) {
        const points = decoded(episode.streams[topic.name].filter(([stamp]) => inRange(stamp, a, b))).flatMap(([stamp, row]) => {
          const value = flatten(row)[field.path];
          return value === undefined ? [] : [[stamp, value, condition.value == null || condition.aggregate
            ? null : comparison(condition, value)]];
        });
        const inside = points.filter(([stamp]) => inRange(stamp, start, end));
        signals.push({field, condition, topic: topic.name, points, matching_samples: inside.filter(point => point[2] === true).length,
          window_samples: inside.length, schema: topic.schema, metadata: topic.metadata});
      }
    }
    const frames = (await Promise.all(Object.entries(episode.cameras).map(async ([topic, camera]) => {
      const [image] = await this.frames(camera, camera.frames.filter(([stamp]) => inRange(stamp, start, Math.min(end, start + period))));
      return image ? {topic, timestamp_ns: image.stamp, image: await preview(image, episode.source.image_convention)} : null;
    }))).filter(Boolean);
    return {name: request.name, start_ns: String(start), end_ns: String(end), context_start_ns: String(a), context_end_ns: String(b),
      signals, frames, query: request.query, source_sha256: episode.source.source_sha256,
      alignment: "Original source index: observations post-action; object motion from recorded simulator states."};
  }

  async schema(name) {
    const episode = await this.episode(name);
    const {model_xml, ...source} = episode.source;
    return {name, topics: episode.topics, source};
  }

  async series(name, topic) {
    const episode = await this.episode(name);
    const stream = known(episode.streams, topic);
    if (!stream) throw Error("Choose an available numeric topic");
    const rows = decoded(stream).map(([stamp, row]) => [stamp, flatten(row)]);
    const fields = [...new Set(rows.flatMap(([, value]) => Object.keys(value)))].sort();
    return {topic, rows, fields, metadata: episode.topics.find(entry => entry.name === topic).metadata};
  }

  async slice(request, mode = "preview") {
    const episode = await this.episode(request.name);
    const [start, end] = requestBounds(request, episode, 30e9);
    const topics = request.topics;
    if (!Array.isArray(topics) || !topics.length || topics.length > 20 || new Set(topics).size !== topics.length) {
      throw Error("Choose one to twenty distinct streams");
    }
    const source = episode.source;
    if (request.source_sha256 && request.source_sha256 !== source.source_sha256) {
      throw Error("Pinned source hash differs from the current recording");
    }
    const selected = new Map();
    const topicLineage = {};
    for (const topic of topics) {
      const stream = known(episode.streams, topic) || known(episode.cameras, topic)?.frames;
      if (!stream) throw Error("Selected stream is not available");
      const rows = stream.filter(([stamp]) => inRange(stamp, start, end));
      if (!rows.length) throw Error("Every selected stream must have samples inside the clip");
      selected.set(topic, rows);
      topicLineage[topic] = episode.topics.find(entry => entry.name === topic).metadata;
    }
    const counts = Object.fromEntries([...selected].map(([topic, rows]) => [topic, rows.length]));
    const messages = Object.values(counts).reduce((a, b) => a + b, 0);
    if (messages > 20000) throw Error("Clip contains too many messages; narrow the selection");
    const identity = {name: episode.name, start_ns: String(start), end_ns: String(end),
      topics: [...topics].sort(), source_sha256: source.source_sha256};
    const manifest = {version: 1, id: (await digest(encoder.encode(pythonIdentity(identity)))).slice(0, 24), ...identity,
      counts, duration_s: (end - start) / 1e9, fps: source.fps, source_url: source.source_url,
      bddl_sha256: source.bddl_sha256, bounds: "start inclusive; end exclusive", alignment: "original LIBERO source index",
      query: request.query ?? null, topic_lineage: topicLineage, image_convention: source.image_convention,
      camera_export: "original compressed images; display thumbnails corrected for OpenGL convention"};
    if (mode === "manifest") return {manifest};
    const output = [], thumbnails = [], files = new Map();
    let cameraBytes = 0;
    for (const [topic, rows] of selected) {
      const camera = known(episode.cameras, topic);
      if (!camera) {
        for (const [stamp, raw] of rows) output.push({topic, stamp, raw});
        continue;
      }
      cameraBytes += rows.reduce((total, row) => total + row[2], 0);
      if (mode === "files") {
        for (const frame of await this.frames(camera, rows)) {
          files.set("cameras/" + topic.slice(cameraPrefix.length) + "/" + frame.stamp + "." + frame.format, frame.data);
        }
      } else {
        for (const i of new Set([0, Math.floor(rows.length / 2), rows.length - 1])) {
          const [frame] = await this.frames(camera, [rows[i]]);
          thumbnails.push({topic, timestamp_ns: frame.stamp, image: await preview(frame, source.image_convention)});
        }
      }
    }
    output.sort((a, b) => Number(a.stamp) - Number(b.stamp));
    const numeric = encoder.encode(output.map(({topic, stamp, raw}) =>
      '{"topic":' + JSON.stringify(topic) + ',"timestamp_ns":' + JSON.stringify(stamp) + ',"data":' + raw + "}\n").join(""));
    if (mode === "files") {
      files.set("telemetry.jsonl", numeric);
      files.set("manifest.json", encoder.encode(JSON.stringify(manifest, null, 2)));
      files.set("sha256.json", encoder.encode(JSON.stringify(await checksums(files), null, 2)));
      return {manifest, files};
    }
    const rows = output.map(({topic, stamp, raw}) => ({topic, timestamp_ns: stamp, data: JSON.parse(raw)}));
    return {manifest, rows, thumbnails, metrics: {messages, numeric_jsonl_bytes: numeric.length,
      compressed_camera_bytes: cameraBytes, sdk_elapsed_ms: 0, method: "Read original samples from the published archive"}};
  }

  async collect(request) {
    if (!Array.isArray(request.windows) || request.windows.length < 1 || request.windows.length > 100) {
      throw Error("Choose between one and 100 moments");
    }
    const context = Number(request.context_s ?? .5);
    if (!Number.isFinite(context) || context < 0 || context > 5) throw Error("Context must be between zero and five seconds");
    const catalog = await this.catalog();
    const items = new Map();
    for (const window of request.windows) {
      const record = catalog.recordings.find(r => r.name === window.name);
      const start = Number(window.start_ns), end = Number(window.end_ns);
      if (!record || !Number.isSafeInteger(start) || !Number.isSafeInteger(end)
        || start < Number(record.start_ns) || end > Number(record.end_ns) || start >= end) {
        throw Error("Moment bounds are outside the recording");
      }
      const pad = Math.round(context * 1e9);
      const topics = [catalog.semantic_version + "/robot/ee_pose", catalog.semantic_version + "/command", ...(window.topics || [])];
      if (request.include_cameras) topics.push(cameraPrefix + "agentview_rgb", cameraPrefix + "eye_in_hand_rgb");
      const {manifest} = await this.slice({name: record.name, start_ns: String(Math.max(Number(record.start_ns), start - pad)),
        end_ns: String(Math.min(Number(record.end_ns), end + pad)), topics: [...new Set(topics)],
        query: window.query || request.query, source_sha256: record.source_sha256}, "manifest");
      items.set(manifest.id, {...manifest, title: record.title, task: record.task, suite: record.suite,
        match_start_ns: String(start), match_end_ns: String(end), match_topics: window.topics || [],
        context_s: context, ...window.source_query && !manifest.query ? {source_query: window.source_query} : {}});
    }
    return [...items.values()];
  }
}

async function preview(frame, convention) {
  const image = await createImageBitmap(new Blob([frame.data], {type: "image/" + frame.format}));
  try {
    const scale = Math.min(1, 180 / Math.max(image.width, image.height));
    const canvas = new OffscreenCanvas(Math.round(image.width * scale), Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    if (convention === "opengl") {
      context.translate(0, canvas.height);
      context.scale(1, -1);
    }
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    return dataUrl("jpeg", new Uint8Array(await (await canvas.convertToBlob({type: "image/jpeg", quality: .8})).arrayBuffer()));
  } finally {
    image.close();
  }
}

export function dataUrl(format, bytes) {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return "data:image/" + (format === "jpg" ? "jpeg" : format) + ";base64," + btoa(binary);
}

export async function checksums(files) {
  return Object.fromEntries(await Promise.all([...files].map(async ([name, data]) => [name, await digest(data)])));
}
