"""Build the GitHub Pages dashboard from a checksum-pinned browser archive."""
import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"


def sha(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def verify(data):
    summary = json.loads((data / "checksums.json").read_text(encoding="utf-8"))
    listed = set(summary["sha256"])
    actual = {file.relative_to(data).as_posix() for file in data.rglob("*")
              if file.is_file() and file.name != "checksums.json"}
    if listed != actual:
        raise ValueError("The archive contains unlisted or missing files")
    if summary["recordings"] != 40 or summary["videos"] != 2 * summary["scenes"]:
        raise ValueError("The archive does not contain every demonstration and its cameras")
    for name, expected in summary["sha256"].items():
        if sha(data / name) != expected:
            raise ValueError(f"{name} failed its content checksum")
    return summary


def extract(source, output, pin):
    if sha(source) != pin["sha256"]:
        raise ValueError("The release asset hash does not match deploy/pages_archive.json")
    with tarfile.open(source, "r:gz") as archive:
        members = archive.getmembers()
        paths = set()
        for member in members:
            path = PurePosixPath(member.name)
            if (not path.parts or path.parts[0] != "data" or ".." in path.parts or path in paths
                    or not (member.isfile() or member.isdir())):
                raise ValueError(f"Unexpected archive path: {member.name}")
            paths.add(path)
        if sum(member.size for member in members) > 900_000_000:
            raise ValueError("The browser archive is too large for GitHub Pages")
        archive.extractall(output, members=members, filter="data")


def build(output, version):
    inputs = [ROOT / "index.html", DASHBOARD / "index.html", Path(__file__).resolve(),
              *sorted((DASHBOARD / "public").glob("*.mjs")), *sorted(DASHBOARD.glob("*.js")),
              *sorted(DASHBOARD.glob("*.css"))]
    version = sha256((version + "".join(sha(path) for path in inputs)).encode()).hexdigest()[:20]
    app = (ROOT / "index.html").read_text(encoding="utf-8")
    template = (DASHBOARD / "index.html").read_text(encoding="utf-8")
    body = re.search(r"<body>(.*?)</body>", template, re.S).group(1).strip()
    body = body.replace('src="/assets/', 'src="./assets/')
    body = body.replace("<h2>Recent runs</h2>", "<h2>Published runs</h2>")
    body = body.replace("Explore LeRobot models and run SmolVLA on a LIBERO task.",
                        "Replay recorded SmolVLA runs on LIBERO tasks.")
    body = body.replace("Choose a task to run", "Select a recorded run")
    body = body.replace("Reading Mosaico data…", "Reading the LIBERO archive…")
    app = app.replace("<!-- dashboard-body -->", body).replace("__ARCHIVE_VERSION__", version)
    measurement_id = os.environ.get("GA_MEASUREMENT_ID", "").strip()
    if measurement_id and not re.fullmatch(r"G-[A-Z0-9]{6,20}", measurement_id):
        raise ValueError("GA_MEASUREMENT_ID must contain a GA4 measurement ID")
    analytics = ""
    if measurement_id:
        analytics = (f'<meta name="ga-measurement-id" content="{measurement_id}">\n'
                     f'  <script type="module" src="./public/analytics.mjs?v={version}"></script>')
    app = app.replace("<!-- analytics-config -->", analytics)
    (output / "index.html").write_text(app, encoding="utf-8")
    (output / "worker.mjs").write_text('import "./public/worker.mjs";\n', encoding="utf-8")
    shutil.copytree(DASHBOARD / "public", output / "public", dirs_exist_ok=True)
    shutil.copytree(DASHBOARD / "assets", output / "assets", dirs_exist_ok=True)
    for file in [DASHBOARD / "app.js", DASHBOARD / "showcase.js", *DASHBOARD.glob("studio-*.js"), *DASHBOARD.glob("*.css")]:
        code = file.read_text(encoding="utf-8")
        code = code.replace('"/api/', '"./api/').replace('"/assets/', '"./assets/')
        code = code.replace("● Connected", "● Archive ready").replace("url(/assets/", "url(./assets/")
        if file.name == "showcase.js":
            code = code.replace('$' + '{plural(r.native_calls,"native SDK call")}', "computed in browser")
        (output / file.name).write_text(code, encoding="utf-8")
    shutil.copyfile(ROOT / "LICENSE", output / "LICENSE")
    (output / ".nojekyll").touch()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    options.output.mkdir(parents=True, exist_ok=True)
    if options.archive.is_dir():
        source = options.archive / "data"
        if (options.output / "data").resolve() != source.resolve():
            shutil.copytree(source, options.output / "data", dirs_exist_ok=True)
        version = sha(source / "checksums.json")[:16]
    else:
        pin = json.loads((ROOT / "deploy/pages_archive.json").read_text())
        extract(options.archive, options.output, pin)
        version = pin["sha256"][:16]
    summary = verify(options.output / "data")
    build(options.output, version)
    total = sum(path.stat().st_size for path in options.output.rglob("*") if path.is_file())
    if total >= 1_000_000_000:
        raise ValueError("The published site exceeds the GitHub Pages size limit")
    print(f'{summary["recordings"]} demos, {summary["policy_runs"]} real policy rollouts; site {total:,} bytes')


if __name__ == "__main__":
    main()
