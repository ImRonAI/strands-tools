#!/bin/bash
set -e

MODEL_NAME="${DECIDER_MODEL:-StrandsAgents/strands-decider-2B-qwen3.5-v1-2610}"
APP_PORT="${APP_PORT:-7860}"
INTERNAL_PORT="${INTERNAL_PORT:-8001}"

echo "[entrypoint.sh] Booting Strands Decider Gateway..."
echo "[entrypoint.sh] Target Model: $MODEL_NAME"
echo "[entrypoint.sh] Public Gateway Port: $APP_PORT"
echo "[entrypoint.sh] Internal Backend Port: $INTERNAL_PORT"

# Launch upstream strands-decider background daemon if binary is available
if command -v strands-decider >/dev/null 2>&1; then
    echo "[entrypoint.sh] Launching strands-decider daemon on port $INTERNAL_PORT..."
    strands-decider serve "$MODEL_NAME" --device cpu --port "$INTERNAL_PORT" --no-warmup &
    DECIDER_PID=$!
    echo "[entrypoint.sh] strands-decider daemon started (PID: $DECIDER_PID)"
else
    echo "[entrypoint.sh] Note: strands-decider binary not found; running with native embedded gateway engine."
fi

# Run the FastAPI reverse proxy
exec uvicorn server:app --host 0.0.0.0 --port "$APP_PORT"
