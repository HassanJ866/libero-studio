#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--seed" ) ]]; then
    printf 'Usage: %s [--seed]\n' "$0" >&2
    exit 2
fi

if [[ ! -f .env ]]; then
    password="$(openssl rand -hex 32)"
    (umask 077; set -C; printf 'STUDIO_DB_PASSWORD=%s\n' "$password" > .env)
fi
mkdir -p runs

docker compose up --detach --build --wait --wait-timeout 360
if [[ "${1:-}" == "--seed" ]]; then
    docker compose exec -T studio python -B deploy/seed_archive.py
    docker compose restart studio
    docker compose up --detach --no-build --wait --wait-timeout 360 studio
fi

printf 'LIBERO Studio is listening at http://127.0.0.1:8771/\n'
