#!/usr/bin/env bash
# Setup script for direct VPS deployment (Python venv + dependencies + .env).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if command -v uv >/dev/null 2>&1; then
    echo "[setup_vps] Using uv to create .venv and install production dependencies..."
    if [ ! -d ".venv" ]; then
        uv venv .venv
    fi
    uv sync --no-dev
else
    PYTHON_BIN="${PYTHON_BIN:-python3}"
    if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
        echo "[setup_vps] Error: '$PYTHON_BIN' not found. Install Python 3.12+ or uv." >&2
        exit 1
    fi
    echo "[setup_vps] Using $PYTHON_BIN to create .venv and install dependencies..."
    if [ ! -d ".venv" ]; then
        "$PYTHON_BIN" -m venv .venv
    fi
    .venv/bin/python -m pip install --no-cache-dir --upgrade pip
    .venv/bin/pip install --no-cache-dir -e .
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
    cp .env.example .env
    echo "[setup_vps] Created .env from .env.example. Update API keys and secrets in .env before starting."
elif [ -f ".env" ]; then
    echo "[setup_vps] Existing .env preserved."
fi

mkdir -p storage data

echo "[setup_vps] Setup complete."
echo "Next steps:"
echo "  1. Edit .env (set GROQ_API_KEY / LLM keys, EMBEDDING_PROVIDER + API key for Hybrid RAG, APP_API_KEYS, VISITOR_SESSION_SECRET)."
echo "  2. Launch the single-worker server: ./scripts/run_vps.sh"
