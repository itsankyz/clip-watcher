#!/usr/bin/env python3
"""vod_clipper: find the best moments in an already-uploaded video (VOD mode).

Clip Watcher VOD mode -- the companion to live mode (clip_watcher.py).
Give it a YouTube / Twitch VOD / Kick URL or a local video file and it:

  1. downloads audio only (yt-dlp) -- never the full video up front,
  2. scores every 30-second window by single-pass ffmpeg loudness + transcript keywords,
  3. prints the Top 10 moments with time + score + hook,
  4. cuts the chosen moment to a 30 s vertical 9:16 clip in a single pass,
     reusing clip_engine with clip-relative captions and hook text.

Copyright (c) 2025 Ankur Yadav.
Licensed under CC BY-NC 4.0; see LICENSE.
"""

from __future__ import annotations

import argparse
import array
import contextlib
import json
import math
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

from clip_engine import (
    CAM_FACE_SCALE,
    CAM_ZOOM_DEFAULT,
    WhisperSession,
    aspect_dimensions,
    build_facecam_filter,
    build_vf,
    detect_cam,
    ffmpeg_cut,
    log,
    manual_cam_rect,
    no_window,
    probe_duration,
    probe_size,
    resolve_binary,
)

KEYWORDS = [
    "oh my god",
    "omg",
    "wow",
    "amazing",
    "incredible",
    "unbelievable",
    "no way",
    "insane",
    "crazy",
    "shocking",
    "what just happened",
    "look at this",
    "watch this",
    "listen",
    "here's the thing",
    "important",
    "remember this",
    "don't miss",
    "must see",
    "secret",
    "mistake",
    "finally",
    "truth is",
    "here's how",
    "let's go",
    "hahaha",
    "laugh",
    "lol",
    "bro",
    "wtf",
    "clip it",
    "nooo",
]

HOOKS = [
    "WAIT FOR THIS",
    "YOU NEED TO HEAR THIS",
    "DON'T SKIP THIS PART",
    "THIS IS THE BEST PART",
    "WATCH TILL THE END",
]


def run(cmd: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **no_window())


def detect_platform(url: str) -> str:
    u = url.lower()
    if "twitch.tv" in u:
        return "twitch"
    if "kick.com" in u:
        return "kick"
    return "youtube"


def extract_video_id(url: str) -> str:
    if os.path.isfile(url) or ("://" not in url and ("\\" in url or "/" in url)):
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(url).stem).strip("_")
        return (stem[:32] or "video")
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url)
    if m:
        return m.group(1)
    parts = url.rstrip("/").split("/")
    raw = parts[-1] if parts else "video"
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_")
    return (clean[:32] or "video")


def fmt_time(s: float) -> str:
    total = int(s)
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def fmt_srt_time(s: float) -> str:
    s = max(0.0, float(s))
    h, rem = divmod(int(s), 3600)
    m, sec = divmod(rem, 60)
    ms = int(round((s - int(s)) * 1000))
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def parse_srt(path: Path) -> list[dict]:
    text = path.read_text(errors="ignore")
    segs: list[dict] = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip()):
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        m = re.search(
            r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)",
            lines[1],
        )
        if not m:
            continue
        start = (
            int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000
        )
        end = (
            int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000
        )
        segs.append(
            {
                "start": start,
                "end": end,
                "duration": max(0.5, end - start),
                "text": " ".join(lines[2:]),
            }
        )
    return segs


def seg_end(seg: dict) -> float:
    if seg.get("end") is not None:
        return float(seg["end"])
    return float(seg["start"]) + float(seg.get("duration") or 3.0)


def write_srt_file(segments: list[dict], path: Path) -> None:
    out = []
    for i, seg in enumerate(segments, start=1):
        out.append(str(i))
        out.append(f"{fmt_srt_time(seg['start'])} --> {fmt_srt_time(seg_end(seg))}")
        out.append(seg["text"])
        out.append("")
    path.write_text("\n".join(out), errors="ignore")


