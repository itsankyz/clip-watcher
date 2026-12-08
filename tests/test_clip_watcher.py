import os
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

import clip_engine
import clip_watcher
import first_run_setup
import vod_clipper


class TestChannelParsing(unittest.TestCase):
    def test_twitch_and_youtube_variants(self):
        self.assertEqual(
            clip_watcher.parse_channel("xqc"),
            ("twitch", "xqc", "https://twitch.tv/xqc"),
        )
        self.assertEqual(
            clip_watcher.parse_channel("https://www.twitch.tv/SodaPoppin"),
            ("twitch", "sodapoppin", "https://twitch.tv/sodapoppin"),
        )
        self.assertEqual(
            clip_watcher.parse_channel("@MrBeast"),
            ("youtube", "MrBeast", "https://www.youtube.com/@MrBeast/live"),
        )
        self.assertEqual(
            clip_watcher.parse_channel("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            ("youtube", "dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        )
        self.assertEqual(
            clip_watcher.parse_channel("https://youtu.be/dQw4w9WgXcQ"),
            ("youtube", "dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        )
        self.assertEqual(
            clip_watcher.parse_channel("https://www.youtube.com/channel/UC1234567890"),
            ("youtube", "UC1234567890", "https://www.youtube.com/channel/UC1234567890/live"),
        )
        self.assertEqual(
            clip_watcher.parse_channel("https://www.youtube.com/c/SomeCreator"),
            ("youtube", "SomeCreator", "https://www.youtube.com/c/SomeCreator/live"),
        )

    def test_bare_youtube_homepage_rejected(self):
        with self.assertRaises(SystemExit):
            clip_watcher.parse_channel("https://www.youtube.com/")


class TestSpikeDetector(unittest.TestCase):
    def test_warmup_threshold_and_cooldown(self):
        det = clip_watcher.SpikeDetector(bucket=10, window=60, multiplier=2.5, min_msgs=10, warmup=20, cooldown=30)
        for t in (0, 10):
            det.add(4)
            self.assertIsNone(det.close(t))
        det.add(12)
        spike = det.close(20)
        self.assertEqual(spike, (12, 4.0))
        det.add(20)
        self.assertIsNone(det.close(30))  # cooldown active


class TestClipEngineHelpers(unittest.TestCase):
    def test_aspect_dimensions_and_vf(self):
        self.assertEqual(clip_engine.aspect_dimensions("9:16", 720), (404, 720))
        self.assertEqual(clip_engine.aspect_dimensions("9:16", 1920), (1080, 1920))
        self.assertIn("scale=404:720", clip_engine.build_vf("9:16", 720))

    def test_srt_to_ass_escapes_and_scales(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "test.srt"
            ass = Path(tmp) / "test.ass"
            srt.write_text(
                "1\n00:00:00,500 --> 00:00:01,500\nhello <u>world</u> {tag}\n",
                encoding="utf-8",
            )
            clip_engine.srt_to_ass(str(srt), str(ass), video_width=404, cam_h=0, video_height=720)
            content = ass.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 404", content)
            self.assertIn("PlayResY: 720", content)
            self.assertIn(r"\{tag\}", content)
            self.assertIn(r"\3c&HFF0080&", content)

    def test_rotating_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "app.log")
            with clip_engine.open_rotating_log(log_path, max_bytes=10, backups=2) as fh:
                fh.write(b"0123456789abcdef")
            with clip_engine.open_rotating_log(log_path, max_bytes=10, backups=2) as fh:
                fh.write(b"new")
            self.assertTrue(os.path.exists(f"{log_path}.1"))

    def test_resolve_binary_missing_explicit(self):
        with self.assertRaises(SystemExit):
            clip_engine.resolve_binary("Z:/does/not/exist/ffmpeg.exe", "ffmpeg")

    def test_first_run_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            p.write_bytes(b"clip-watcher")
            self.assertEqual(len(first_run_setup._sha256_file(str(p))), 64)


class TestVodScoringAndFFmpegIntegration(unittest.TestCase):
    def test_score_moments_and_pcm_rms(self):
        self.assertEqual(vod_clipper.extract_video_id(r"C:\Users\Test\my video.mp4"), "my_video")
        self.assertEqual(vod_clipper._rms_db_from_pcm(b"\x00\x00" * 100), 0.0)
        loud_score = vod_clipper._rms_db_from_pcm(b"\xff\x3f" * 100)
        self.assertGreater(loud_score, 0.7)

        transcript = [
            {"start": 2.0, "end": 4.0, "text": "oh my god this is insane!"},
            {"start": 65.0, "end": 68.0, "text": "hello world"},
        ]
        moments = vod_clipper.score_moments(90.0, [0.8, 0.2, 0.1], transcript, clip_seconds=30, top_n=5)
        self.assertGreaterEqual(len(moments), 1)
        self.assertEqual(moments[0]["start_seconds"], 0.0)
        self.assertIn("WAIT", moments[0]["hook"])

    def test_real_ffmpeg_vod_pipeline(self):
        ffmpeg = clip_engine.resolve_binary(None, "ffmpeg")
        ffprobe = clip_engine.resolve_binary(None, "ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe not installed")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "synthetic.mp4"
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=4",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    str(src),
                ],
                check=True,
                **clip_engine.no_window(),
            )
            dur = clip_engine.probe_duration(ffprobe, str(src))
            self.assertGreater(dur, 3.0)

            work = tmp_path / "work"
            out_dir = tmp_path / "clips"
            log_dir = tmp_path / "logs"
            work.mkdir()
            audio = vod_clipper.extract_audio(src, work, ffmpeg=ffmpeg)
            scores = vod_clipper.loudness_per_window(audio, dur, window=2, ffmpeg=ffmpeg)
            self.assertGreaterEqual(len(scores), 1)
            self.assertTrue(all(0.0 <= s <= 1.0 for s in scores))

            args = types.SimpleNamespace(
                clip_seconds=2,
                aspect="9:16",
                height=720,
                layout="crop",
                cam="auto",
                cam_zoom=1.0,
                crf=28,
                preset="ultrafast",
                no_whisper=False,
                no_hook=False,
                out_dir=str(out_dir),
                log_dir=str(log_dir),
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                yt_dlp=None,
                _transcript=[{"start": 0.2, "end": 1.8, "text": "test caption"}],
            )
            moment = {"start_seconds": 0.0, "hook": "TEST HOOK"}
            out = vod_clipper.cut_vod_clip(str(src), moment, args, work)
            self.assertTrue(out.exists())
            self.assertEqual(clip_engine.probe_size(ffprobe, str(out)), (404, 720))


if __name__ == "__main__":
    unittest.main()
