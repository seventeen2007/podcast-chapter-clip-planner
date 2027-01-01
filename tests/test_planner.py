import contextlib
import csv
import io
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import planner as p


class ParserTests(unittest.TestCase):
    def test_timestamp_formats(self):
        self.assertEqual(p.parse_time("01:02:03,500"), 3723.5)
        self.assertEqual(p.parse_time("02:03.25"), 123.25)
        self.assertEqual(p.parse_time(4), 4)

    def test_invalid_timestamps(self):
        for value in [-1, "00:60:00", "bad", float("nan"), float("inf"), True, None]:
            with self.subTest(value=value), self.assertRaises(p.PlannerError):
                p.parse_time(value)

    def test_all_sample_formats_are_equivalent(self):
        expected, _ = p.load_transcript(ROOT / "samples/episode.srt")
        for ext in ("vtt", "txt", "json"):
            with self.subTest(ext=ext):
                actual, warnings = p.load_transcript(ROOT / f"samples/episode.{ext}")
                self.assertEqual(actual, expected)
                self.assertEqual(warnings, [])

    def test_srt_bom_crlf_multiline_and_tags(self):
        text = "\ufeff1\r\n00:00:00,000 --> 00:00:04,000\r\n<b>Hello</b> &amp;\r\nwelcome.\r\n"
        segments, _ = p.parse_content(text, "srt")
        self.assertEqual(segments[0].text, "Hello & welcome.")

    def test_vtt_short_timestamps_and_metadata(self):
        text = "WEBVTT - demo\n\nSTYLE\n::cue { color: white; }\n\n00:01.000 --> 00:03.000\n<v.loud Guest>Why change?</v>\n"
        segments, _ = p.parse_content(text, "vtt")
        self.assertEqual(segments[0], p.Segment(1, 3, "Why change?", "Guest"))

    def test_invalid_vtt_header(self):
        with self.assertRaises(p.PlannerError):
            p.parse_content("00:00 --> 00:01\nHello", "vtt")

    def test_inferred_transcript_end_times(self):
        segments, warnings = p.parse_content("[00:00] Host: Welcome to our show.\nThis continues.\n00:10 Guest: Thank you.", "txt")
        self.assertEqual(segments[0].end, 10)
        self.assertIn("This continues.", segments[0].text)
        self.assertGreater(segments[1].end, 10)
        self.assertEqual(len(warnings), 1)

    def test_untimed_requires_opt_in(self):
        with self.assertRaises(p.PlannerError):
            p.parse_content("A plain transcript without timestamps.", "txt")
        segments, warnings = p.parse_content("A plain transcript without timestamps.\nAnother paragraph.", "txt", True)
        self.assertEqual(segments[0].start, 0)
        self.assertEqual(segments[1].start, segments[0].end)
        self.assertTrue(warnings)

    def test_rejects_bad_segments(self):
        cases = [
            ("", "srt"),
            ("1\n00:00:05,000 --> 00:00:01,000\nBad", "srt"),
            ("not a subtitle", "srt"),
            ("{}", "json"),
            ("[", "json"),
            ('[{"start": 0, "text": "missing end"}]', "json"),
            ('[{"start": 5, "end": 6, "text": "a"}, {"start": 1, "end": 2, "text": "b"}]', "json"),
            ("Preamble\n[00:00] Hello", "txt"),
        ]
        for content, fmt in cases:
            with self.subTest(content=content), self.assertRaises(p.PlannerError):
                p.parse_content(content, fmt)


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.segments, _ = p.load_transcript(ROOT / "samples/episode.srt")
        self.plan = p.build_plan(self.segments, Path("output"))

    def test_youtube_chapters(self):
        chapters = self.plan["chapters"]
        self.assertTrue(self.plan["youtube_chapters_ready"])
        self.assertEqual([c["start"] for c in chapters], [0, 60, 120, 180, 240])
        self.assertEqual(chapters[0]["title"], "Introduction")
        self.assertEqual(chapters[-1]["title"], "Closing thoughts")
        self.assertIn("pricing", chapters[1]["title"].lower())

    def test_detects_questions_hooks_and_shifts(self):
        signals = p.detect_signals(self.segments)
        self.assertTrue(signals[6]["question"])
        self.assertTrue(signals[6]["topic_shift"])
        self.assertTrue(any(r.startswith("hook:") for r in signals[6]["reasons"]))
        self.assertTrue(any(r == "specific figure" for r in signals[8]["reasons"]))

    def test_clips_respect_duration_overlap_and_boundaries(self):
        clips = self.plan["clips"]
        self.assertEqual(len(clips), 5)
        starts = {s.start for s in self.segments}
        ends = {s.end for s in self.segments}
        for i, clip in enumerate(clips):
            self.assertGreaterEqual(clip["duration"], 20)
            self.assertLessEqual(clip["duration"], 60)
            self.assertIn(clip["start"], starts)
            self.assertIn(clip["end"], ends)
            self.assertGreaterEqual(clip["score"], 0)
            self.assertLessEqual(clip["score"], 100)
            for other in clips[i + 1:]:
                self.assertTrue(clip["end"] <= other["start"] or other["end"] <= clip["start"])
        self.assertEqual([c["score"] for c in clips], sorted((c["score"] for c in clips), reverse=True))

    def test_clip_limit(self):
        plan = p.build_plan(self.segments, Path("output"), max_clips=2)
        self.assertEqual(len(plan["clips"]), 2)

    def test_short_recording_warns(self):
        plan = p.build_plan([p.Segment(0, 5, "A very short recording.")], Path("output"))
        self.assertFalse(plan["youtube_chapters_ready"])
        self.assertEqual(plan["clips"], [])
        self.assertEqual(len(plan["warnings"]), 2)

    def test_late_first_segment_still_starts_chapters_at_zero(self):
        segments = [p.Segment(s.start + 4.5, s.end + 4.5, s.text) for s in self.segments]
        plan = p.build_plan(segments, Path("output"))
        self.assertEqual(plan["chapters"][0]["timestamp"], "00:00")

    def test_splits_long_uniform_content(self):
        segments = [p.Segment(i * 10, i * 10 + 10, "Consistent discussion about gardening and plants.") for i in range(40)]
        plan = p.build_plan(segments, Path("output"), min_chapter=30, max_chapter=100)
        self.assertGreaterEqual(len(plan["chapters"]), 4)
        for chapter in plan["chapters"]:
            self.assertLessEqual(chapter["end"] - chapter["start"], 100)

    def test_invalid_options(self):
        for kwargs in [
            {"min_clip": 70, "max_clip": 60},
            {"max_clips": 0},
            {"min_chapter": 5},
            {"max_clip": float("nan")},
            {"min_chapter": 50, "max_chapter": 40},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(p.PlannerError):
                p.build_plan(self.segments, Path("output"), **kwargs)

    def test_ffmpeg_quoting_and_vertical_framing(self):
        media = "my episode's $(touch bad).mp4"
        for framing in ("crop", "blur"):
            args = p.ffmpeg_args("clip-01", 10, 35, media, Path("out put"), framing)
            self.assertEqual(shlex.split(shlex.join(args)), args)
            self.assertEqual(args[args.index("-i") + 1], media)
            self.assertEqual(args[args.index("-t") + 1], "25.000")
            self.assertIn("1080:1920", " ".join(args))

    def test_rebased_subtitles(self):
        text = p.clip_subtitles(self.segments, 60, 80)
        subtitles, _ = p.parse_content(text, "srt")
        self.assertEqual(subtitles[0].start, 0)
        self.assertEqual(subtitles[-1].end, 19)
        self.assertEqual(subtitles[0].text, self.segments[6].text)

    def test_time_formatting(self):
        self.assertEqual(p.youtube_time(3661.9), "1:01:01")
        self.assertEqual(p.srt_time(1.9996), "00:00:02,000")


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return p.main([str(a) for a in args])

    def test_writes_all_outputs_and_requires_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            source = ROOT / "samples/episode.srt"
            self.assertEqual(self.run_cli(source, "-o", out), 0)
            plan = json.loads((out / "plan.json").read_text())
            with (out / "cutlist.csv").open(newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), len(plan["clips"]))
            self.assertTrue((out / "chapters.txt").read_text().startswith("00:00 Introduction"))
            self.assertEqual(self.run_cli(source, "-o", out), 2)
            self.assertEqual(self.run_cli(source, "-o", out, "--force", "--max-clips", "1"), 0)
            self.assertEqual(len(list((out / "subtitles").glob("*.srt"))), 1)
            if shutil.which("bash"):
                subprocess.run(["bash", "-n", str(out / "render_clips.sh")], check=True)

    def test_protects_input_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            source = out / "plan.json"
            shutil.copy(ROOT / "samples/episode.json", source)
            original = source.read_bytes()
            self.assertEqual(self.run_cli(source, "-o", out, "--force"), 2)
            self.assertEqual(source.read_bytes(), original)

    def test_missing_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_cli(Path(tmp) / "missing.srt", "-o", Path(tmp) / "out"), 2)

    def test_csv_formula_protection(self):
        self.assertEqual(p.safe_csv("=SUM(A1:A2)"), "'=SUM(A1:A2)")
        self.assertEqual(p.safe_csv("Normal title"), "Normal title")
        self.assertEqual(p.safe_csv(12), 12)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is optional")
    def test_renders_vertical_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "source.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=1",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source),
            ], check=True, capture_output=True)
            for framing in ("crop", "blur"):
                args = p.ffmpeg_args(framing, 0, 0.3, str(source), folder, framing)
                args[args.index("-preset") + 1] = "ultrafast"
                subprocess.run(args, check=True, capture_output=True)
                result = subprocess.run([
                    "ffprobe", "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height", "-of", "csv=p=0",
                    str(folder / f"{framing}.mp4"),
                ], check=True, capture_output=True, text=True)
                self.assertEqual(result.stdout.strip(), "1080,1920")


if __name__ == "__main__":
    unittest.main()
