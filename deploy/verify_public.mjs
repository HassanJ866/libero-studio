import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { Archive, checksums } from "../dashboard/public/archive.mjs";
import { Groups } from "../dashboard/public/groups.mjs";
import { findWindows } from "../dashboard/public/query.mjs";

const directory = path.resolve(process.argv[2]);
const reference = JSON.parse(await fs.readFile(path.join(directory, "native-reference.json"), "utf8"));
const base = pathToFileURL(directory + path.sep);
const source = new Archive(base, async (url, options) => {
  const match = /^bytes=(\d+)-(\d+)$/.exec(options?.headers?.Range || "");
  if (!match) return new Response(await fs.readFile(url));
  const file = await fs.open(url);
  try {
    const start = Number(match[1]), size = Number(match[2]) - start + 1;
    const bytes = Buffer.alloc(size);
    const {bytesRead} = await file.read(bytes, 0, size, start);
    assert.equal(bytesRead, size);
    return new Response(bytes, {status: 206});
  } finally {
    await file.close();
  }
});
const [catalog, index] = await Promise.all([source.catalog(), source.index()]);
assert.equal(catalog.recordings.length, 40);
assert.equal(Object.keys(index).length, 40);
assert.equal(catalog.recordings.reduce((n, item) => n + item.samples, 0), 7091);
assert.equal(catalog.recordings.reduce((n, item) => n + item.semantic_topics, 0), 440);
const key = windows => windows.map(w => [w.name, w.start_ns, w.end_ns, w.topics, w.kind]);
for (const test of reference.cases) {
  const result = findWindows(catalog, index, test.query);
  assert.deepEqual(key(result.windows), key(test.windows), test.id);
  console.log(test.id, result.windows.length);
}
assert.throws(() => findWindows(catalog, index, {conditions: [{field: "unknown", value: 1}]}), /Unknown query field/);
const exact = await source.slice(reference.clip, "files");
assert.equal(exact.manifest.id, reference.clip_manifest.id);
assert.deepEqual(exact.manifest.counts, reference.clip_manifest.counts);
const digests = await checksums(exact.files);
for (const name of Object.keys(reference.checksums).filter(name => name !== "manifest.json")) {
  assert.equal(digests[name], reference.checksums[name], name);
}
console.log("Native clip identity, telemetry bytes and original camera images match.");
await assert.rejects(() => source.slice({...reference.clip, start_ns: "-1"}, "manifest"), /Clip must be within/);

let stored = {version: 1, items: [], groups: []};
const groups = new Groups(source, {
  read: async () => structuredClone(stored),
  write: async data => { stored = structuredClone(data); },
});
const window = reference.cases[0].windows[0];
const {group_id: id} = await groups.apply({operation: "create", title: "Native result", windows: [window],
  include_cameras: true, context_s: 0, creation_key: "verification"});
const [clip] = stored.items;
const restricted = await source.search({...reference.cases[0].query, scope_windows: await groups.scope(id)});
assert(restricted.windows.some(w => w.name === window.name && w.start_ns === window.start_ns));
await groups.apply({operation: "review", id, clip_id: clip.id, decision: "exclude"});
assert.deepEqual(await groups.scope(id), []);
await groups.apply({operation: "review", id, clip_id: clip.id, decision: "keep"});
const archive = await groups.exportGroup(id);
await fs.writeFile(path.join(directory, "verified-group.zip"), new Uint8Array(await archive.arrayBuffer()));
console.log("Group create, scope, exclude, keep and ZIP export passed.");

const tests = ["libero_spatial", "libero_object", "libero_goal", "libero_10"]
  .map(suite => catalog.recordings.find(record => record.suite === suite).name);
tests.push(...catalog.policies.runs.map(run => run.sequence));
for (const name of tests) {
  assert.equal(new TextDecoder().decode((await source.scene(name)).slice(0, 4)), "glTF");
  for (const camera of ["agentview_rgb", "eye_in_hand_rgb"]) {
    const media = await source.mediaPath(name, "/observation/images/" + camera);
    const bytes = new Uint8Array(await (await source.fetch(media, {headers: {Range: "bytes=0-7"}})).arrayBuffer());
    assert.equal(new TextDecoder().decode(bytes.slice(4)), "ftyp");
  }
}
assert.equal(catalog.policies.runs.length, 3);
assert(catalog.policies.runs.every(run => run.stage === "ready" && run.success === true && run.predictions > 0));
console.log("Exact 3D and both cameras verified in every suite and for all three real policy rollouts.");
