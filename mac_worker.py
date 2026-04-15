from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_KEYWORDS = ["unknown", "meme", "short-form", "video", "trend"]
KEYWORD_SPLIT_RE = re.compile(r"[,;\n]+")
KEYWORD_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9 _/-]+")
WHITESPACE_RE = re.compile(r"\s+")


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    return float(raw)


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    buffer_dir: Path
    incoming_dir: Path
    processing_dir: Path
    processed_dir: Path
    failed_dir: Path
    archive_processed_files: bool
    poll_interval_seconds: float
    file_settle_seconds: float
    startup_timeout_seconds: float
    startup_retry_interval_seconds: float
    run_once: bool
    log_level: str
    pg_host: str
    pg_port: int
    pg_database: str
    pg_user: str
    pg_password: str
    pg_connect_timeout_seconds: int
    qdrant_host: str
    qdrant_port: int
    qdrant_collection: str
    qdrant_vector_size: int
    whisper_model: str
    llm_model: str
    clip_model: str

    @classmethod
    def from_env(cls) -> "Settings":
        buffer_dir = Path(os.getenv("BUFFER_DIR", "/Volumes/RAMDisk")).expanduser()
        incoming_dir = buffer_dir / os.getenv("INCOMING_DIR_NAME", "incoming")
        processing_dir = buffer_dir / os.getenv("PROCESSING_DIR_NAME", "processing")
        processed_dir = buffer_dir / os.getenv("PROCESSED_DIR_NAME", "processed")
        failed_dir = buffer_dir / os.getenv("FAILED_DIR_NAME", "failed")

        return cls(
            buffer_dir=buffer_dir,
            incoming_dir=incoming_dir,
            processing_dir=processing_dir,
            processed_dir=processed_dir,
            failed_dir=failed_dir,
            archive_processed_files=env_bool("ARCHIVE_PROCESSED_FILES", False),
            poll_interval_seconds=env_float("POLL_INTERVAL_SECONDS", 1.0),
            file_settle_seconds=env_float("FILE_SETTLE_SECONDS", 2.0),
            startup_timeout_seconds=env_float("STARTUP_TIMEOUT_SECONDS", 60.0),
            startup_retry_interval_seconds=env_float(
                "STARTUP_RETRY_INTERVAL_SECONDS",
                2.0,
            ),
            run_once=env_bool("RUN_ONCE", False),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            pg_host=os.getenv("POSTGRES_HOST", "localhost"),
            pg_port=env_int("POSTGRES_PORT", 5432),
            pg_database=os.getenv("POSTGRES_DB", "reels_db"),
            pg_user=os.getenv("POSTGRES_USER", "admin"),
            pg_password=os.getenv("POSTGRES_PASSWORD", "supersecretpassword"),
            pg_connect_timeout_seconds=env_int("POSTGRES_CONNECT_TIMEOUT", 5),
            qdrant_host=os.getenv("QDRANT_HOST", "localhost"),
            qdrant_port=env_int("QDRANT_PORT", 6333),
            qdrant_collection=os.getenv("QDRANT_COLLECTION", "meme_trends"),
            qdrant_vector_size=env_int("QDRANT_VECTOR_SIZE", 512),
            whisper_model=os.getenv(
                "WHISPER_MODEL",
                "mlx-community/whisper-large-v3-turbo-asr-4bit",
            ),
            llm_model=os.getenv(
                "LLM_MODEL",
                "mlx-community/gemma-3-1b-it-abliterated-4bit",
            ),
            clip_model=os.getenv("CLIP_MODEL", "openai/clip-vit-base-patch32"),
        )


@dataclass(frozen=True)
class SourceMetadata:
    id: str | None = None
    source_url: str | None = None
    source_timestamp: str | None = None


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def stable_numeric_id(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12], 16)


def clean_vibe_text(text: str) -> str:
    text = text.replace("*", "").replace('"', "").replace("'", "")
    return WHITESPACE_RE.sub(" ", text.strip())


