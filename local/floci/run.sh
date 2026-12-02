#!/usr/bin/env bash
# Serve Campaign Manager.ai with every setting read from Floci, as a deployed task would.
# Run local/floci/up.sh first.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${HERE}/../.."
# shellcheck source=env.sh
source "${HERE}/env.sh"
exec .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port "${FLOCI_APP_PORT:-8002}" "$@"
