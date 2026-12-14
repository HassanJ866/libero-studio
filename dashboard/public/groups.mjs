import { checksums } from "./archive.mjs";

const encoder = new TextEncoder();
const encode = value => encoder.encode(JSON.stringify(value, null, 2));
const fields = ["query", "source_query", "match_start_ns", "match_end_ns", "match_topics", "context_s"];
const table = Uint32Array.from({length: 256}, (_, byte) => {
  for (let i = 0; i < 8; i++) byte = (byte >>> 1) ^ (byte & 1 ? 0xedb88320 : 0);
  return byte;
});

export function zip(files) {
  const local = [], central = [];
  let offset = 0, centralBytes = 0;
  if (files.size > 65535) throw Error("Too many files for one archive");
  for (const [path, data] of files) {
    const name = encoder.encode(path);
    let crc = 0xffffffff;
    for (const byte of data) crc = (crc >>> 8) ^ table[(crc ^ byte) & 255];
    crc = (crc ^ 0xffffffff) >>> 0;
    const header = new DataView(new ArrayBuffer(30));
    header.setUint32(0, 0x04034b50, true);
    header.setUint16(4, 20, true);
    header.setUint16(6, 0x800, true);
    header.setUint16(12, 0x21, true);
    header.setUint32(14, crc, true);
    header.setUint32(18, data.byteLength, true);
    header.setUint32(22, data.byteLength, true);
    header.setUint16(26, name.byteLength, true);
    local.push(header.buffer, name, data);
    const entry = new DataView(new ArrayBuffer(46));
    entry.setUint32(0, 0x02014b50, true);
    entry.setUint16(4, 20, true);
    new Uint8Array(entry.buffer, 6, 24).set(new Uint8Array(header.buffer, 4, 24));
    entry.setUint32(42, offset, true);
    central.push(entry.buffer, name);
    centralBytes += 46 + name.byteLength;
    offset += 30 + name.byteLength + data.byteLength;
  }
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.size, true);
  end.setUint16(10, files.size, true);
  end.setUint32(12, centralBytes, true);
  end.setUint32(16, offset, true);
  return new Blob([...local, ...central, end.buffer], {type: "application/zip"});
}

class Storage {
  async connection() {
    this.db ||= new Promise((resolve, reject) => {
      const request = indexedDB.open("libero-studio-public-groups", 1);
      request.onupgradeneeded = () => request.result.createObjectStore("groups");
      request.onerror = () => reject(request.error);
      request.onsuccess = () => resolve(request.result);
    });
    try {
      return await this.db;
    } catch (error) {
      this.db = null;
      throw error;
    }
  }

  async transact(mode, fn) {
    const db = await this.connection();
    const tx = db.transaction("groups", mode);
    const result = fn(tx.objectStore("groups"));
    return new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve(result.result);
      tx.onabort = tx.onerror = () => reject(tx.error || Error("Browser storage is unavailable"));
    });
  }

  async read() {
    return await this.transact("readonly", store => store.get("library")) ?? {version: 1, items: [], groups: []};
  }

  write(data) {
    return this.transact("readwrite", store => store.put(data, "library"));
  }
}

function member(data, id) {
  const group = data.groups.find(item => item.id === id);
  if (!group) throw Error("Moment group not found");
  return group;
}

function included(data, group) {
  const byId = new Map(data.items.map(item => [item.id, item]));
  return group.clip_ids.filter(id => byId.has(id) && group.reviews[id] !== "exclude")
    .map(id => ({...byId.get(id), ...group.origins[id]}));
}

export class Groups {
  constructor(archive, storage = new Storage()) {
    this.archive = archive;
    this.storage = storage;
    this.tail = Promise.resolve();
  }

  read() {
    return this.storage.read();
  }

  async scope(id) {
    const data = await this.read();
    return included(data, member(data, id)).map(({name, start_ns, end_ns}) => ({name, start_ns, end_ns}));
  }

