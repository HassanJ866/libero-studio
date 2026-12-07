import { Archive, dataUrl } from "./archive.mjs";
import { Groups } from "./groups.mjs";

const base = new URL(self.registration.scope);
const apiPath = base.pathname + "api/";
const archive = new Archive(base);
const groups = new Groups(archive);
const rawOptions = {headers: {"Content-Type": "application/octet-stream"}};

self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (url.origin === base.origin && url.pathname.startsWith(apiPath)) {
    event.respondWith(route(url.pathname.slice(apiPath.length), url.searchParams, event.request)
      .catch(error => Response.json({error: error.message}, {status: 400})));
  }
});

async function workbench(request) {
  const action = request.action;
  if (action === "catalog") {
    const {media, source, policies, ...catalog} = await archive.catalog();
    const preset = catalog.presets.find(item => item.id === request.initial_preset);
    if (!preset) return catalog;
    const initial = await archive.search({conditions: preset.conditions, minimum: preset.minimum,
      include_preview: request.include_preview});
    return {...catalog, initial};
  }
  if (action === "search") {
    const {scope_windows, ...query} = request;
    if (query.group_id) query.scope_windows = await groups.scope(query.group_id);
    return archive.search(query);
  }
  if (action === "explain") return archive.explain(request);
  if (action === "schema") return archive.schema(request.name);
  if (action === "series") return archive.series(request.name, request.topic);
  if (action === "slice") return archive.slice(request);
  throw Error("Unknown workbench operation");
}

async function moments(params) {
  const name = params.get("scope") === "demo" ? params.get("name") : undefined;
  const event = params.get("event");
  const field = event === "release" ? "opening" : event === "move" ? "moving" : event;
  const value = event === "reward" ? Number(params.get("reward") || 1) : true;
  const result = await archive.search({name, conditions: [{field, op: "eq", value}],
    gap: field === "moving" ? .051 : .001, minimum: field === "moving" ? .2 : 0});
  return result.windows.map(window => ({name: window.name, timestamp: window.start_ns,
    object: ["lift", "lower"].includes(field) ? window.topics[0]?.split("/").at(-1)?.replaceAll("_", " ") : undefined}));
}

async function route(path, params, request) {
  const name = params.get("name");
  if (request.method === "POST") {
    if (path === "workbench") return Response.json(await workbench(await request.json()));
    if (path === "groups") return Response.json(await groups.apply(await request.json()));
    return Response.json({error: "This operation runs in the local studio."}, {status: 405});
  }
  if (request.method !== "GET") return new Response(null, {status: 405});
  switch (path) {
    case "library": {
      const {recordings, suites} = await archive.catalog();
      return Response.json({recordings, suites});
    }
    case "episode": {
      const episode = await archive.episode(name);
      return Response.json({topics: episode.topics.map(topic => topic.name), metadata: {libero: episode.source},
        rows: episode.streams["/timeseries"].map(([stamp, raw]) => [stamp, JSON.parse(raw)])});
    }
    case "video":
      return Response.redirect((await archive.mediaPath(name, params.get("topic"))).href, 307);
    case "scene":
      return new Response(await archive.scene(name), {headers: {"Content-Type": "model/gltf-binary"}});
    case "motion":
      return Response.json(null);
    case "moments":
      return Response.json(await moments(params));
    case "remote_demos":
      return Response.json(["demo_0"]);
    case "frames": {
      const episode = await archive.episode(name);
      const timestamp = params.get("timestamp");
      const entries = await Promise.all(Object.entries(episode.cameras).map(async ([topic, camera]) => {
        const [frame] = await archive.frames(camera, camera.frames.filter(([stamp]) => stamp === timestamp));
        return frame ? [topic, dataUrl(frame.format, frame.data)] : null;
      }));
      return Response.json(Object.fromEntries(entries.filter(Boolean)));
    }
    case "policy": {
      const {policies} = await archive.catalog();
      return Response.json({...policies, published: true});
    }
    case "policy/run": {
      const {policies} = await archive.catalog();
      const run = policies.runs.find(item => item.id === params.get("id"));
      return run ? Response.json(run) : Response.json({error: "Published rollout not found"}, {status: 404});
    }
    case "collections":
    case "groups":
      return Response.json(await groups.read());
    case "group-export":
      return new Response(await groups.exportGroup(params.get("id")), rawOptions);
    case "clip-export":
      return new Response(await groups.exportClip(params.get("id")), rawOptions);
    default:
      return Response.json({error: "Unknown archive request"}, {status: 404});
  }
}
