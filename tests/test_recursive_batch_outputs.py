"""Regression tests for recursive batch output planning."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

import local_translation as local
import run_batch


class RecursiveBatchOutputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.output = self.root / "out"

    def args(self, *extra):
        return run_batch.build_batch_parser().parse_args([
            str(self.root), "--workspace", str(self.root), "--output-dir", str(self.output),
            "--recursive", "--source", "en", "--language", "en", "--target", "fr", *extra,
        ])

    def subtitle(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        local.write_srt(path, [local.Cue("1", "00:00:01,000 --> 00:00:02,000", text)])

    def test_same_name_and_timestamps_preserve_each_subtitle_bundle_on_rerun(self):
        pairs = [
            ("season-1", "The door is open.", "La porte est ouverte."),
            ("season-2", "The train is late.", "Le train est en retard."),
        ]
        for folder, source, target in pairs:
            self.subtitle(self.root / folder / "episode.en.srt", source)
            self.subtitle(self.output / folder / "episode.fr.srt", target)
        self.subtitle(self.output / "episode.fr.srt", "Previously flattened translation.")

        flags = ("--subtitles-only", "--bilingual", "--ass", "--notes")
        plan = run_batch.run_batch(self.args(*flags, "--dry-run"))
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["total_discovered"], 2)
        self.assertFalse(list(self.output.rglob("*.bilingual.*")))
        with mock.patch("run_batch.translate_srt", side_effect=AssertionError("unexpected translation")):
            for _ in range(2):
                result = run_batch.run_batch(self.args(*flags))
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["succeeded"], 2)
                for item, (folder, source, target) in zip(result["items"], pairs):
                    bundle = self.output / folder
                    self.assertEqual(item["target_srt"], str(bundle / "episode.fr.srt"))
                    self.assertTrue(item["translation"]["reused"])
                    for key, extension in (("bilingual_srt", "srt"), ("bilingual_ass", "ass"), ("bilingual_md", "md")):
                        path = bundle / f"episode.bilingual.{extension}"
                        self.assertEqual(item[key], str(path))
                        content = path.read_text(encoding="utf-8")
                        self.assertIn(source, content)
                        self.assertIn(target, content)
        self.assertEqual(local.parse_srt(self.output / "episode.fr.srt")[0].text, "Previously flattened translation.")

    def test_same_directory_collision_rejected_before_any_write(self):
        self.subtitle(self.root / "episode.en.srt", "Text")
        (self.root / "episode.en.vtt").write_text("WEBVTT\n\n00:01.000 --> 00:02.000\nOther\n", encoding="utf-8")
        for flags in ((), ("--dry-run",)):
            result = run_batch.run_batch(self.args("--subtitles-only", "--continue-on-error", *flags))
            self.assertFalse(result["ok"])
            self.assertIn("Batch output collision", result["error"])
            self.assertIn("episode.fr.srt", result["error"])
            self.assertIn("episode.en.vtt", result["error"])
            self.assertEqual(result["processed"], 0)
            self.assertFalse(self.output.exists())
            self.assertFalse((self.root / ".local_subtitles").exists())

    def test_media_and_subtitle_use_separate_subfolders_in_dry_run(self):
        (self.root / "video").mkdir()
        (self.root / "video" / "episode.mp4").touch()
        self.subtitle(self.root / "subtitles" / "episode.en.srt", "Text")
        result = run_batch.run_batch(self.args("--dry-run", "--bilingual", "--mux", "--burn"))
        self.assertTrue(result["ok"], result)
        media, subtitle = result["items"]
        self.assertEqual(media["muxed_video"], str(self.output / "video" / "episode.subbed.mkv"))
        self.assertEqual(media["burned_video"], str(self.output / "video" / "episode.burned.mp4"))
        self.assertEqual(subtitle["target_srt"], str(self.output / "subtitles" / "episode.fr.srt"))
        self.assertFalse(self.output.exists())
