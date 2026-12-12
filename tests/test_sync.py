import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from local_translation import parse_srt


CLI = Path(__file__).resolve().parents[1] / "bin" / "cli.mjs"


class SubtitleSyncTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "原始 时间轴.srt"
        self.target = self.root / "校正.srt"
        self.source.write_text(
            "007\n00:00:10,000 --> 00:00:12,000 X1:10\n<i>Hello, world!</i>\n第一行\n\n"
            "012\n00:00:30,000 --> 00:00:31,000\nWatch closely\n\n"
            "014\n00:00:45,000 --> 00:00:47,000\nRepeat again\n\n"
            "026\n00:01:00,000 --> 00:01:02,000\nRepeat again\n\n"
            "031\n00:01:40,000 --> 00:01:45,000\nWrong alignment\n\n"
            "036\n00:02:00,000 --> 00:02:03,000\n中间位置\n\n"
            "041\n00:03:00,000 --> 00:03:05,000\nLast paragraph\n\n"
            "055\n00:05:00,000 --> 00:05:05,000\nGood night\n",
            encoding="utf-8-sig",
        )

    def sync(self, *args):
        return subprocess.run(
            ["node", CLI, "sync", self.source, self.target, *args],
            cwd=self.root, encoding="utf-8", capture_output=True, timeout=15,
        )

    def test_reference_matches_unique_lines_and_rejects_an_outlier(self):
        reference = self.root / "reference.vtt"
        reference.write_text(
            "WEBVTT\n\n"
            "00:12.100 --> 00:14.120\nHELLO WORLD\n\n"
            "00:32.300 --> 00:33.310\nWatch closely.\n\n"
            "00:57.000 --> 00:58.000\nRepeat again\n\n"
            "01:08.000 --> 01:10.000\nWrong alignment\n\n"
            "02:03.200 --> 02:06.230\n中间位置！\n\n"
            "03:03.800 --> 03:08.850\nLast paragraph\n\n"
            "05:05.000 --> 05:10.050\nGood night\n",
            encoding="utf-8",
        )
        original = self.source.read_bytes()
        result = self.sync("--reference", reference)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["matched"], 6)
        self.assertEqual(report["inliers"], 5)
        self.assertAlmostEqual(report["rate"], 1.01)
        self.assertEqual(report["offset_ms"], 2000)
        self.assertEqual(report["median_error_ms"], 0)
        aligned = parse_srt(self.target)
        self.assertEqual(aligned[0].timing, "00:00:12,100 --> 00:00:14,120 X1:10")
        self.assertEqual(aligned[2].timing, "00:00:47,450 --> 00:00:49,470")
        self.assertEqual(aligned[-1].timing, "00:05:05,000 --> 00:05:10,050")
        self.assertEqual([(c.index, c.text) for c in aligned],
                         [(c.index, c.text) for c in parse_srt(self.source)])
        self.assertEqual(self.source.read_bytes(), original)

    def test_two_anchors_correct_a_different_language_track_and_clamp_negative_times(self):
        result = self.sync(
            "--anchor", "00:00:30.000=00:00:18.000",
            "--anchor", "00:02:10.000=00:01:54.000",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        aligned = parse_srt(self.target)
        self.assertEqual(aligned[0].timing, "00:00:00,000 --> 00:00:00,720 X1:10")
        self.assertEqual(aligned[1].timing, "00:00:18,000 --> 00:00:18,960")
        self.assertEqual(aligned[-1].timing, "00:04:37,200 --> 00:04:42,000")

    def test_a_single_anchor_shifts_ass_without_models(self):
        self.source = self.root / "电影.ass"
        self.source.write_text(
            "[Events]\nFormat: Start, End, Text\nDialogue: 0:01:00.00,0:01:01.20,你好\n",
            encoding="utf-8",
        )
        result = self.sync("--anchor", "00:01:00,000=00:01:01,500")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(parse_srt(self.target)[0].timing, "00:01:01,500 --> 00:01:02,700")

    def test_refuses_ambiguous_or_invalid_timing_without_overwriting_any_file(self):
        reference = self.root / "unrelated.srt"
        reference.write_text("1\n00:00:02,000 --> 00:00:03,000\nUnrelated\n", encoding="utf-8")
        self.target.write_text("prior output", encoding="utf-8")
        for args in [
            ["--reference", reference],
            ["--anchor", "00:60:00,000=00:00:01,000"],
            ["--anchor", "00:00:00,000=00:00:03,000", "--anchor", "00:00:01,000=00:00:02,000"],
            ["--anchor", "00:00:00,000=00:00:03,000", "--anchor", "00:00:00,000=00:00:04,000"],
            ["--anchor", "abc"],
        ]:
            with self.subTest(args=args):
                result = self.sync(*args)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(self.target.read_text(encoding="utf-8"), "prior output")
        original = self.source.read_bytes()
        self.target = self.source
        self.assertEqual(self.sync("--reference", self.source).returncode, 2)
        self.assertEqual(self.source.read_bytes(), original)

    def test_two_hour_track_with_jitter_missing_lines_and_outliers(self):
        from datetime import timedelta
        from random import Random

        def stamp(ms):
            return f"{str(timedelta(seconds=ms // 1000)).zfill(8)},{ms % 1000:03d}"

        def block(i, ms):
            return f"{i}\n{stamp(ms)} --> {stamp(ms + 2000)}\nSpeech segment {i}\n"

        random = Random(742)
        reference = self.root / "timed.srt"
        source_lines, target_lines = [], []
        expected = []
        for i in range(1, 1201):
            start = i * 6000
            corrected = start + start // 1000 + 1750
            expected.append(corrected)
            source_lines.append(block(i, start))
            if i % 7:
                jitter = random.randint(-80, 80)
                target_lines.append(block(i, corrected + jitter + (3000 if i % 10 == 0 else 0)))
        self.source.write_text("\n".join(source_lines), encoding="utf-8")
        reference.write_text("\n".join(target_lines), encoding="utf-8")
        result = self.sync("--reference", reference)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["matched"], report["inliers"]), (1029, 926))
        output = parse_srt(self.target)
        self.assertEqual(len(output), len(expected))
        for cue, correct in zip(output, expected):
            h, m, s, ms = map(int, cue.timing[:12].replace(",", ":").split(":"))
            actual = ((h * 60 + m) * 60 + s) * 1000 + ms
            self.assertLessEqual(abs(actual - correct), 10, cue.index)

    def test_reusing_shifted_translations_keeps_all_three_bilingual_outputs_aligned(self):
        import wave

        for mode in ("run", "batch"):
            folder = self.root / mode
            folder.mkdir()
            (folder / "clip.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nWelcome\n", encoding="utf-8")
            (folder / "clip.zh.srt").write_text("1\n00:00:02,500 --> 00:00:03,500\n欢迎\n", encoding="utf-8")
            media = folder / "clip.wav"
            if mode == "run":
                with wave.open(str(media), "wb") as audio:
                    audio.setparams((1, 2, 8000, 0, "NONE", ""))
                    audio.writeframes(bytes(64000))
            with self.subTest(mode=mode):
                result = subprocess.run(
                    ["node", CLI, mode, media if mode == "run" else folder, "--workspace", folder,
                     "--language", "en", "--shift", "1.5", "--bilingual", "--ass", "--notes"],
                    cwd=folder, encoding="utf-8", capture_output=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                cue = parse_srt(folder / "clip.bilingual.srt")[0]
                self.assertEqual(cue.timing, "00:00:02,500 --> 00:00:03,500")
                self.assertEqual(cue.text, "欢迎\nWelcome")
                self.assertIn("0:00:02.50", (folder / "clip.bilingual.ass").read_text(encoding="utf-8"))
                self.assertIn("00:00:02", (folder / "clip.bilingual.md").read_text(encoding="utf-8"))
