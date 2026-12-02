#!/usr/bin/env bash
# Start the pretend AWS (Floci) and the database, create the AWS pieces, and prepare the database.
#
#   local/floci/up.sh        (or: make floci-up)
#
# Then start the app with local/floci/run.sh (or: make floci-run, or the
# "campaign-manager-floci" entry in .claude/launch.json).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
cd "${ROOT}"
# shellcheck source=env.sh
source "${HERE}/env.sh"
COMPOSE=(docker compose -f "${HERE}/docker-compose.yml")

command -v docker >/dev/null || { echo "docker not found - install Docker Desktop" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running - open Docker Desktop and try again" >&2; exit 1; }

if curl -sf "${AWS_ENDPOINT_URL}/_floci/health" >/dev/null; then
  echo "> Floci is already running at ${AWS_ENDPOINT_URL}; using it"
  "${COMPOSE[@]}" up -d --wait postgres
else
  echo "> starting Floci and Postgres"
  "${COMPOSE[@]}" --profile floci up -d --wait
fi

echo "> creating the AWS pieces inside Floci"
.venv/bin/python "${HERE}/provision.py"

echo "> preparing the database and checking every permission (scripts/aws_bootstrap.py)"
.venv/bin/python -m scripts.aws_bootstrap --env "${MARKETING_AI_ENV}"

echo
echo "Ready. Start the app:  local/floci/run.sh   ->  http://localhost:${FLOCI_APP_PORT:-8002}"