def normalize_keywords(text: str) -> str:
    candidates: list[str] = []
    for raw_part in KEYWORD_SPLIT_RE.split(clean_vibe_text(text)):
        candidate = KEYWORD_SANITIZE_RE.sub("", raw_part).strip(" _/-").lower()
        if candidate and candidate not in candidates:
            candidates.append(candidate[:32])
        if len(candidates) == 5:
            break

    for fallback in DEFAULT_KEYWORDS:
        if len(candidates) == 5:
            break
        if fallback not in candidates:
            candidates.append(fallback)

    return ", ".join(candidates[:5])


def ensure_directories(settings: Settings) -> None:
    for directory in (
        settings.buffer_dir,
        settings.incoming_dir,
        settings.processing_dir,
        settings.processed_dir,
        settings.failed_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.stem}-{timestamp}{path.suffix}")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{timestamp}-{counter}{path.suffix}")
        counter += 1
    return candidate


def metadata_path_for_video(video_path: Path) -> Path:
    return video_path.with_name(f"{video_path.name}.json")


def load_source_metadata(video_path: Path) -> SourceMetadata:
    metadata_path = metadata_path_for_video(video_path)
    if not metadata_path.exists():
        return SourceMetadata()

    with metadata_path.open("r", encoding="utf-8") as metadata_file:
        raw_metadata = json.load(metadata_file)

    raw_id = str(raw_metadata.get("id", "") or "").strip() or None
    raw_url = str(raw_metadata.get("url", "") or "").strip() or None
    raw_timestamp = str(raw_metadata.get("timestamp", "") or "").strip() or None

    return SourceMetadata(
        id=raw_id,
        source_url=raw_url,
        source_timestamp=raw_timestamp,
    )


def move_metadata_if_exists(source_video_path: Path, target_video_path: Path) -> None:
    source_metadata_path = metadata_path_for_video(source_video_path)
    if not source_metadata_path.exists():
        return

    target_metadata_path = metadata_path_for_video(target_video_path)
    os.replace(source_metadata_path, target_metadata_path)


def delete_metadata_if_exists(video_path: Path) -> None:
    metadata_path_for_video(video_path).unlink(missing_ok=True)


def make_prompt(transcript: str) -> str:
    return f"""
You are analyzing short-form social media video content.

Task:
Read the transcript and return EXACTLY 5 short comma-separated keywords that describe the meme vibe, tone, or trend style.

Rules:
- Only output the keywords
- No sentence
- No intro
- No explanation
- Keep keywords short and viral-style when possible

Transcript:
{transcript}
""".strip()


def black_frame():
    from PIL import Image

    return Image.new("RGB", (224, 224), color="black")


def extract_frames(file_path: Path, num_frames: int = 3):
    import av

    frames = []
    container = av.open(str(file_path))

    try:
        if not container.streams.video:
            return [black_frame()]

        decoded_frames = list(container.decode(video=0))
        if not decoded_frames:
            return [black_frame()]

        total_frames = len(decoded_frames)
        if total_frames <= num_frames:
            for frame in decoded_frames:
                frames.append(frame.to_image().convert("RGB"))
        else:
            indices = [
                int(position * (total_frames - 1) / (num_frames - 1))
                for position in range(num_frames)
            ]
            for index in sorted(set(indices)):
                frames.append(decoded_frames[index].to_image().convert("RGB"))

        return frames if frames else [black_frame()]
    finally:
        container.close()