def write_clip_srt(transcript: list[dict], start_seconds: float, clip_seconds: float, path: Path) -> bool:
    """Clip-relative SRT: only overlapping lines, re-timed to clip start."""
    kept = []
    for seg in transcript:
        rel_start = max(0.0, float(seg["start"]) - start_seconds)
        rel_end = min(float(clip_seconds), seg_end(seg) - start_seconds)
        if rel_end <= rel_start + 0.2:
            continue
        kept.append({"start": rel_start, "end": rel_end, "text": seg["text"]})
    if not kept:
        return False
    write_srt_file(kept, path)
    return True


def _ytdlp_bin(explicit: str | None = None) -> str:
    found = resolve_binary(explicit, "yt-dlp")
    if not found:
        raise RuntimeError("yt-dlp not found -- pip install yt-dlp or run first-run setup")
    return found


def get_info(url: str, ytdlp: str | None = None) -> dict:
    """yt-dlp --dump-json, no download."""
    bin_path = _ytdlp_bin(ytdlp)
    r = run([bin_path, "--dump-json", "--no-playlist", url])
    if r.returncode != 0:
        raise RuntimeError(f"yt-dlp info failed: {r.stderr[-500:]}")
    return json.loads(r.stdout)


def download_audio(url: str, workdir: Path, ytdlp: str | None = None) -> Path:
    """Audio-only first. ~60-80 MB for 1 hour, not 3-4 GB video."""
    bin_path = _ytdlp_bin(ytdlp)
    out = workdir / "audio.%(ext)s"
    r = run([bin_path, "-f", "bestaudio", "-o", str(out), "--no-playlist", url])
    if r.returncode != 0:
        raise RuntimeError(f"Audio download failed: {r.stderr[-500:]}")
    for p in sorted(workdir.glob("audio.*")):
        if p.suffix in (".mp3", ".m4a", ".opus", ".webm", ".wav"):
            return p
    raise RuntimeError("Audio file not found after download")


def extract_audio(local_file: Path, workdir: Path, ffmpeg: str = "ffmpeg") -> Path:
    """Extract a mono 16 kHz wav from a local video for loudness scoring."""
    out = workdir / "audio.wav"
    r = run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(local_file),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(out),
        ]
    )
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"Could not extract audio from {local_file}")
    return out


def _rms_db_from_pcm(chunk: bytes) -> float:
    """Return normalized 0..1 loudness score from signed 16-bit PCM bytes."""
    n_bytes = len(chunk) - (len(chunk) % 2)
    if n_bytes <= 0:
        return 0.0
    buf = memoryview(chunk)[:n_bytes]
    try:
        import numpy as np

        samples = np.frombuffer(buf, dtype=np.int16).astype(np.float64)
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
    except ImportError:
        arr = array.array("h")
        arr.frombytes(buf)
        if sys.byteorder != "little":
            arr.byteswap()
        rms = math.sqrt(sum(s * s for s in arr) / len(arr)) if arr else 0.0
    if rms <= 0.0:
        return 0.0
    db = 20.0 * math.log10(rms / 32768.0)
    return max(0.0, min(1.0, (db + 45.0) / 37.0))


