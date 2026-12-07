"""Read-only episode browser. Run python dashboard/server.py with the SDK installed,
or pass --client-container for an existing SDK container with this repo at /repo.
"""
from hashlib import sha256
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import re
import argparse
import base64
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from sdk_worker import SDKWorker
from policy_runs import COLLECTION, MODELS, SUITES, PolicyRuns

ROOT = Path(__file__).resolve().parent


def cache_key(request):
    version = ""
    if request["view"] in ("scene", "motion"):
        version = (ROOT / "replay.py").read_text()
    elif request["view"] == "video":
        version = (ROOT / "video.py").read_text()
    return sha256((json.dumps(request, sort_keys=True) + version).encode()).hexdigest()


def query(request):
    from mosaicolabs import CompressedImage, MosaicoClient, QuerySequence

    with MosaicoClient.connect(request["host"], request["port"]) as client:
        if request["view"] == "library":
            from library import library
            return library(client)
        if request["view"] == "moments":
            from mosaicolabs import QueryOntologyCatalog, QueryTopic
            if str(ROOT.parent) not in sys.path:
                sys.path.insert(0, str(ROOT.parent))
            from libero_native.ingest import LiberoStep

            scope = QuerySequence().with_user_metadata("libero.demo", eq="demo_0")
            if request.get("scope") == "demo":
                scope = QuerySequence().with_name(request["name"])
            elif request.get("scope") != "all":
                scope = (QuerySequence().with_user_metadata("libero.task", eq=request["task"])
                         .with_user_metadata("libero.bddl", eq=request["bddl"]))
            if request["event"] in ("lift", "lower", "move"):
                from library import library, motion_events
                if request.get("scope") == "demo":
                    names = [request["name"]]
                else:
                    recordings = library(client)["recordings"]
                    names = [r["name"] for r in recordings if request.get("scope") == "all"
                             or (r["task"] == request.get("taskKey") and r["suite"] == request.get("suite"))]
                return motion_events(client, names, request["event"])
            timeseries = QueryTopic().with_name("/timeseries")
            def ranges(predicate, gap):
                result = client.query(scope, timeseries, QueryOntologyCatalog(predicate))
                for item in result or []:
                    for topic in item.topics:
                        for cluster in topic.clusterize(clustering_dt_ns=gap):
                            yield item.sequence.name, cluster.timerange

            if request.get("event") == "release":
                # A release starts at the first open command immediately after closure.
                # Native basket demonstrations are sampled at 20 Hz.
                period = 50_000_000
                command = LiberoStep.Q.action[6]
                closed = {(name, window.end) for name, window in ranges(command.gt(0), period+1)}
                moments = [dict(name=name, timestamp=str(window.start))
                           for name, window in ranges(command.lt(0), period+1)
                           if (name, window.start-period) in closed]
            else:
                moments = [dict(name=name, timestamp=str(window.start))
                           for name, window in ranges(LiberoStep.Q.reward.eq(request["reward"]), 1)]
            from library import library
            allowed = {r["name"] for r in library(client)["recordings"]}
            return [m for m in moments if m["name"] in allowed]
        if request["view"] == "catalog":
            if request.get("bddl"):
                scope = (QuerySequence().with_user_metadata("libero.task", eq=request["term"])
                         .with_user_metadata("libero.bddl", eq=request["bddl"]))
                return sorted(item.sequence.name for item in client.query(scope) or [])
            term = request.get("term", "").strip()
            mode = request.get("mode", "task")
            flagged = request.get("flagged", False)
            if not term and not flagged and mode == "task":
                return sorted(client.list_sequences())
            keys = ["libero.goal"] if mode == "goal" else ["libero.task", "_lerobot_.episode.tasks"]
            names = set()
            for key in keys:
                filt = QuerySequence().with_user_metadata(key, match=f"*{term}*")
                if flagged:
                    filt = filt.with_user_metadata("libero.interval_count", gt=0)
                result = client.query(filt)
                if result:
                    names.update(item.sequence.name for item in result)
            return sorted(names)
        sequence = client.sequence_handler(request["name"])
        if sequence is None:
            raise ValueError("Sequence unavailable")
        try:
            if request["view"] == "episode":
                rows = []
                if "/timeseries" in sequence.topics:
                    stream = sequence.get_topic_handler("/timeseries").get_data_streamer()
                    for msg in stream:
                        payload = msg.data.model_dump(mode="json")
                        rows.append([str(msg.timestamp_ns), payload.get("raw_data", payload)])
                return dict(topics=sequence.topics, metadata=sequence.user_metadata, rows=rows)
            timestamp = int(request["timestamp"])
            cameras = [t for t in sequence.topics if t.startswith("/observation/images/")]
            result = {}
            if cameras:
                stream = sequence.get_data_streamer(cameras, timestamp, timestamp + 1)
                for topic, msg in stream:
                    frame = msg.get_data(CompressedImage)
                    if frame and frame.format.value.lower() in ("png", "jpeg", "jpg"):
                        mime = "jpeg" if frame.format.value.lower() == "jpg" else frame.format.value.lower()
                        result[topic] = f"data:image/{mime};base64," + base64.b64encode(frame.data).decode()
            return result
        finally:
            sequence.close()


