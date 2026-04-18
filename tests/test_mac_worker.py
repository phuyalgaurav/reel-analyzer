import tempfile
import unittest
from pathlib import Path

from analyzer.mac_worker import (
    load_source_metadata,
    metadata_path_for_video,
    normalize_keywords,
    stable_numeric_id,
    unique_path,
)


class MacWorkerHelperTests(unittest.TestCase):
    def test_normalize_keywords_falls_back_to_exactly_five_items(self):
        result = normalize_keywords("POV, reaction content")
        self.assertEqual(
            result,
            "pov, reaction content, unknown, meme, short-form",
        )

    def test_stable_numeric_id_is_deterministic(self):
        self.assertEqual(
            stable_numeric_id("demo-reel"),
            stable_numeric_id("demo-reel"),
        )
        self.assertNotEqual(
            stable_numeric_id("demo-reel"),
            stable_numeric_id("other-reel"),
        )

    def test_unique_path_adds_suffix_when_target_exists(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sample.mp4"
            path.write_text("existing file", encoding="utf-8")

            next_path = unique_path(path)

            self.assertNotEqual(next_path, path)
            self.assertEqual(next_path.suffix, ".mp4")
            self.assertTrue(next_path.name.startswith("sample-"))

    def test_load_source_metadata_reads_sidecar_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            video_path = Path(temp_dir) / "sample.mp4"
            video_path.write_text("placeholder", encoding="utf-8")
            sidecar_path = metadata_path_for_video(video_path)
            sidecar_path.write_text(
                '{"id":"sample","url":"https://example.com/reel","timestamp":"2026-04-14T10:00:00Z"}',
                encoding="utf-8",
            )

            metadata = load_source_metadata(video_path)

            self.assertEqual(metadata.id, "sample")
            self.assertEqual(metadata.source_url, "https://example.com/reel")
            self.assertEqual(metadata.source_timestamp, "2026-04-14T10:00:00Z")


if __name__ == "__main__":
    unittest.main()