class ReelModels:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.logger = logging.getLogger("reel.models")

        import mlx_whisper
        import torch
        from mlx_lm import generate, load
        from transformers import CLIPModel, CLIPProcessor

        self.logger.info("Loading ML models")
        self.mlx_whisper = mlx_whisper
        self.generate = generate
        self.llm_model, self.llm_tokenizer = load(settings.llm_model)
        self.device = "mps" if torch.backends.mps.is_available() else "cpu"
        self.torch = torch
        self.torch_dtype = torch.float16 if self.device == "mps" else torch.float32

        self.clip_model = CLIPModel.from_pretrained(
            settings.clip_model,
            torch_dtype=self.torch_dtype,
        ).to(self.device)
        self.clip_model.eval()
        self.clip_processor = CLIPProcessor.from_pretrained(settings.clip_model)
        self.logger.info("ML models loaded on device=%s", self.device)

    def transcribe(self, file_path: Path) -> str:
        whisper_result = self.mlx_whisper.transcribe(
            str(file_path),
            path_or_hf_repo=self.settings.whisper_model,
        )
        transcript = clean_vibe_text(whisper_result.get("text", ""))
        return transcript or "no spoken dialogue"

    def summarize_vibe(self, transcript: str) -> str:
        vibe_summary = self.generate(
            self.llm_model,
            self.llm_tokenizer,
            prompt=make_prompt(transcript),
            max_tokens=24,
            temp=0.2,
        ).strip()
        return normalize_keywords(vibe_summary)

    def embed(self, frames, text_vibe: str) -> list[float]:
        inputs = self.clip_processor(
            text=[text_vibe],
            images=frames,
            return_tensors="pt",
            padding=True,
        )

        pixel_values = inputs["pixel_values"].to(
            device=self.device,
            dtype=self.torch_dtype,
        )
        input_ids = inputs["input_ids"].to(self.device)
        attention_mask = inputs["attention_mask"].to(self.device)

        with self.torch.no_grad():
            outputs = self.clip_model(
                pixel_values=pixel_values,
                input_ids=input_ids,
                attention_mask=attention_mask,
            )

        image_embeds = outputs.image_embeds.mean(dim=0)
        text_embeds = outputs.text_embeds[0]
        master_vector = (image_embeds + text_embeds) / 2.0
        norm = master_vector.norm(p=2, dim=-1, keepdim=True)
        if norm.item() == 0:
            return [0.0] * self.settings.qdrant_vector_size

        normalized = master_vector / norm
        return normalized.detach().float().cpu().tolist()