  async apply(request) {
    const operation = request.operation || "create";
    if (!["create", "add", "review", "archive"].includes(operation)) throw Error("Unknown group operation");
    const additions = operation === "create" || operation === "add" ? await this.archive.collect(request) : [];
    const update = async () => {
      const data = await this.read();
      let group;
      if (operation === "create") {
        const title = String(request.title || "").trim();
        if (!title || title.length > 100) throw Error("Give the group a name of one to 100 characters");
        const creationKey = request.creation_key;
        if (creationKey != null && (typeof creationKey !== "string" || !creationKey.length || creationKey.length > 100)) {
          throw Error("Invalid group creation key");
        }
        const existing = creationKey && data.groups.find(item => item.creation_key === creationKey);
        if (existing) return {data, group_id: existing.id};
        if (data.groups.filter(item => !item.archived).length >= 50) throw Error("At most 50 groups can be stored");
        if (request.initial_review != null && request.initial_review !== "keep") throw Error("Invalid initial review");
        group = {id: crypto.randomUUID().replaceAll("-", "").slice(0, 24), title,
          description: String(request.description || "").slice(0, 600), clip_ids: [], origins: {}, reviews: {},
          query: request.query, created_at: Date.now() / 1000, creation_key: creationKey,
          membership: "explicitly selected source windows; exclusions are reversible"};
        data.groups.push(group);
      } else {
        group = member(data, request.id);
      }
      if (operation === "archive") group.archived = request.archived ?? true;
      if (operation === "review") {
        if (!group.clip_ids.includes(request.clip_id) || !["keep", "exclude", "reset"].includes(request.decision)) {
          throw Error("Invalid group member or review decision");
        }
        if (request.decision === "reset") delete group.reviews[request.clip_id];
        else group.reviews[request.clip_id] = request.decision;
      }
      if (additions.length) {
        if (group.archived) throw Error("This group is archived");
        const indexed = new Map(data.items.map(item => [item.id, item]));
        for (const clip of additions) {
          if (!indexed.has(clip.id)) indexed.set(clip.id, {...clip, saved_at: Date.now() / 1000});
          if (group.clip_ids.includes(clip.id)) continue;
          group.clip_ids.push(clip.id);
          group.origins[clip.id] = Object.fromEntries(fields.filter(key => key in clip).map(key => [key, clip[key]]));
          if (operation === "create" && request.initial_review) group.reviews[clip.id] = request.initial_review;
        }
        if (group.clip_ids.length > 100 || indexed.size > 500) {
          throw Error("A group holds up to 100 clips and the library holds up to 500 distinct clips");
        }
        data.items = [...indexed.values()];
      }
      await this.storage.write(data);
      return {data, group_id: group.id};
    };
    const pending = this.tail.then(() => globalThis.navigator?.locks
      ? navigator.locks.request("libero-studio-groups-update", update) : update());
    this.tail = pending.catch(() => {});
    return pending;
  }

  async exportGroup(id) {
    const data = await this.read();
    const group = member(data, id);
    const items = included(data, group);
    if (!items.length) throw Error("Group export requires an included moment");
    const files = new Map();
    let budget = 0;
    for (const item of items) {
      const result = await this.archive.slice(item, "files");
      if (result.manifest.id !== item.id || Object.keys(item.counts).some(key => result.manifest.counts[key] !== item.counts[key])) {
        throw Error("Pinned clip identity or sample counts changed");
      }
      for (const [name, content] of result.files) {
        files.set("clips/" + item.id + "/" + name, content);
        budget += content.byteLength;
      }
      if (budget > 128 * 1024 * 1024) throw Error("Export exceeds 128 MiB; use smaller groups or omit cameras");
    }
    files.set("group.json", encode({group, included_items: items,
      episode_boundaries: "Each clip is independent; no concatenation across recordings."}));
    files.set("sha256.json", encode(await checksums(files)));
    return zip(files);
  }

  async exportClip(id) {
    const data = await this.read();
    const item = data.items.find(clip => clip.id === id);
    if (!item) throw Error("Pinned clip not found");
    return zip((await this.archive.slice(item, "files")).files);
  }
}
