# Reel Analyzer

`reel-analyzer` is a hybrid ingestion and analysis pipeline for short-form video reels.

It is designed for a Mac-hosted ML worker and containerized support services:

- the Go ingestor downloads source videos from `urls.csv`
- the Python worker watches a shared buffer
- Whisper transcribes speech
- a small Gemma model generates 5 normalized vibe keywords
- CLIP combines the vibe text and sampled frames into a single embedding
- PostgreSQL stores structured metadata
- Qdrant stores the vector for similarity search

## Production-Ready Changes

This repo started as a prototype. The current version adds the operational pieces the prototype was missing:

- environment-driven configuration instead of hard-coded hosts and paths
- atomic ingest flow using `.staging -> incoming` moves
- safe worker lifecycle with `incoming`, `processing`, `processed`, and `failed` directories
- non-destructive Qdrant startup that preserves existing collections
- idempotent PostgreSQL upserts with timestamps and source filename tracking
- structured logging and graceful shutdown handling
- valid Docker Compose wiring
- a real Go module plus basic Python and Go tests

## Architecture

```text
urls.csv
  -> go_scraper
  -> BUFFER_DIR/.staging/*.mp4 + *.mp4.json
  -> BUFFER_DIR/incoming/*.mp4
  -> mac_worker.py
  -> BUFFER_DIR/processing/*.mp4
  -> PostgreSQL (text metadata)
  -> Qdrant (vector embeddings)
  -> BUFFER_DIR/processed or delete on success
  -> BUFFER_DIR/failed on error
```

## Repository Layout

- [mac_worker.py](/Users/gauravphuyal/Dev/reel-analyzer/mac_worker.py): Mac-hosted analysis worker
- [go_scraper/main.go](/Users/gauravphuyal/Dev/reel-analyzer/go_scraper/main.go): batch ingestor that downloads videos into the shared buffer
- [go_scraper/Dockerfile](/Users/gauravphuyal/Dev/reel-analyzer/go_scraper/Dockerfile): container image for the ingestor
- [docker-compose.yml](/Users/gauravphuyal/Dev/reel-analyzer/docker-compose.yml): Postgres, Qdrant, and ingestor runtime
- [pyproject.toml](/Users/gauravphuyal/Dev/reel-analyzer/pyproject.toml): Python project metadata and worker entrypoint
- [requirements.txt](/Users/gauravphuyal/Dev/reel-analyzer/requirements.txt): pip-friendly dependency list
- [tests/test_mac_worker.py](/Users/gauravphuyal/Dev/reel-analyzer/tests/test_mac_worker.py): lightweight worker helper tests
- [go_scraper/main_test.go](/Users/gauravphuyal/Dev/reel-analyzer/go_scraper/main_test.go): ingestor tests
- [urls.csv](/Users/gauravphuyal/Dev/reel-analyzer/urls.csv): ingest manifest
- [.env.example](/Users/gauravphuyal/Dev/reel-analyzer/.env.example): runtime configuration template

## Runtime Model

### Why the worker stays on the Mac

The worker uses MLX models, which are intended for Apple Silicon. That is why the analysis service is not containerized with the rest of the stack.

### File lifecycle

The ingestor never writes directly into the worker queue.

1. `go_scraper` downloads into `BUFFER_DIR/.staging`.
2. It writes a JSON sidecar containing `id`, `url`, and `timestamp`.
3. On success it moves metadata first, then atomically renames the video into `BUFFER_DIR/incoming`.
4. The worker claims the file by moving it into `BUFFER_DIR/processing`.
5. The worker carries the matching sidecar along with the video.
6. On success the worker either deletes the file or archives it to `BUFFER_DIR/processed`.
7. On failure the worker moves the file to `BUFFER_DIR/failed`.

This avoids partially downloaded files being processed.

## Data Model

### PostgreSQL

The worker ensures a `reels` table exists and upserts records by reel ID.

```sql
CREATE TABLE reels (
    id TEXT PRIMARY KEY,
    transcript TEXT,
    vibe TEXT,
    source_filename TEXT,
    source_url TEXT,
    source_timestamp TIMESTAMPTZ,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### Qdrant

The worker ensures a collection exists with:

- collection name: `meme_trends` by default
- vector size: `512`
- distance: `cosine`

Each point stores:

- a stable numeric ID derived from the reel ID
- the 512-d CLIP-based embedding
- payload fields:
  - `id`
  - `transcript`
  - `vibe`
  - `source_filename`
  - `source_url`
  - `source_timestamp`

## Configuration

Copy [.env.example](/Users/gauravphuyal/Dev/reel-analyzer/.env.example) to `.env` and adjust values as needed.

Key settings:

- `BUFFER_DIR`: shared directory between the Go ingestor and Mac worker
- `POSTGRES_*`: Postgres connection settings
- `QDRANT_*`: Qdrant connection settings
- `ARCHIVE_PROCESSED_FILES`: keep successful source videos instead of deleting them
- `RUN_ONCE`: process the current queue and exit
- `WHISPER_MODEL`, `LLM_MODEL`, `CLIP_MODEL`: model overrides

If you do not want to use a RAM disk during development, point `BUFFER_DIR` to any normal directory.

## Input Format

`urls.csv` must contain three columns:

```csv
id,url,timestamp
reel_001,https://example.com/reel-1,2026-04-14T10:00:00Z
reel_002,https://example.com/reel-2,2026-04-14T11:30:00Z
```

Use RFC3339 timestamps when possible, for example `2026-04-14T10:00:00Z`.
The ingestor also accepts a few common timestamp shapes and normalizes them before storage.
The `id` value is sanitized for filesystem safety.

## Running the Stack

### One command

From the repo root:

```bash
./run_all.sh
```

That command:

- runs `uv sync`
- starts PostgreSQL and Qdrant
- starts the Mac worker
- runs the ingestor batch once
- waits for the queue to drain
- stops the worker

The Docker services stay up after the batch completes.

### 1. Start infrastructure

```bash
docker compose up -d postgres qdrant
```

### 2. Install Python dependencies on the Mac

With `uv`:

```bash
uv sync
```

With `pip`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Start the worker

With `uv`:

```bash
uv run reel-worker
```

Or directly:

```bash
python3 mac_worker.py
```

### 4. Run a batch ingest

```bash
docker compose run --rm go_scraper
```

## Operational Behavior

### Worker

- retries startup connections to Postgres and Qdrant
- creates missing buffer directories automatically
- waits for files to settle before claiming them
- normalizes vibe output to exactly 5 comma-separated keywords
- preserves failed source files for inspection
- shuts down gracefully on `SIGINT` and `SIGTERM`

### Ingestor

- validates CSV rows, timestamps, and URLs before downloading
- downloads to staging first, then moves complete files into the worker queue
- writes a sidecar metadata file so `id`, `url`, and `timestamp` make it all the way into storage
- exits non-zero if any download fails
- does not loop forever or redownload on container restart

## Verification

The current repo passes these checks:

```bash
python3 -m py_compile mac_worker.py tests/test_mac_worker.py
python3 -m unittest discover -s tests
cd go_scraper && go test ./...
docker compose config
```

## Notes

- This is still a Mac-oriented deployment because of MLX.
- Qdrant is now preserved across worker restarts; it is no longer recreated on boot.
- The worker polls the queue rather than using filesystem events. That is acceptable here because downloads arrive atomically and the queue is directory-based.

## Short Summary

This project now behaves like a real operator-friendly batch pipeline: the ingestor atomically queues videos, the Mac worker processes them safely, successes are durable, failures are quarantined, and the metadata and embeddings are stored in systems built for search.
