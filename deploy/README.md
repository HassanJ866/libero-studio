# Deploy LIBERO Studio

[Open LIBERO Studio](https://hassanj866.github.io/libero-studio/) to use the public dashboard. GitHub Pages serves the verified archive directly to the browser.

## Run the full studio with Docker

Run the dashboard, Python API, Mosaico daemon, and PostgreSQL on your machine to import demos or launch a new policy run.

    bash deploy/start.sh --seed

Open [LIBERO Studio on localhost](http://127.0.0.1:8771/) after startup.

The first start builds the pinned Mosaico daemon and the Python environments. Seeding imports demo 0 for each of the 40 tasks across Spatial, Object, Goal, and Long. It reads the pinned public LIBERO HDF5 revision, checks each selected recording and task definition against the local demo hashes, and verifies the reconstructed semantic topics in Mosaico.

Watch [`runs/updates_table.md`](runs/updates_table.md) after seeding starts. The table shows each task's status, sample count, and semantic-topic count. A successful import has 40 verified tasks, 7,091 samples, and 440 typed topics. Rerunning the seed verifies already-imported recordings and resumes after a failure.

## Reopen the archive

After restarting the same environment, run `bash deploy/start.sh` to reuse its Docker volumes. PostgreSQL metadata, Mosaico data, studio groups, and policy artifacts persist in those volumes while that environment exists. [The archive manifest](archive.json) holds identities and verification counts. The recording media is fetched during seeding.

Use the [studio verification commands](../dashboard/README.md#run-and-verify) to check live search and clip export after seeding. To run them from the Compose environment, use `docker compose -f deploy/compose.yaml --env-file deploy/.env exec -T studio python -B dashboard/verify_showcase.py`.

## Publish the browser showcase

The public dashboard uses the same UI with the verified Mosaico data exported as static assets. It runs searches and keeps clip groups in browser storage. The Policies workspace replays published rollouts. Launch new policies in the running Python studio.

The GitHub Pages workflow downloads the release asset pinned in `deploy/pages_archive.json` and verifies its SHA-256 and the content checksums before publishing. The native exporter reads the pinned 40 demo-0 recordings, preserves the original camera bytes and timestamps, and writes a reference for exact query and clip verification. From an environment with the studio SDK and a seeded Mosaico archive, run `python -B deploy/export_public.py --help` for the export options. Use `python -B deploy/pack_public.py --help` to pack cached replays and `node deploy/verify_public.mjs <export-directory>` to check the browser query and export paths against Mosaico.

### Google Analytics

Set the repository Actions variable `GA_MEASUREMENT_ID` to the public measurement ID of a dedicated GA4 web stream, then run the Pages workflow. Turn off Enhanced Measurement for that stream so the dashboard controls which URLs are reported. The exported site uses automatic GA4 page views with session cookies and advertising disabled. A saved opt-out, Global Privacy Control or Do Not Track prevents the tag from loading. Visits use the page path without search parameters or fragments, and referral URLs include only their origin. The local Python dashboard uses no Google tag.