class ReelAnalyzerService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.logger = logging.getLogger("reel.worker")
        self.stop_requested = False
        self.pg_conn = None
        self.qdrant = None
        self.models: ReelModels | None = None

    def request_stop(self, signum: int | None = None, _frame: Any = None) -> None:
        if signum is not None:
            self.logger.info("Received signal %s, stopping after current file", signum)
        self.stop_requested = True

    def initialize(self) -> None:
        ensure_directories(self.settings)
        self.pg_conn = self._retry_until_ready(
            "postgres",
            self._connect_postgres,
        )
        self._ensure_postgres_schema()
        self.qdrant = self._retry_until_ready(
            "qdrant",
            self._connect_qdrant,
        )
        self._ensure_qdrant_collection()
        self.models = ReelModels(self.settings)

    def _retry_until_ready(self, name: str, operation):
        deadline = time.monotonic() + self.settings.startup_timeout_seconds
        attempt = 1

        while True:
            try:
                resource = operation()
                self.logger.info("%s is ready", name)
                return resource
            except Exception as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"{name} was not ready before timeout") from exc

                self.logger.warning(
                    "%s init attempt %d failed: %s; retrying in %.1fs",
                    name,
                    attempt,
                    exc,
                    self.settings.startup_retry_interval_seconds,
                )
                attempt += 1
                time.sleep(self.settings.startup_retry_interval_seconds)

    def _connect_postgres(self):
        import psycopg2

        return psycopg2.connect(
            dbname=self.settings.pg_database,
            user=self.settings.pg_user,
            password=self.settings.pg_password,
            host=self.settings.pg_host,
            port=self.settings.pg_port,
            connect_timeout=self.settings.pg_connect_timeout_seconds,
        )

    def _ensure_postgres_schema(self) -> None:
        assert self.pg_conn is not None

        with self.pg_conn.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS reels (
                    id TEXT PRIMARY KEY
                );
                """
            )
            cursor.execute(
                "ALTER TABLE reels ADD COLUMN IF NOT EXISTS transcript TEXT"
            )
            cursor.execute("ALTER TABLE reels ADD COLUMN IF NOT EXISTS vibe TEXT")
            cursor.execute(
                "ALTER TABLE reels ADD COLUMN IF NOT EXISTS source_filename TEXT"
            )
            cursor.execute("ALTER TABLE reels ADD COLUMN IF NOT EXISTS source_url TEXT")
            cursor.execute(
                """
                ALTER TABLE reels
                ADD COLUMN IF NOT EXISTS source_timestamp TIMESTAMPTZ
                """
            )
            cursor.execute(
                """
                ALTER TABLE reels
                ADD COLUMN IF NOT EXISTS processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                """
            )
            cursor.execute(
                """
                ALTER TABLE reels
                ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS reels_processed_at_idx
                ON reels (processed_at DESC)
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS reels_source_timestamp_idx
                ON reels (source_timestamp DESC)
                """
            )

        self.pg_conn.commit()

    def _connect_qdrant(self):
        from qdrant_client import QdrantClient

        client = QdrantClient(self.settings.qdrant_host, port=self.settings.qdrant_port)
        client.get_collections()
        return client

    def _ensure_qdrant_collection(self) -> None:
        from qdrant_client.models import Distance, VectorParams

        assert self.qdrant is not None

        exists_method = getattr(self.qdrant, "collection_exists", None)
        if callable(exists_method):
            exists = exists_method(collection_name=self.settings.qdrant_collection)
        else:
            try:
                self.qdrant.get_collection(self.settings.qdrant_collection)
                exists = True
            except Exception:
                exists = False

        if not exists:
            self.qdrant.create_collection(
                collection_name=self.settings.qdrant_collection,
                vectors_config=VectorParams(
                    size=self.settings.qdrant_vector_size,
                    distance=Distance.COSINE,
                ),
            )
            self.logger.info(
                "Created Qdrant collection=%s",
                self.settings.qdrant_collection,
            )
        else:
            self.logger.info(
                "Using existing Qdrant collection=%s",
                self.settings.qdrant_collection,
            )

    def iter_ready_files(self) -> list[Path]:
        now = time.time()
        files: list[Path] = []
        for path in sorted(self.settings.incoming_dir.glob("*.mp4")):
            try:
                age = now - path.stat().st_mtime
            except FileNotFoundError:
                continue

            if age < self.settings.file_settle_seconds:
                continue
            files.append(path)
        return files

    def claim_file(self, path: Path) -> Path | None:
        target = unique_path(self.settings.processing_dir / path.name)
        try:
            os.replace(path, target)
            return target
        except FileNotFoundError:
            return None
        except OSError as exc:
            self.logger.warning("Could not claim %s: %s", path, exc)
            return None
        finally:
            if target.exists():
                try:
                    move_metadata_if_exists(path, target)
                except OSError as exc:
                    self.logger.warning(
                        "Claimed %s but could not move metadata: %s",
                        target.name,
                        exc,
                    )

    def process_claimed_file(self, file_path: Path) -> None:
        from qdrant_client.models import PointStruct

        assert self.models is not None
        assert self.pg_conn is not None
        assert self.qdrant is not None

        reel_id = file_path.stem
        qdrant_id = stable_numeric_id(reel_id)
        start_time = time.monotonic()
        self.logger.info("Processing id=%s", reel_id)
        source_metadata = load_source_metadata(file_path)
        if source_metadata.id is not None and source_metadata.id != reel_id:
            raise ValueError(
                f"metadata id mismatch for {file_path.name}: "
                f"{source_metadata.id} != {reel_id}"
            )

        transcript = self.models.transcribe(file_path)
        frames = extract_frames(file_path, num_frames=3)
        vibe_summary = self.models.summarize_vibe(transcript)
        master_vector = self.models.embed(frames, vibe_summary)

        with self.pg_conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO reels (
                    id,
                    transcript,
                    vibe,
                    source_filename,
                    source_url,
                    source_timestamp,
                    processed_at,
                    updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, NOW(), NOW())
                ON CONFLICT (id)
                DO UPDATE SET
                    transcript = EXCLUDED.transcript,
                    vibe = EXCLUDED.vibe,
                    source_filename = EXCLUDED.source_filename,
                    source_url = EXCLUDED.source_url,
                    source_timestamp = EXCLUDED.source_timestamp,
                    processed_at = NOW(),
                    updated_at = NOW()
                """,
                (
                    reel_id,
                    transcript,
                    vibe_summary,
                    file_path.name,
                    source_metadata.source_url,
                    source_metadata.source_timestamp,
                ),
            )
            payload = {
                "id": reel_id,
                "transcript": transcript,
                "vibe": vibe_summary,
                "source_filename": file_path.name,
            }
            if source_metadata.source_url is not None:
                payload["source_url"] = source_metadata.source_url
            if source_metadata.source_timestamp is not None:
                payload["source_timestamp"] = source_metadata.source_timestamp
            self.qdrant.upsert(
                collection_name=self.settings.qdrant_collection,
                points=[
                    PointStruct(
                        id=qdrant_id,
                        vector=master_vector,
                        payload=payload,
                    )
                ],
            )

        self.pg_conn.commit()
        elapsed = time.monotonic() - start_time
        self.logger.info(
            "Stored id=%s vibe=%s elapsed=%.2fs",
            reel_id,
            vibe_summary,
            elapsed,
        )

    def finalize_success(self, file_path: Path) -> None:
        if self.settings.archive_processed_files:
            destination = unique_path(self.settings.processed_dir / file_path.name)
            os.replace(file_path, destination)
            try:
                move_metadata_if_exists(file_path, destination)
            except OSError as exc:
                self.logger.warning(
                    "Archived %s but could not move metadata: %s",
                    destination.name,
                    exc,
                )
            self.logger.info("Archived processed file to %s", destination)
            return

        file_path.unlink(missing_ok=True)
        try:
            delete_metadata_if_exists(file_path)
        except OSError as exc:
            self.logger.warning(
                "Deleted %s but could not delete metadata: %s",
                file_path.name,
                exc,
            )
        self.logger.info("Deleted processed file %s", file_path)

    def finalize_failure(self, file_path: Path) -> None:
        destination = unique_path(self.settings.failed_dir / file_path.name)
        if file_path.exists():
            os.replace(file_path, destination)
            try:
                move_metadata_if_exists(file_path, destination)
            except OSError as exc:
                self.logger.warning(
                    "Moved %s to failed but could not move metadata: %s",
                    destination.name,
                    exc,
                )
            self.logger.info("Moved failed file to %s", destination)

    def handle_file(self, incoming_path: Path) -> None:
        claimed_path = self.claim_file(incoming_path)
        if claimed_path is None:
            return

        try:
            self.process_claimed_file(claimed_path)
        except Exception:
            self.logger.exception("Failed to process %s", claimed_path.name)
            if self.pg_conn is not None:
                self.pg_conn.rollback()
            self.finalize_failure(claimed_path)
        else:
            self.finalize_success(claimed_path)

    def run(self) -> None:
        self.logger.info(
            "Pipeline active. Watching incoming_dir=%s",
            self.settings.incoming_dir,
        )

        while not self.stop_requested:
            ready_files = self.iter_ready_files()
            if not ready_files and self.settings.run_once:
                self.logger.info("Run-once mode enabled and queue is empty")
                break

            for file_path in ready_files:
                if self.stop_requested:
                    break
                self.handle_file(file_path)

            if self.settings.run_once and not ready_files:
                break
            if not ready_files:
                time.sleep(self.settings.poll_interval_seconds)

    def close(self) -> None:
        if self.pg_conn is not None:
            self.pg_conn.close()
            self.logger.info("Postgres connection closed")


def main() -> None:
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    service = ReelAnalyzerService(settings)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, service.request_stop)

    try:
        service.initialize()
        service.run()
    finally:
        service.close()


if __name__ == "__main__":
    main()
