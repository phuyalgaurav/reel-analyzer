# Reel Analyzer

Turn a short video into a transcript, five descriptive tags and a vector for similarity search. PostgreSQL keeps the words and source metadata. Qdrant indexes the combination of visual features from the frames and tags derived from speech.

## How a clip becomes searchable

The [Go ingestor](go_scraper/main.go) downloads a batch into staging and moves complete MP4s into the incoming queue. A [Python worker](analyzer/mac_worker.py) on Apple silicon claims each file and runs three models locally.

| Model | Input | Output |
| --- | --- | --- |
| Whisper | Audio track | Transcript, with a fallback for no spoken dialogue |
| Gemma | Transcript | Five normalized keywords describing tone and style |
| CLIP | Three sampled frames and the keywords | A single vector, 512 dimensions with the default model |

The filename stem is the record ID. Processing `sample.mp4` again updates the same PostgreSQL row and Qdrant point. Use distinct filenames for distinct clips. The worker writes to the two stores separately, so check both after an interruption.

## Index one local MP4

Use an Apple silicon Mac with Python 3.13, uv, FFmpeg and Docker Compose. The first run downloads model weights. Start with a copy of a clip you own. The worker removes successfully processed files by default, so the example enables archiving.

From the repository root, with your clip saved as `sample.mp4`, run the following in one shell.

```sh
uv sync
export BUFFER_DIR="$PWD/buffer"
export ARCHIVE_PROCESSED_FILES=true
mkdir -p "$BUFFER_DIR/incoming"
docker compose up -d postgres qdrant
cp sample.mp4 "$BUFFER_DIR/sample.tmp"
mv "$BUFFER_DIR/sample.tmp" "$BUFFER_DIR/incoming/sample.mp4"
uv run python analyzer/mac_worker.py
```

Wait for `Stored id=sample`. In another terminal, inspect the transcript and check the default vector collection.

```sh
docker compose exec postgres psql -U admin -d reels_db \
  -c "SELECT id, vibe, left(transcript, 160) FROM reels WHERE id = 'sample'"
curl -fsS http://localhost:6333/collections/meme_trends
```

Use Ctrl+C to stop the worker and `docker compose stop` to stop the databases. Look in `buffer/failed` if a clip fails. The [configuration template](.env.example) lists model names, connection settings and queue options. Export overrides in the worker shell too.

## Batch ingestion

Create `urls.csv` in the repository root with columns `id,url,timestamp`. Use a unique ID, an authorized video URL and an RFC 3339 timestamp per row. With the worker running, open another terminal at the repository root.

```sh
export BUFFER_DIR="$PWD/buffer"
docker compose run --rm go_scraper
```

The ingestor writes a JSON file alongside each video to preserve the URL and timestamp. A local MP4 can omit that file. If present, its ID must match the filename stem.

## Tests

```sh
python3 -m unittest discover -s tests
(cd go_scraper && go test ./...)
```

These exercise [worker helpers](tests/test_mac_worker.py) and [ingestion](go_scraper/main_test.go). The local MP4 walkthrough exercises the models and both databases.
