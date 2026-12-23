#!/bin/sh
set -eu

quote_arg() {
    case "$1" in
        ""|*[!A-Za-z0-9_./:=,@+-]*)
            escaped="$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
            printf "'%s'" "$escaped"
            ;;
        *)
            printf '%s' "$1"
            ;;
    esac
}

build_cmd_string() {
    cmd=""
    for arg in "$@"; do
        quoted="$(quote_arg "$arg")"
        if [ -z "$cmd" ]; then
            cmd="$quoted"
        else
            cmd="${cmd} ${quoted}"
        fi
    done
    printf '%s' "$cmd"
}

run_app() {
    if [ "$#" -gt 0 ]; then
        exec "$@"
    fi
    exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT_VALUE" --proxy-headers --forwarded-allow-ips '*'
}

# Resolve database path: explicit DB_PATH wins, then sqlite:/// DATABASE_URL, then default.
RESOLVED_DB_PATH="${DB_PATH:-}"
if [ -z "$RESOLVED_DB_PATH" ] && [ -n "${DATABASE_URL:-}" ]; then
    case "$DATABASE_URL" in
        sqlite:///*)
            RESOLVED_DB_PATH="${DATABASE_URL#sqlite:///}"
            ;;
    esac
fi
if [ -z "$RESOLVED_DB_PATH" ]; then
    RESOLVED_DB_PATH="storage/chatbot.db"
fi
RESOLVED_DB_PATH="${RESOLVED_DB_PATH#./}"
case "$RESOLVED_DB_PATH" in
    /*) ;;
    *) RESOLVED_DB_PATH="/app/${RESOLVED_DB_PATH}" ;;
esac
mkdir -p "$(dirname "$RESOLVED_DB_PATH")"

# Resolve Cloudflare R2 endpoint from R2_ACCOUNT_ID if LITESTREAM_ENDPOINT is unset.
if [ -z "${LITESTREAM_ENDPOINT:-}" ] && [ -n "${R2_ACCOUNT_ID:-}" ]; then
    LITESTREAM_ENDPOINT="https://${R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
fi

# Normalize LITESTREAM_ENABLED (default: auto).
RAW_ENABLED="${LITESTREAM_ENABLED:-auto}"
NORMALIZED_ENABLED="$(printf '%s' "$RAW_ENABLED" | tr '[:upper:]' '[:lower:]')"
case "$NORMALIZED_ENABLED" in
    true|1|yes|on)
        LITESTREAM_MODE="true"
        ;;
    false|0|no|off)
        LITESTREAM_MODE="false"
        ;;
    auto|"")
        LITESTREAM_MODE="auto"
        ;;
    *)
        echo "ERROR: Invalid LITESTREAM_ENABLED value '${RAW_ENABLED}'. Expected one of: auto, true, false." >&2
        exit 1
        ;;
esac

# Validate required Litestream env vars (never print secret values).
MISSING_VARS=""
if [ -z "${LITESTREAM_BUCKET:-}" ]; then
    MISSING_VARS="${MISSING_VARS} LITESTREAM_BUCKET"
fi
if [ -z "${LITESTREAM_ENDPOINT:-}" ]; then
    MISSING_VARS="${MISSING_VARS} LITESTREAM_ENDPOINT"
fi
if [ -z "${LITESTREAM_ACCESS_KEY_ID:-}" ]; then
    MISSING_VARS="${MISSING_VARS} LITESTREAM_ACCESS_KEY_ID"
fi
if [ -z "${LITESTREAM_SECRET_ACCESS_KEY:-}" ]; then
    MISSING_VARS="${MISSING_VARS} LITESTREAM_SECRET_ACCESS_KEY"
fi
MISSING_VARS="${MISSING_VARS# }"

PORT_VALUE="${PORT:-8000}"

if [ "$LITESTREAM_MODE" = "false" ]; then
    echo "INFO: Litestream disabled (LITESTREAM_ENABLED=${RAW_ENABLED}). Running with local SQLite at ${RESOLVED_DB_PATH}."
    export LITESTREAM_ACTIVE=false
    run_app "$@"
fi

if [ -n "$MISSING_VARS" ]; then
    if [ "$LITESTREAM_MODE" = "true" ]; then
        echo "ERROR: LITESTREAM_ENABLED is enabled, but required environment variables are missing: ${MISSING_VARS}" >&2
        exit 1
    fi
    echo "INFO: Litestream inactive (missing: ${MISSING_VARS}). Running with local/ephemeral SQLite at ${RESOLVED_DB_PATH}."
    export LITESTREAM_ACTIVE=false
    run_app "$@"
fi

export LITESTREAM_DB_PATH="$RESOLVED_DB_PATH"
export LITESTREAM_PATH="${LITESTREAM_PATH:-chatbot.db}"
export LITESTREAM_REGION="${LITESTREAM_REGION:-auto}"
export LITESTREAM_SYNC_INTERVAL="${LITESTREAM_SYNC_INTERVAL:-1s}"
export LITESTREAM_ENDPOINT

if [ "$#" -gt 0 ]; then
    APP_CMD="$(build_cmd_string "$@")"
else
    APP_CMD="uvicorn app.main:app --host 0.0.0.0 --port ${PORT_VALUE} --proxy-headers --forwarded-allow-ips '*'"
fi

echo "INFO: Restoring SQLite database from Litestream replica if not present locally (${LITESTREAM_DB_PATH})."
litestream restore -config /etc/litestream.yml -if-db-not-exists -if-replica-exists "$LITESTREAM_DB_PATH"

export LITESTREAM_ACTIVE=true
echo "INFO: Starting application under Litestream replication (PID 1)."
exec litestream replicate -config /etc/litestream.yml -exec "$APP_CMD"
