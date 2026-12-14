"""Prepare native replay previews ahead of interactive use in the SDK environment."""
import argparse
from functools import lru_cache
import json
from pathlib import Path

from mosaicolabs import MosaicoClient
import replay
from server import cache_key, query
from video import encode


def prepare(directory, host, port):
    directory.mkdir(parents=True, exist_ok=True)
    replay.load_model = lru_cache(maxsize=1)(replay.load_model)
    with MosaicoClient.connect(host, port) as client:
        names = sorted(name for name in client.list_sequences() if name.startswith("libero_native_"))
    for index, name in enumerate(names, 1):
        base = dict(host=host, port=port, name=name)
        def write(view, producer, **params):
            request = dict(base, view=view, **params)
            path = directory / cache_key(request)
            if not path.exists():
                pending = path.with_suffix(".part")
                pending.write_bytes(producer(request))
                pending.replace(path)
            return path

        path = write("episode", lambda req: json.dumps(query(req), separators=(",", ":")).encode())
        write("motion", replay.build)
        for topic in json.loads(path.read_bytes())["topics"]:
            if topic.startswith("/observation/images/"):
                write("video", encode, topic=topic)
        print(f"{index}/{len(names)} {name}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=6726)
    options = parser.parse_args()
    prepare(options.directory, options.host, options.port)
