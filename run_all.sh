#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

BUFFER_DIR="${BUFFER_DIR:-/Volumes/RAMDisk}"
INCOMING_DIR_NAME="${INCOMING_DIR_NAME:-incoming}"
PROCESSING_DIR_NAME="${PROCESSING_DIR_NAME:-processing}"
POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-1}"

INCOMING_DIR="$BUFFER_DIR/$INCOMING_DIR_NAME"
PROCESSING_DIR="$BUFFER_DIR/$PROCESSING_DIR_NAME"
STAGING_DIR="$BUFFER_DIR/.staging"

WORKER_PID=""
STOP_REQUESTED="false"

require_command() {
  local command_name="$1"
  if ! command -v "$command_name" >/dev/null 2>&1; then
    echo "Missing required command: $command_name" >&2
    exit 1
  fi
}

count_videos() {
  local directory="$1"

  if [[ ! -d "$directory" ]]; then
    echo "0"
    return
  fi

  find "$directory" -maxdepth 1 -type f -name '*.mp4' | wc -l | tr -d ' '
}

stop_worker() {
  if [[ -n "$WORKER_PID" ]] && kill -0 "$WORKER_PID" 2>/dev/null; then
    echo "Stopping worker..."
    kill -INT "$WORKER_PID" 2>/dev/null || true
    wait "$WORKER_PID" || true
  fi
  WORKER_PID=""
}

cleanup() {
  local exit_code=$?
  stop_worker

  if [[ $exit_code -ne 0 ]]; then
    echo "run_all.sh exited with status $exit_code" >&2
  fi
}

handle_signal() {
  STOP_REQUESTED="true"
  stop_worker
  exit 130
}

trap cleanup EXIT
trap handle_signal INT TERM

require_command "docker"
require_command "uv"

mkdir -p "$BUFFER_DIR"

echo "Syncing Python environment with uv..."
uv sync

echo "Starting PostgreSQL and Qdrant..."
docker compose up -d postgres qdrant

echo "Starting Mac worker..."
uv run reel-worker &
WORKER_PID=$!

echo "Running ingestor batch..."
docker compose run --rm --build go_scraper

echo "Waiting for the queue to drain..."
while [[ "$STOP_REQUESTED" != "true" ]]; do
  incoming_count="$(count_videos "$INCOMING_DIR")"
  processing_count="$(count_videos "$PROCESSING_DIR")"
  staging_count="$(count_videos "$STAGING_DIR")"
  total_count=$((incoming_count + processing_count + staging_count))

  if [[ "$total_count" -eq 0 ]]; then
    break
  fi

  echo "Queue status: incoming=$incoming_count processing=$processing_count staging=$staging_count"
  sleep "$POLL_INTERVAL_SECONDS"
done

echo "Batch finished."
