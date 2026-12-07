"""Pack exact recorded replay assets for the browser archive."""
import argparse
import base64
from collections import defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import tarfile

ROOT = Path(__file__).resolve().parents[1]
CAMERAS = ("agentview_rgb", "eye_in_hand_rgb")
MAX_PACK = 16 * 1024 * 1024


def dump(path, document):
    path.write_text(json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                    encoding="utf-8")


def cache_key(view, name, topic=None):
    query = dict(view=view, name=name, host="mosaicod", port=6726)
    if topic is not None:
        query["topic"] = "/observation/images/" + topic
    source = "replay.py" if view == "scene" else "video.py"
    version = (ROOT / "dashboard" / source).read_text()
    return sha256((json.dumps(query, sort_keys=True) + version).encode()).hexdigest()


def read_scene(path):
    raw = path.read_bytes()
    signature, version, length, size, fmt = struct.unpack_from("<4sIIII", raw)
    if (signature, version, length, fmt) != (b"glTF", 2, len(raw), 0x4E4F534A):
        raise ValueError(f"{path.name}: invalid GLB header")
    binary_size, binary_fmt = struct.unpack_from("<II", raw, 20 + size)
    binary = 28 + size
    if binary + binary_size != length or binary_fmt != 0x004E4942:
        raise ValueError(f"{path.name}: invalid GLB data")
    spec = json.loads(raw[20:20+size])
    end = binary
    chunks = []
    for view in spec["bufferViews"]:
        offset = binary + view.get("byteOffset", 0)
        data = raw[offset:offset+view["byteLength"]]
        if view["buffer"] != 0 or offset < end or any(raw[end:offset]) or len(data) != view["byteLength"]:
            raise ValueError(f"{path.name}: unsupported GLB buffer layout")
        chunks.append((offset, data))
        end = offset + len(data)
    if any(raw[end:]):
        raise ValueError(f"{path.name}: unsupported GLB padding")
    return raw, binary, chunks


def pack(root, cache, revision):
    data = root / "data"
    scenes = data / "scenes"
    scenes.mkdir(exist_ok=True)
    catalog_file = data / "catalog.json"
    catalog = json.loads(catalog_file.read_text(encoding="utf-8"))
    identities = {record["name"]: record["id"] for record in catalog["recordings"]}
    identities.update({run["sequence"]: "policy-" + run["id"] for run in catalog["policies"]["runs"]})
    blobs, membership, models = {}, defaultdict(set), {}
    video_bytes, original_bytes = 0, 0
    for name, identity in identities.items():
        raw, head, pieces = read_scene(cache / cache_key("scene", name))
        digest = sha256(raw).hexdigest()
        original_bytes += len(raw)
        recipe = []
        for offset, piece in pieces:
            key = sha256(piece).digest()
            blobs.setdefault(key, piece)
            membership[key].add(identity)
            recipe.append((offset, key))
        models[identity] = (len(raw), raw[:head], recipe, digest)

        for topic in CAMERAS:
            video = cache / cache_key("video", name, topic)
            with video.open("rb") as source:
                if source.read(8)[4:] != b"ftyp":
                    raise ValueError(f"{name}: invalid {topic} video")
            destination = data / "episodes" / f"{identity}-{topic}.mp4"
            shutil.copyfile(video, destination)
            video_bytes += destination.stat().st_size

    # A pack contains only chunks used together. Opening a scene fetches its own
    # packs, while scenes that share robots and rooms reuse cached HTTP responses.
    by_set = defaultdict(list)
    for key, group in membership.items():
        by_set[tuple(sorted(group))].append(key)
    locations = {}
    unique_bytes = 0
    pack_number = 0
    with ExitStack() as stack:
        for keys in sorted(by_set.items()):
            offset = 0
            active = None
            for key in keys[1]:
                content = blobs[key]
                if not content:
                    continue
                if active is None or offset + len(content) > MAX_PACK:
                    if active is not None:
                        active.close()
                    active = stack.enter_context((scenes / f"{pack_number}.bin").open("wb"))
                    number = pack_number
                    pack_number += 1
                    offset = 0
                locations[key] = (number, offset, len(content))
                active.write(content)
                unique_bytes += len(content)
                offset += len(content)
            if active is not None:
                active.close()

    for identity, (size, head, recipe, digest) in models.items():
        reconstructed = bytearray(size)
        reconstructed[:len(head)] = head
        parts = []
        for destination, key in recipe:
            if key not in locations:
                continue
            number, offset, count = locations[key]
            reconstructed[destination:destination+count] = blobs[key]
            parts.append([number, offset, count, destination])
        if sha256(reconstructed).hexdigest() != digest:
            raise ValueError(f"{identity}: GLB reconstruction differs")
        dump(scenes / f"{identity}.json", dict(size=size, head=base64.b64encode(head).decode(),
                                               parts=parts, sha256=digest))

    catalog.update(media=identities, export_revision=revision, license="Apache-2.0")
    dump(catalog_file, catalog)
    paths = sorted(path for path in data.rglob("*") if path.is_file() and path.name != "checksums.json")
    checksums = {}
    for path in paths:
        checksums[path.relative_to(data).as_posix()] = sha256(path.read_bytes()).hexdigest()
    stats = dict(recordings=len(catalog["recordings"]), policy_runs=len(catalog["policies"]["runs"]),
                 scenes=len(models), videos=len(models) * 2, source_glb_bytes=original_bytes,
                 packed_glb_bytes=unique_bytes, video_bytes=video_bytes,
                 data_bytes=sum(path.stat().st_size for path in paths), sha256=checksums)
    dump(data / "checksums.json", stats)
    if stats["data_bytes"] >= 900_000_000:
        raise ValueError("The export would leave insufficient space under the GitHub Pages size limit")
    print(json.dumps({key: value for key, value in stats.items() if key != "sha256"}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--cache", type=Path, default=Path.home()/".cache/mosaico-libero/dashboard")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    pack(args.export, args.cache, args.revision)
    if args.archive:
        with tarfile.open(args.archive, "w:gz", compresslevel=3) as archive:
            archive.add(args.export / "data", arcname="data")


if __name__ == "__main__":
    main()
