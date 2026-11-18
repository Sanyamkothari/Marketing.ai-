#!/usr/bin/env bash
# Start Marketing AI and expose it publicly via Cloudflare Tunnel for manager testing.
# Includes Mac sleep prevention (caffeinate) and automatic cleanup on Ctrl+C.
set -e

# Change to project root directory
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

# Check virtual environment
if [ ! -f ".venv/bin/uvicorn" ]; then
    echo "Error: .venv/bin/uvicorn not found. Please run 'make setup' first."
    exit 1
fi

PORT="${PORT:-8000}"

echo "=========================================================="
echo "    Starting Marketing AI on Cloudflare Tunnel"
echo "=========================================================="

# Prevent Mac from sleeping while this script is running
CAFFEINATE_PID=""
if command -v caffeinate >/dev/null 2>&1; then
    caffeinate -dims -w $$ &
    CAFFEINATE_PID=$!
fi

UVICORN_PID=""
CF_PID=""

# Cleanup on exit
cleanup() {
    echo ""
    echo "Stopping server and Cloudflare tunnel..."
    if [ -n "${CF_PID}" ]; then
        kill "${CF_PID}" 2>/dev/null || true
    fi
    if [ -n "${UVICORN_PID}" ]; then
        kill "${UVICORN_PID}" 2>/dev/null || true
    fi
    if [ -n "${CAFFEINATE_PID}" ]; then
        kill "${CAFFEINATE_PID}" 2>/dev/null || true
    fi
    echo "All services stopped cleanly."
    exit 0
}
trap cleanup SIGINT SIGTERM EXIT

# Start FastAPI application
echo "-> Starting Marketing AI server on port ${PORT}..."
MARKETING_AI_UI_LAYOUT=campaigns \
.venv/bin/uvicorn api.main:app --port "${PORT}" --host 127.0.0.1 > /tmp/marketing_ai_server.log 2>&1 &
UVICORN_PID=$!

# Wait for server to be ready
echo -n "-> Initializing machine learning engine & API..."
READY=0
for i in {1..35}; do
    if curl -s "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
        READY=1
        break
    fi
    echo -n "."
    sleep 1
done

if [ "$READY" -ne 1 ]; then
    echo ""
    echo "Error: Server failed to start within 35 seconds. Recent logs:"
    cat /tmp/marketing_ai_server.log
    exit 1
fi
echo " Ready!"

# Start Cloudflare tunnel
echo -n "-> Launching Cloudflare secure tunnel..."
rm -f /tmp/cloudflared.log
cloudflared tunnel --url "http://127.0.0.1:${PORT}" > /tmp/cloudflared.log 2>&1 &
CF_PID=$!

CF_URL=""
for i in {1..25}; do
    CF_URL=$(grep -o 'https://[a-zA-Z0-9-]*\.trycloudflare\.com' /tmp/cloudflared.log | head -n 1 || true)
    if [ -n "${CF_URL}" ]; then
        break
    fi
    echo -n "."
    sleep 1
done

if [ -z "${CF_URL}" ]; then
    echo ""
    echo "Error: Failed to retrieve Cloudflare tunnel URL. Tunnel logs:"
    cat /tmp/cloudflared.log
    exit 1
fi
echo " Connected!"

echo ""
echo "=========================================================="
echo "          MARKETING AI PUBLIC DEMO IS LIVE!               "
echo "=========================================================="
echo ""
echo "  URL to share with your manager (NO password required):"
echo "  👉  ${CF_URL}"
echo ""
echo "  Benefits of Cloudflare Tunnel:"
echo "  ✓ Direct 1-click access (no IP verification or warning page)"
echo "  ✓ High timeout limits (no 502 Bad Gateway on AI generation)"
echo "  ✓ Mac caffeinate is ACTIVE (will not sleep)"
echo ""
echo "  Local server:  http://localhost:${PORT}"
echo "  Server logs:   /tmp/marketing_ai_server.log"
echo "  Tunnel logs:   /tmp/cloudflared.log"
echo ""
echo "  Press Ctrl + C anytime in this terminal to stop."
echo "=========================================================="
echo ""

wait "${CF_PID}"