def loudness_per_window(
    audio: Path, duration: float, window: int = 30, ffmpeg: str = "ffmpeg"
) -> list[float]:
    """Single-pass loudness analysis across all windows using an 8 kHz mono PCM pipe."""
    sample_rate = 8000
    chunk_bytes = max(1, int(window)) * sample_rate * 2
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(audio),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "-",
    ]
    scores: list[float] = []
    try:
        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            **no_window(),
        ) as proc:
            assert proc.stdout is not None
            while True:
                buf = proc.stdout.read(chunk_bytes)
                if not buf:
                    break
                scores.append(_rms_db_from_pcm(buf))
            proc.wait(timeout=30)
    except (OSError, subprocess.SubprocessError):
        scores = []

    expected = max(1, int(duration // max(1, window)))
    if not scores:
        return [0.0] * expected
    return scores


def transcribe_audio(
    whisper: str | None,
    audio: Path,
    workdir: Path,
    model: str = "base",
    language: str = "",
) -> list[dict]:
    """Full-audio Whisper transcription (only when --transcribe is passed)."""
    srt = workdir / (audio.stem + ".srt")
    session = WhisperSession()
    if session.available():
        try:
            log(f"[vod] transcribing audio with in-process whisper ({model}) -- this takes a while")
            if session.transcribe_to_srt(str(audio), str(srt), model, language):
                return parse_srt(srt)
        except Exception as exc:
            log(f"[vod] in-process whisper failed ({exc}), trying CLI")

    if not whisper or whisper == "inprocess":
        return []
    cmd = [whisper, str(audio), "--model", model, "--output_format", "srt", "--output_dir", str(workdir)]
    if language:
        cmd += ["--language", language]
    log(f"[vod] transcribing audio with whisper ({model}) -- this takes a while")
    r = run(cmd)
    if r.returncode != 0 or not srt.exists():
        log("[vod] whisper transcription failed -- scoring with loudness only")
        return []
    return parse_srt(srt)


def get_transcript(
    url: str, video_id: str, workdir: Path, transcript_arg: str | None
) -> list[dict]:
    """YouTube auto-captions first (free, fast). Local SRT wins if present."""
    if transcript_arg:
        p = Path(transcript_arg)
        if p.exists():
            log(f"[vod] using transcript file {p}")
            return parse_srt(p)
        log(f"[vod] --transcript {p} not found, trying other sources")
    for cand in (workdir / "audio.srt", workdir / "transcript.srt"):
        if cand.exists():
            log(f"[vod] using local transcript {cand}")
            return parse_srt(cand)
    if os.path.isfile(url):
        src = Path(url)
        for cand in (src.with_suffix(".srt"), Path(str(src) + ".srt")):
            if cand.exists():
                log(f"[vod] using transcript next to video {cand}")
                return parse_srt(cand)
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        data = YouTubeTranscriptApi.get_transcript(video_id)
        segs = [
            {
                "start": float(d["start"]),
                "duration": float(d.get("duration") or 3.0),
                "text": d["text"],
            }
            for d in data
        ]
        write_srt_file(segs, workdir / "transcript.srt")
        log("[vod] saved YouTube transcript to work/transcript.srt")
        return segs
    except Exception:
        return []


def score_moments(
    duration: float,
    loudness: list[float],
    transcript: list[dict],
    clip_seconds: int = 30,
    top_n: int = 10,
) -> list[dict]:
    """Score every clip_seconds window. No averaging of the whole video."""
    windows: list[dict] = []
    n = max(1, int(duration // clip_seconds))
    for i in range(n):
        start = i * clip_seconds
        end = min(duration, start + clip_seconds)
        loud = loudness[i] if i < len(loudness) else 0.0
        texts = [s["text"] for s in transcript if start <= s["start"] < end]
        joined = " ".join(texts).lower()
        keyword_hits = sum(1 for k in KEYWORDS if k in joined)
        word_count = sum(len(t.split()) for t in texts)
        speech_bonus = min(15, word_count // 5)
        emphasis_bonus = 5 if ("!" in joined or "?" in joined) else 0
        bonus = 5 if "haha" in joined or "lol" in joined else 0
        score = int(
            round(loud * 60 + min(25, keyword_hits * 8) + speech_bonus + emphasis_bonus + bonus)
        )
        score = max(0, min(100, score))
        hook = HOOKS[i % len(HOOKS)]
        if keyword_hits:
            hook = "WAIT — " + (texts[0][:40].upper() if texts else hook)
        windows.append(
            {
                "rank": 0,
                "start_seconds": float(start),
                "end_seconds": float(end),
                "score": score,
                "text": " ".join(texts)[:220] or "Loud moment — no transcript for this part.",
                "reason": f"loudness {loud:.2f} + {keyword_hits} keyword hits",
                "hook": hook,
            }
        )
    windows.sort(key=lambda x: x["score"], reverse=True)
    picked: list[dict] = []
    for w in windows:
        if all(abs(w["start_seconds"] - p["start_seconds"]) >= 60 for p in picked):
            picked.append(w)
        if len(picked) >= top_n:
            break
    for idx, p in enumerate(picked, start=1):
        p["rank"] = idx
    return picked


def find_hook_font() -> str | None:
    for cand in [
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\Arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/system/fonts/DroidSans-Bold.ttf",
        "/system/fonts/Roboto-Bold.ttf",
    ]:
        if os.path.exists(cand):
            return cand
    return None


def escape_subtitles_path(path: Path) -> str:
    """Escape a path for ffmpeg's subtitles/drawtext filters."""
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def drawtext_filter(hook_file: Path, font: str, height: int = 720) -> str:
    """Hook overlay via drawtext textfile."""
    scale = (height or 720) / 720.0
    fontsize = max(20, int(round(26 * scale)))
    y_pos = max(24, int(round(50 * scale)))
    border = max(2, int(round(3 * scale)))
    font_escaped = escape_subtitles_path(Path(font))
    return (
        f"drawtext=fontfile='{font_escaped}':"
        f"textfile='{escape_subtitles_path(hook_file)}':"
        f"fontsize={fontsize}:fontcolor=white:borderw={border}:bordercolor=black:"
        f"x=(w-text_w)/2:y={y_pos}:enable='between(t,0,3)'"
    )


def _build_overlay_filters(
    moment: dict, args, workdir: Path, base: str, start: float, clip_seconds: int
) -> str | None:
    filters: list[str] = []
    clip_srt = workdir / f"{base}.srt"
    _vw, vh = aspect_dimensions(args.aspect, args.height)
    scale = vh / 720.0
    if not args.no_whisper:
        transcript = getattr(args, "_transcript", None)
        if transcript and write_clip_srt(transcript, start, clip_seconds, clip_srt):
            font_sz = max(18, int(round(22 * scale)))
            style = (
                f"FontSize={font_sz},PrimaryColour=&HFFFFFF&,OutlineColour=&H000000&,"
                "BorderStyle=1,Outline=2"
            )
            filters.append(f"subtitles='{escape_subtitles_path(clip_srt)}':force_style='{style}'")
    if not args.no_hook and moment.get("hook"):
        font = find_hook_font()
        if font:
            hook_file = workdir / f"{base}-hook.txt"
            lines = textwrap.wrap(moment["hook"], width=18, max_lines=3, placeholder="…") or [
                moment["hook"]
            ]
            hook_file.write_text("\n".join(lines), encoding="utf-8")
            filters.append(drawtext_filter(hook_file, font, height=vh))
        else:
            log("[vod] no bold font found -- hook text skipped, captions still burned")
    return ",".join(filters) if filters else None


def cut_vod_clip(source: str, moment: dict, args, workdir: Path) -> Path:
    """Cut one scored moment to a vertical clip with captions + hook in one pass."""
    start = float(moment["start_seconds"])
    clip_seconds = int(args.clip_seconds)
    is_local = os.path.isfile(source)
    log_path = os.path.join(args.log_dir, "ffmpeg.log")
    os.makedirs(args.log_dir, exist_ok=True)
    os.makedirs(args.out_dir, exist_ok=True)

    stamp = fmt_time(start).replace(":", "")
    base = f"vod-{extract_video_id(source)}-{stamp}"
    out = Path(args.out_dir) / f"{base}.mp4"
    extra_vf = _build_overlay_filters(moment, args, workdir, base, start, clip_seconds)

    vf = build_vf(args.aspect, args.height)
    layout_filter = None
    raw: Path | None = None

    if is_local:
        seek = ["-ss", f"{start:.3f}"]
        src_path = source
        if args.layout == "facecam":
            if args.cam != "auto":
                w, h = probe_size(args.ffprobe, source)
                rect = manual_cam_rect(args.cam, w, h, zoom=args.cam_zoom)
            else:
                rect = detect_cam(
                    args.ffmpeg,
                    args.ffprobe,
                    source,
                    clip_seconds,
                    log_path,
                    face_scale=CAM_FACE_SCALE / args.cam_zoom,
                    seek_start=start,
                )
            if rect:
                layout_filter = build_facecam_filter(rect, args.aspect, args.height)
    else:
        ytdlp = _ytdlp_bin(getattr(args, "yt_dlp", None))
        raw = workdir / f"{base}-raw.mp4"
        section = f"*{fmt_time(start)}-{fmt_time(start + clip_seconds)}"
        r = run(
            [
                ytdlp,
                "--download-sections",
                section,
                "-f",
                f"best[height<={args.height}]",
                "-o",
                str(raw),
                "--no-playlist",
                source,
            ]
        )
        if r.returncode != 0 or not raw.exists():
            log("[vod] section download failed, downloading full video then cutting")
            full = workdir / "full.mp4"
            run([ytdlp, "-f", f"best[height<={args.height}]", "-o", str(full), "--no-playlist", source])
            r2 = run(
                [
                    args.ffmpeg,
                    "-y",
                    "-ss",
                    str(start),
                    "-t",
                    str(clip_seconds),
                    "-i",
                    str(full),
                    "-c",
                    "copy",
                    str(raw),
                ]
            )
            if r2.returncode != 0 or not raw.exists():
                raise RuntimeError("Could not download the clip section")
        seek = []
        src_path = str(raw)
        if args.layout == "facecam":
            if args.cam != "auto":
                w, h = probe_size(args.ffprobe, src_path)
                rect = manual_cam_rect(args.cam, w, h, zoom=args.cam_zoom)
            else:
                rect = detect_cam(
                    args.ffmpeg,
                    args.ffprobe,
                    src_path,
                    clip_seconds,
                    log_path,
                    face_scale=CAM_FACE_SCALE / args.cam_zoom,
                    seek_start=0.0,
                )
            if rect:
                layout_filter = build_facecam_filter(rect, args.aspect, args.height)

    try:
        ok = ffmpeg_cut(
            args.ffmpeg,
            seek,
            src_path,
            str(out),
            clip_seconds,
            vf,
            log_path,
            filter_complex=layout_filter,
            crf=args.crf,
            preset=args.preset,
            extra_vf=extra_vf,
        )
        if not ok and extra_vf:
            log("[vod] caption/hook burn failed -- retrying plain vertical clip")
            ok = ffmpeg_cut(
                args.ffmpeg,
                seek,
                src_path,
                str(out),
                clip_seconds,
                vf,
                log_path,
                filter_complex=layout_filter,
                crf=args.crf,
                preset=args.preset,
            )
        if not ok:
            raise RuntimeError(f"ffmpeg cut failed (see {log_path})")
        return out
    finally:
        if raw is not None:
            with contextlib.suppress(OSError):
                raw.unlink()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vod_clipper.py",
        description="Clip Watcher VOD mode: find the best moments in an "
        "already-uploaded video and cut them to vertical 9:16 clips.",
    )
    p.add_argument("source", help="YouTube / Twitch VOD / Kick URL, or a local video file")
    p.add_argument("--top", type=int, default=10, help="how many top moments to list (default 10)")
    p.add_argument("--clip-seconds", type=int, default=30, help="clip length in seconds (default 30)")
    p.add_argument(
        "--cut",
        type=int,
        default=1,
        help="rank to cut (1 = best moment); 0 = list only, do not cut (default 1)",
    )
    p.add_argument("--list-only", action="store_true", help="only list the Top 10, do not cut")
    p.add_argument(
        "--layout",
        choices=["crop", "facecam"],
        default="crop",
        help="crop = plain 9:16 center crop; facecam = facecam on top, main video below (default crop)",
    )
    p.add_argument(
        "--cam",
        choices=["auto", "tl", "tr", "bl", "br"],
        default="auto",
        help="facecam position (default auto)",
    )
    p.add_argument(
        "--cam-zoom",
        type=float,
        default=CAM_ZOOM_DEFAULT,
        help=f"facecam zoom (default {CAM_ZOOM_DEFAULT})",
    )
    p.add_argument("--height", type=int, default=720, help="output height in pixels (default 720)")
    p.add_argument("--aspect", default="9:16", help="output aspect ratio (default 9:16)")
    p.add_argument("--model", default="base", help="whisper model for --transcribe (default base)")
    p.add_argument("--language", default="", help="force whisper/transcript language, e.g. en")
    p.add_argument("--crf", type=int, default=23, help="ffmpeg CRF quality 0-51 (default 23)")
    p.add_argument("--preset", default="veryfast", help="ffmpeg encoding preset (default veryfast)")
    p.add_argument("--transcript", default=None, help="path to an .srt transcript file")
    p.add_argument(
        "--transcribe",
        action="store_true",
        help="transcribe the full audio with Whisper when no transcript is found",
    )
    p.add_argument("--no-whisper", action="store_true", help="skip captions (still cuts the clip)")
    p.add_argument("--no-hook", action="store_true", help="do not burn hook text on the clip")
    p.add_argument("--out-dir", default="clips", help="clip directory (default clips)")
    p.add_argument("--work-dir", default="work", help="working directory (default work)")
    p.add_argument("--log-dir", default="logs", help="log directory (default logs)")
    p.add_argument("--ffmpeg", dest="ffmpeg_bin", default=None, help="path to ffmpeg")
    p.add_argument("--ffprobe", dest="ffprobe_bin", default=None, help="path to ffprobe")
    p.add_argument("--whisper", dest="whisper_bin", default=None, help="path to whisper")
    p.add_argument("--yt-dlp", dest="yt_dlp_bin", default=None, help="path to yt-dlp")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    args.ffmpeg = resolve_binary(args.ffmpeg_bin, "ffmpeg")
    if not args.ffmpeg:
        raise SystemExit("error: ffmpeg not found -- install it or pass --ffmpeg PATH")
    ffmpeg_dir = os.path.dirname(args.ffmpeg)
    args.ffprobe = resolve_binary(
        args.ffprobe_bin,
        "ffprobe",
        (os.path.join(ffmpeg_dir, "ffprobe.exe"), os.path.join(ffmpeg_dir, "ffprobe")),
    )
    if not args.ffprobe:
        raise SystemExit("error: ffprobe not found -- install ffmpeg (it ships together)")
    args.whisper = resolve_binary(args.whisper_bin, "whisper")
    args.yt_dlp = resolve_binary(args.yt_dlp_bin, "yt-dlp")
    if args.transcribe and not args.whisper and not WhisperSession().available():
        log("[vod] whisper not found -- --transcribe ignored, scoring with loudness only")
        args.transcribe = False

    workdir = Path(args.work_dir)
    workdir.mkdir(parents=True, exist_ok=True)
    os.makedirs(args.log_dir, exist_ok=True)

    source = args.source
    is_local = os.path.isfile(source)
    if is_local:
        log(f"[vod] local file: {source}")
        duration = probe_duration(args.ffprobe, source)
        if duration <= 0:
            raise SystemExit(f"error: could not read duration of {source!r}")
        audio = extract_audio(Path(source), workdir, ffmpeg=args.ffmpeg)
        transcript = get_transcript(source, "", workdir, args.transcript)
    else:
        log(f"[vod] {detect_platform(source)} video: {source}")
        info = get_info(source, ytdlp=args.yt_dlp)
        duration = float(info.get("duration") or 0)
        if duration <= 0:
            raise SystemExit("error: could not read video duration")
        log(f"[vod] {info.get('title', '')[:80]} ({fmt_time(duration)})")
        audio = download_audio(source, workdir, ytdlp=args.yt_dlp)
        transcript = get_transcript(source, extract_video_id(source), workdir, args.transcript)
    if not transcript and args.transcribe:
        transcript = transcribe_audio(args.whisper, audio, workdir, args.model, args.language)
    if not transcript:
        log("[vod] no transcript found -- scoring by loudness only")
    args._transcript = transcript

    loudness = loudness_per_window(audio, duration, window=args.clip_seconds, ffmpeg=args.ffmpeg)
    moments = score_moments(
        duration, loudness, transcript, clip_seconds=args.clip_seconds, top_n=args.top
    )
    if not moments:
        log("[vod] no moments found")
        return 1
    print(f"\nTop {len(moments)} moments ({fmt_time(duration)} video):")
    for m in moments:
        preview = m["text"][:80]
        if len(m["text"]) > 80:
            preview = preview.rsplit(" ", 1)[0] + "…"
        print(
            f"  #{m['rank']:>2}  {fmt_time(m['start_seconds'])}  "
            f"score {m['score']:>3}  {m['reason']}  |  {preview}"
        )

    if args.list_only or args.cut == 0:
        return 0
    pick = next((m for m in moments if m["rank"] == args.cut), moments[0])
    log(
        f"[vod] cutting #{pick['rank']} at {fmt_time(pick['start_seconds'])} "
        f"(score {pick['score']}) -- hook: {pick['hook']}"
    )
    out = cut_vod_clip(source, pick, args, workdir)
    log(f"[vod] saved {out}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        sys.exit(130)