class Handler(BaseHTTPRequestHandler):
    archive_generation = 0

    def workbench(self, request):
        request = dict(request, host=args.host, port=args.port)
        if request["action"] in ("library", "catalog", "search", "explain", "schema", "series", "slice", "manifest", "collect"):
            return reader.read(dict(request, _generation=Handler.archive_generation))
        # A large ZIP is built in isolation and cannot hold the interactive reader.
        if args.client_container:
            proc = subprocess.run(["docker", "exec", "-i", args.client_container, "python", "-B", "/repo/dashboard/workbench.py"],
                                  input=json.dumps(request).encode(), capture_output=True, timeout=180,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                result = json.loads(proc.stdout)
            except ValueError:
                raise RuntimeError(proc.stderr.decode(errors="replace")[-1500:] or "Workbench worker returned no JSON")
            if proc.returncode or "error" in result:
                raise ValueError(result.get("error", "Workbench request failed"))
            return result
        from workbench import execute
        return execute(request)

    def collection_path(self):
        return Path(cache.name) / "collections-v1.json"

    def collections(self):
        from groups import GroupStore
        return GroupStore(self.collection_path()).read()

    def group_action(self, request):
        from groups import GroupStore
        store = GroupStore(self.collection_path())
        operation = request.get("operation", "create")
        if operation in ("create", "add"):
            if operation == "create" and not str(request.get("title", "")).strip():
                raise ValueError("Name the group before saving it")
            verified = self.workbench(dict(request, action="collect"))
            with collections_lock:
                data = store.read()
                if operation == "create":
                    group = store.create(data, request["title"], request.get("description", ""), verified["items"],
                                         request.get("query"), request.get("creation_key"), request.get("initial_review"))
                else:
                    group = store.add(data, request["id"], verified["items"])
        else:
            if request.get("operation") not in ("review", "archive"):
                raise ValueError("Unknown group operation")
            with collections_lock:
                data = store.read()
                if request["operation"] == "review":
                    group = store.review(data, request["id"], request["clip_id"], request["decision"])
                else:
                    group = store.get(data, request["id"])
                    group["archived"] = bool(request.get("archived", True))
                    store.write(data)
        return dict(data=data, group_id=group["id"])

    def respond(self, status, content, mime, etag=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache" if etag else "no-store")
        if etag:
            self.send_header("ETag", etag)
        self.end_headers()
        self.wfile.write(content)

    def media(self, request):
        scene = request["view"] in ("scene", "motion")
        key = cache_key(request)
        path = Path(cache.name) / key
        if args.preview_dir:
            prepared = args.preview_dir / key
            if prepared.is_file():
                path = prepared
        with locks_guard:
            lock = locks.setdefault(key, Lock())
        with lock:
            if not path.exists():
                if args.client_container:
                    cmd = ["docker", "exec", "-i", args.client_container, "python", "-B", "/repo/dashboard/replay.py" if scene else "/repo/dashboard/video.py"]
                    result = subprocess.run(cmd, input=json.dumps(request).encode(), capture_output=True,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=300)
                    if result.returncode:
                        raise ValueError(result.stderr.decode(errors="replace").strip().splitlines()[-1])
                    content = result.stdout
                else:
                    if scene:
                        from replay import build
                        content = build(request)
                    else:
                        from video import encode
                        content = encode(request)
                pending = path.with_suffix(".part")
                pending.write_bytes(content)
                pending.replace(path)
        size = path.stat().st_size
        start, end = 0, size - 1
        requested = self.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
            if match and any(match.groups()):
                first, last = match.groups()
                start = int(first) if first else max(0, size - int(last))
                end = min(end, int(last)) if first and last else end
            else:
                start = size
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if requested else 200)
        self.send_header("Content-Type", {"motion":"application/json", "scene":"model/gltf-binary", "video":"video/mp4"}[request["view"]])
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as source:
            source.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = source.read(min(remaining, 65536))
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_POST(self):
        if self.path in ("/api/workbench", "/api/collections", "/api/groups", "/api/policy/run", "/api/policy/retry"):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1_000_000:
                    raise ValueError("Invalid request size")
                request = json.loads(self.rfile.read(size))
                if self.path in ("/api/policy/run", "/api/policy/retry"):
                    if self.headers.get_content_type() != "application/json" or not isinstance(request, dict):
                        raise ValueError("Expected a JSON policy run request")
                    result = policies.start(request) if self.path.endswith("/run") else policies.retry_replay(request.get("id"))
                elif self.path == "/api/groups":
                    result = self.group_action(request)
                elif self.path == "/api/workbench":
                    if request.get("action") not in ("catalog", "search", "schema", "series", "slice", "explain"):
                        raise ValueError("Unknown workbench operation")
                    # Group membership comes from saved metadata, never from client claims.
                    request.pop("scope_windows", None)
                    if request.get("group_id") and request.get("action") == "search":
                        from groups import GroupStore
                        with collections_lock:
                            data = self.collections()
                            group = GroupStore.get(data, request["group_id"])
                            members = GroupStore.members(data, group, included_only=True)
                        request["scope_windows"] = [{k: item[k] for k in ("name", "start_ns", "end_ns")} for item in members]
                    result = self.workbench(request)
                else:
                    # Save only clips whose exact source streams were successfully retrieved.
                    preview = self.workbench(dict(request, action="manifest"))
                    item = preview["manifest"]
                    item.update(title=str(request.get("title", "Selected clip"))[:160], saved_at=time.time())
                    with collections_lock:
                        result = self.collections()
                        result["items"] = [i for i in result["items"] if i["id"] != item["id"]] + [item]
                        if len(result["items"]) > 500:
                            raise ValueError("Collection limit reached")
                        from groups import GroupStore
                        GroupStore(self.collection_path()).write(result)
                self.respond(200, json.dumps(result).encode(), "application/json")
            except (ValueError, KeyError, TypeError) as error:
                self.respond(400, json.dumps({"error": str(error)}).encode(), "application/json")
            except Exception as error:
                self.respond(503, json.dumps({"error": str(error)}).encode(), "application/json")
            return
        if self.path != "/api/import":
            self.send_error(404)
            return
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            request.update(view="remote_import", host=args.host, port=args.port)
            key = (request["suite"], request["task"], request["demo"])
            from remote import validate
            validate(*key[:2])
            with locks_guard:
                lock = locks.setdefault(key, Lock())
            with lock:
                result = self.remote_request(request)
            with locks_guard:
                Handler.archive_generation += 1
            self.respond(200, json.dumps(result).encode(), "application/json")
        except Exception as error:
            self.respond(503, json.dumps({"error": str(error)}).encode(), "application/json")

    def remote_request(self, request):
        if args.client_container:
            command = ["docker", "exec", "-i", args.client_container, "python", "-B", "/repo/dashboard/remote.py"]
            proc = subprocess.run(command, input=json.dumps(request).encode(), capture_output=True,
                timeout=1800, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            text = proc.stdout.decode(errors="replace")
            for line in reversed(text.splitlines()):
                if line.startswith("REMOTE_RESULT="):
                    return json.loads(line.split("=", 1)[1])
                if line.startswith("REMOTE_ERROR="):
                    raise ValueError(line.split("=", 1)[1])
            raise ValueError(proc.stderr.decode(errors="replace")[-1500:] or "Remote import failed")
        from remote import demos, ingest
        return demos(request["suite"], request["task"]) if request["view"] == "remote_demos" else ingest(request)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api/policy/frame":
            try:
                run = policies.get(parse_qs(url.query).get("id", [""])[0])
                image = (policies.root / run["id"] / "cameras.jpg").read_bytes()
                self.respond(200, image, "image/jpeg")
            except (ValueError, FileNotFoundError):
                self.send_error(404)
            return
        if url.path in ("/api/policy", "/api/policy/run"):
            try:
                if url.path == "/api/policy":
                    result = dict(models=list(MODELS.values()), collection=COLLECTION, suites=SUITES, runs=policies.list())
                else:
                    result = policies.get(parse_qs(url.query).get("id", [""])[0])
                self.respond(200, json.dumps(result).encode(), "application/json")
            except ValueError as error:
                self.respond(404, json.dumps({"error": str(error)}).encode(), "application/json")
            return
        if url.path in ("/api/collections", "/api/groups"):
            with collections_lock:
                result = self.collections()
            self.respond(200, json.dumps(result).encode(), "application/json")
            return
        if url.path == "/api/group-export":
            try:
                from groups import GroupStore
                identity = parse_qs(url.query).get("id", [""])[0]
                with collections_lock:
                    data = self.collections()
                    group = GroupStore.get(data, identity)
                    members = GroupStore.members(data, group, included_only=True)
                result = self.workbench(dict(action="group_export", group=group, items=members))
                content = base64.b64decode(result["archive"])
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="mosaico-group-{group["id"]}.zip"')
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except Exception as error:
                self.respond(400, json.dumps({"error": str(error)}).encode(), "application/json")
            return
        if url.path == "/api/clip-export":
            try:
                identity = parse_qs(url.query).get("id", [""])[0]
                with collections_lock:
                    item = next((i for i in self.collections()["items"] if i["id"] == identity), None)
                if item is None:
                    raise ValueError("Saved clip not found")
                result = self.workbench(dict(item, action="export"))
                content = base64.b64decode(result["archive"])
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="mosaico-clip-{item["id"]}.zip"')
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except Exception as error:
                self.respond(400, json.dumps({"error": str(error)}).encode(), "application/json")
            return
        files = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
                 "/showcase.js": ("showcase.js", "text/javascript"), "/showcase.css": ("showcase.css", "text/css")}
        files["/policy.css"] = ("policy.css", "text/css")
        for module in ("studio-ui.js", "studio-evidence.js", "studio-groups.js", "studio-player.js", "studio-policy.js"):
            files["/" + module] = (module, "text/javascript")
        for asset, mime in (
            ("libero-room.hdr", "application/octet-stream"),
            ("libero-studio-icon.png", "image/png"),
            ("model-viewer.min.js", "text/javascript"),
            ("mosaico.svg", "image/svg+xml"),
            ("manrope-regular.woff2", "font/woff2"),
            ("manrope-bold.woff2", "font/woff2"),
        ):
            files["/assets/" + asset] = ("assets/" + asset, mime)
        if url.path in files:
            name, mime = files[url.path]
            path = ROOT / name
            stat = path.stat()
            etag = f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
            else:
                self.respond(200, path.read_bytes(), mime, etag)
            return
        if url.path == "/api/suites":
            self.respond(200, (ROOT / "libero_suites.json").read_bytes(), "application/json")
            return
        if url.path == "/api/remote_demos":
            try:
                values = parse_qs(url.query)
                result = self.remote_request(dict(view="remote_demos", suite=values["suite"][0], task=values["task"][0]))
                self.respond(200, json.dumps(result).encode(), "application/json")
            except Exception as error:
                self.respond(503, json.dumps({"error":str(error)}).encode(), "application/json")
            return
        view = url.path.removeprefix("/api/")
        if url.path != "/api/" + view or view not in ("library", "catalog", "moments", "episode", "frames", "video", "scene", "motion"):
            self.send_error(404)
            return
        params = parse_qs(url.query)
        try:
            if view == "library":
                self.respond(200, json.dumps(self.workbench({"action": "library"})).encode(), "application/json")
                return
            request = dict(view=view, host=args.host, port=args.port)
            if view == "moments":
                request["scope"] = params.get("scope", ["current"])[0]
                if request["scope"] == "demo":
                    request["name"] = params["name"][0]
                elif request["scope"] != "all":
                    request.update(task=params.get("task", [""])[0], bddl=params.get("bddl", [""])[0],
                                   taskKey=params.get("taskKey", [""])[0], suite=params.get("suite", [""])[0])
                request["event"] = params.get("event", ["reward"])[0]
                request["reward"] = int(params.get("reward", ["1"])[0])
            elif view == "catalog":
                request.update(bddl=params.get("bddl", [""])[0], term=params.get("term", params.get("task", [""]))[0],
                               mode=params.get("mode", ["task"])[0],
                               flagged=params.get("flagged", ["0"])[0] == "1")
            else:
                request["name"] = params["name"][0]
            if view == "episode" and args.preview_dir:
                prepared = args.preview_dir / cache_key(request)
                if prepared.is_file():
                    self.respond(200, prepared.read_bytes(), "application/json")
                    return
            if view in ("scene", "motion"):
                return self.media(request)
            if view == "video":
                request["topic"] = params["topic"][0]
                return self.media(request)
            if view == "frames":
                request["timestamp"] = int(params["timestamp"][0])
            response_path = Path(cache.name) / ("query-" + cache_key(request))
            lifetime = 60 if view == "moments" else None
            cacheable = view in ("episode", "moments")
            with locks_guard:
                response_lock = locks.setdefault(str(response_path), Lock())
            with response_lock:
                if cacheable and response_path.exists() and (lifetime is None or time.time()-response_path.stat().st_mtime<lifetime):
                    self.respond(200, response_path.read_bytes(), "application/json")
                    return
            if args.client_container:
                command = ["docker", "exec", "-i", args.client_container, "python", "-B", "/repo/dashboard/server.py", "--query"]
                proc = subprocess.run(command, input=json.dumps(request).encode(), capture_output=True,
                                      timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if proc.returncode:
                    raise RuntimeError(proc.stderr.decode(errors="replace").strip().splitlines()[-1])
                content = proc.stdout
            else:
                content = json.dumps(query(request)).encode()
            if cacheable:
                with response_lock:
                    pending = response_path.with_suffix(".part")
                    pending.write_bytes(content)
                    pending.replace(response_path)
            self.respond(200, content, "application/json")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            self.respond(503, json.dumps({"error":str(error)}).encode(), "application/json")


if __name__ == "__main__":
    if sys.argv[1:] == ["--query"]:
        print(json.dumps(query(json.load(sys.stdin))))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--preview-dir", type=Path, help="Prepared replay cache for this archive")
        parser.add_argument("--client-container")
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=6726)
        parser.add_argument("--listen-host", default="127.0.0.1")
        parser.add_argument("--listen-port", type=int, default=8770)
        args = parser.parse_args()
        policies = PolicyRuns(args.host, args.port, args.client_container, args.listen_port)
        locks, locks_guard, collections_lock = {}, Lock(), Lock()
        cache_dir = Path.home()/".cache"/"mosaico-libero"/"dashboard"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache = SimpleNamespace(name=str(cache_dir))
        command = ([sys.executable, "-B", str(ROOT / "workbench.py")] if not args.client_container else
                   ["docker", "exec", "-i", args.client_container, "python", "-B", "/repo/dashboard/workbench.py"])
        reader = SDKWorker([*command, "--serve", args.host, str(args.port)])
        def warm_presets():
            warm = dict(action="warm", host=args.host, port=args.port, include_preview=True)
            try:
                first = reader.read(dict(warm, initial_preset="raised_open", _generation=Handler.archive_generation))
                for preset in first["presets"]:
                    if preset == "raised_open":
                        continue
                    while True:
                        time.sleep(.25)
                        response = reader.read(dict(warm, initial_preset=preset, _generation=Handler.archive_generation),
                                               idle_only=True)
                        if response is not None:
                            break
            except Exception as error:
                print(f"Remaining presets will load on demand: {error}", file=sys.stderr, flush=True)

        try:
            with ThreadingHTTPServer((args.listen_host, args.listen_port), Handler) as server:
                Thread(target=warm_presets, daemon=True, name="prepare-preset-moments").start()
                server.serve_forever()
        finally:
            reader.close()
