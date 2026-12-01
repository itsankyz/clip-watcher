#!/usr/bin/env python3
"""vod_clipper: find the best moments in an already-uploaded video (VOD mode).

Clip Watcher VOD mode -- the companion to live mode (clip_watcher.py).
Give it a YouTube / Twitch VOD / Kick URL or a local video file and it:

  1. downloads audio only (yt-dlp) -- never the full video up front,
  2. scores every 30-second window by ffmpeg loudness + transcript keywords,
  3. prints the Top 10 moments with time + score + hook,
  4. cuts the chosen moment to a 30 s vertical 9:16 clip, reusing the
     shared clip_engine (build_vf / facecam filter / burn_captions),
     with clip-relative captions (0:00 = clip start) and hook text
     burned at the top for the first 3 seconds.

Works on ANY video type -- gaming, tutorial, podcast, vlog, interview,
music, cooking, sports, news, etc. No gaming assumptions: facecam is
optional (default is a plain 9:16 crop), scoring is loudness + speech
density + generic emphasis words, not gaming slang only. A quiet
tutorial, a loud podcast laugh, and a gaming shout all score on the
same generic signals.

Transcript order: --transcript file / local work/audio.srt first, then
YouTube auto-captions (youtube_transcript_api, optional), then Whisper
(--transcribe). With no transcript at all, scoring falls back to
loudness only -- it still works.

Live mode is untouched: this file is additive only. clip_watcher.py can
also dispatch here with `--vod <url>`; without --vod, live behaves
exactly as before.

Copyright (c) 2025 Ankur Yadav.
Licensed under CC BY-NC 4.0; see LICENSE.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

from clip_engine import (
    CAM_FACE_SCALE,
    CAM_ZOOM_DEFAULT,
    build_facecam_filter,
    build_vf,
    detect_cam,
    ffmpeg_cut,
    log,
    manual_cam_rect,
    probe_duration,
    probe_size,
)

KEYWORDS = [
    # Generic excitement / emphasis -- works for any video type, not
    # just gaming. Gaming/streamer words are only a small subset here.
    "oh my god", "omg", "wow", "amazing", "incredible", "unbelievable",
    "no way", "insane", "crazy", "shocking", "what just happened",
    "look at this", "watch this", "listen", "here's the thing",
    "important", "remember this", "don't miss", "must see",
    "secret", "mistake", "finally", "truth is", "here's how",
    "let's go", "hahaha", "laugh", "lol",
    "bro", "wtf", "clip it", "nooo",
]

HOOKS = [
    "WAIT FOR THIS",
    "YOU NEED TO HEAR THIS",
    "DON'T SKIP THIS PART",
    "THIS IS THE BEST PART",
    "WATCH TILL THE END",
]


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def run(cmd: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def detect_platform(url: str) -> str:
    u = url.lower()
    if "twitch.tv" in u:
        return "twitch"
    if "kick.com" in u:
        return "kick"
    return "youtube"


def extract_video_id(url: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url)
    if m:
        return m.group(1)
    parts = url.rstrip("/").split("/")
    return parts[-1][:32] if parts else "video"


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


# --------------------------------------------------------------------------
# transcript / SRT handling (same comma-tolerant parsing as Clipper)
# --------------------------------------------------------------------------

def parse_srt(path: Path) -> list[dict]:
    text = path.read_text(errors="ignore")
    segs: list[dict] = []
    for block in text.split("\n\n"):
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        m = re.search(
            r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)",
            lines[1],
        )
        if not m:
            continue
        start = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                 + int(m.group(3)) + int(m.group(4)) / 1000)
        end = (int(m.group(5)) * 3600 + int(m.group(6)) * 60
               + int(m.group(7)) + int(m.group(8)) / 1000)
        segs.append({"start": start, "end": end,
                     "duration": max(0.5, end - start),
                     "text": " ".join(lines[2:])})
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


def write_clip_srt(transcript: list[dict], start_seconds: float,
                   clip_seconds: float, path: Path) -> bool:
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


# --------------------------------------------------------------------------
# download + loudness + transcript
# --------------------------------------------------------------------------

def get_info(url: str) -> dict:
    """yt-dlp --dump-json, no download."""
    r = run(["yt-dlp", "--dump-json", "--no-playlist", url])
    if r.returncode != 0:
        raise RuntimeError(f"yt-dlp info failed: {r.stderr[-500:]}")
    return json.loads(r.stdout)


def download_audio(url: str, workdir: Path) -> Path:
    """Audio-only first. ~60-80 MB for 1 hour, not 3-4 GB video."""
    if not shutil.which("yt-dlp"):
        raise RuntimeError("yt-dlp not found -- pip install yt-dlp")
    out = workdir / "audio.%(ext)s"
    r = run(["yt-dlp", "-f", "bestaudio", "-o", str(out),
             "--no-playlist", url])
    if r.returncode != 0:
        raise RuntimeError(f"Audio download failed: {r.stderr[-500:]}")
    for p in sorted(workdir.glob("audio.*")):
        if p.suffix in (".mp3", ".m4a", ".opus", ".webm", ".wav"):
            return p
    raise RuntimeError("Audio file not found after download")


def extract_audio(local_file: Path, workdir: Path) -> Path:
    """Extract a mono 16 kHz wav from a local video for loudness scoring."""
    out = workdir / "audio.wav"
    r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-i", str(local_file), "-vn", "-ac", "1", "-ar", "16000",
             str(out)])
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"Could not extract audio from {local_file}")
    return out


def loudness_per_window(audio: Path, duration: float, window: int = 30) -> list[float]:
    """Mean volume per window via ffmpeg volumedetect. -30 dB quiet, -12 loud."""
    scores: list[float] = []
    t = 0.0
    while t < duration:
        r = run([
            "ffmpeg", "-ss", str(t), "-t", str(window),
            "-i", str(audio),
            "-af", "volumedetect", "-vn", "-sn", "-dn",
            "-f", "null", "-",
        ])
        m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
        if m:
            db = float(m.group(1))
            scores.append(max(0.0, min(1.0, (db + 45) / 37)))
        else:
            scores.append(0.0)
        t += window
    return scores


def transcribe_audio(whisper: str | None, audio: Path, workdir: Path,
                     model: str = "base", language: str = "") -> list[dict]:
    """Full-audio Whisper transcription (only when --transcribe is passed)."""
    if not whisper:
        return []
    cmd = [whisper, str(audio), "--model", model,
           "--output_format", "srt", "--output_dir", str(workdir)]
    if language:
        cmd += ["--language", language]
    log(f"[vod] transcribing audio with whisper ({model}) -- this takes a while")
    r = run(cmd)
    srt = workdir / (audio.stem + ".srt")
    if r.returncode != 0 or not srt.exists():
        log("[vod] whisper transcription failed -- scoring with loudness only")
        return []
    return parse_srt(srt)


def get_transcript(url: str, video_id: str, workdir: Path,
                   transcript_arg: str | None) -> list[dict]:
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
    # Local file: a transcript sitting next to the video (same name, or
    # <video>.srt) -- the most natural place to put one. Previously only
    # --transcript and the work dir were checked, so a sibling .srt was
    # silently ignored and scoring fell back to loudness-only.
    if os.path.isfile(url):
        src = Path(url)
        for cand in (src.with_suffix(".srt"), Path(str(src) + ".srt")):
            if cand.exists():
                log(f"[vod] using transcript next to video {cand}")
                return parse_srt(cand)
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        data = YouTubeTranscriptApi.get_transcript(video_id)
        segs = [{"start": float(d["start"]),
                 "duration": float(d.get("duration") or 3.0),
                 "text": d["text"]} for d in data]
        write_srt_file(segs, workdir / "transcript.srt")
        log("[vod] saved YouTube transcript to work/transcript.srt")
        return segs
    except Exception:
        return []


# --------------------------------------------------------------------------
# scoring
# --------------------------------------------------------------------------

def score_moments(duration: float, loudness: list[float],
                  transcript: list[dict], clip_seconds: int = 30,
                  top_n: int = 10) -> list[dict]:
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
        # Generic speech signal: a window with a lot of talking is
        # interesting for tutorials / podcasts / interviews too, not
        # just loud gaming moments. ~75 words is normal 30 s speech.
        word_count = sum(len(t.split()) for t in texts)
        speech_bonus = min(15, word_count // 5)
        # Exclamation / question marks are a generic emphasis signal.
        emphasis_bonus = 5 if ("!" in joined or "?" in joined) else 0
        bonus = 5 if "haha" in joined or "lol" in joined else 0
        # Score 0-100: loudness 0-60, keywords 0-25, speech 0-15,
        # emphasis/laugh 0-10 (capped). Loudness still leads, but a
        # quiet tutorial with dense speech can now rank too.
        score = int(round(loud * 60 + min(25, keyword_hits * 8)
                          + speech_bonus + emphasis_bonus + bonus))
        score = max(0, min(100, score))
        hook = HOOKS[i % len(HOOKS)]
        if keyword_hits:
            hook = "WAIT — " + (texts[0][:40].upper() if texts else hook)
        windows.append({
            "rank": 0,
            "start_seconds": float(start),
            "end_seconds": float(end),
            "score": score,
            "text": " ".join(texts)[:220] or "Loud moment — no transcript for this part.",
            "reason": f"loudness {loud:.2f} + {keyword_hits} keyword hits",
            "hook": hook,
        })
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


# --------------------------------------------------------------------------
# cutting (reuses clip_engine; captions + hook like the Clipper starter)
# --------------------------------------------------------------------------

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


def drawtext_filter(hook_file: Path, font: str) -> str:
    """Hook overlay via drawtext textfile (not inline text=).

    The hook is transcript-derived, so it routinely contains apostrophes
    ("don't", "here's"), commas and colons. Inlining it as
    text='...' breaks ffmpeg's filtergraph parser: an apostrophe in the
    text leaves the parser's quote state toggled, and the
    enable='between(t,0,3)' that follows then splits on its comma
    ("No such filter: '0'") -- which kills the whole filter chain,
    captions included, and the cut silently falls back to a plain clip
    with no captions and no hook. A textfile sidesteps all of that:
    only the (controlled) file path goes through the filter parser.
    Hook is wrapped to <=2 lines so long hooks fit the 404px frame.
    """
    return (f"drawtext=fontfile={font}:"
            f"textfile={escape_subtitles_path(hook_file)}:"
            "fontsize=26:fontcolor=white:borderw=3:bordercolor=black:"
            "x=(w-text_w)/2:y=50:enable='between(t,0,3)'")


def escape_subtitles_path(path: Path) -> str:
    """Escape a path for ffmpeg's subtitles filter (Windows drive letters too)."""
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def cut_vod_clip(source: str, moment: dict, args, workdir: Path) -> Path:
    """Cut one scored moment to a vertical clip with captions + hook."""
    start = float(moment["start_seconds"])
    clip_seconds = int(args.clip_seconds)
    is_local = os.path.isfile(source)
    log_path = os.path.join(args.log_dir, "ffmpeg.log")
    os.makedirs(args.log_dir, exist_ok=True)
    os.makedirs(args.out_dir, exist_ok=True)

    stamp = fmt_time(start).replace(":", "")
    base = f"vod-{extract_video_id(source)}-{stamp}"
    vertical = workdir / f"{base}-vertical.mp4"
    out = Path(args.out_dir) / f"{base}.mp4"

    # --- step 1: get the section as a vertical video (shared engine) ---
    if is_local:
        vf = build_vf(args.aspect, args.height)
        layout_filter = None
        if args.layout == "facecam":
            rect = None
            if args.cam != "auto":
                w, h = probe_size(args.ffprobe, source)
                rect = manual_cam_rect(args.cam, w, h, zoom=args.cam_zoom)
            if rect:
                layout_filter = build_facecam_filter(rect, args.aspect, args.height)
        ok = ffmpeg_cut(args.ffmpeg, ["-ss", f"{start:.3f}"], source,
                        str(vertical), clip_seconds, vf, log_path,
                        filter_complex=layout_filter,
                        crf=args.crf, preset=args.preset)
    else:
        raw = workdir / f"{base}-raw.mp4"
        section = f"*{fmt_time(start)}-{fmt_time(start + clip_seconds)}"
        r = run(["yt-dlp", "--download-sections", section,
                 "-f", f"best[height<={args.height}]",
                 "-o", str(raw), "--no-playlist", source])
        if r.returncode != 0 or not raw.exists():
            log("[vod] section download failed, downloading full video then cutting")
            full = workdir / "full.mp4"
            run(["yt-dlp", "-f", f"best[height<={args.height}]",
                 "-o", str(full), "--no-playlist", source])
            r2 = run(["ffmpeg", "-y", "-ss", str(start), "-t", str(clip_seconds),
                      "-i", str(full), "-c", "copy", str(raw)])
            if r2.returncode != 0 or not raw.exists():
                raise RuntimeError("Could not download the clip section")
        vf = build_vf(args.aspect, args.height)
        layout_filter = None
        if args.layout == "facecam":
            rect = detect_cam(args.ffmpeg, args.ffprobe, str(raw),
                              clip_seconds, log_path,
                              face_scale=CAM_FACE_SCALE / args.cam_zoom)
            if rect:
                layout_filter = build_facecam_filter(rect, args.aspect, args.height)
        ok = ffmpeg_cut(args.ffmpeg, [], str(raw), str(vertical),
                        clip_seconds, vf, log_path,
                        filter_complex=layout_filter,
                        crf=args.crf, preset=args.preset)
    if not ok:
        raise RuntimeError(f"ffmpeg cut failed (see {log_path})")

    # --- step 2: burn clip-relative captions + hook (Clipper starter style) ---
    filters: list[str] = []
    clip_srt = workdir / f"{base}.srt"
    if not args.no_whisper:
        transcript = getattr(args, "_transcript", None)
        if transcript and write_clip_srt(transcript, start, clip_seconds, clip_srt):
            style = ("FontSize=22,PrimaryColour=&HFFFFFF&,OutlineColour=&H000000&,"
                     "BorderStyle=1,Outline=2")
            filters.append(
                f"subtitles={escape_subtitles_path(clip_srt)}:force_style='{style}'")
    if not args.no_hook and moment.get("hook"):
        font = find_hook_font()
        if font:
            # Write the hook to a file (see drawtext_filter): wrapping to
            # short lines keeps long transcript-derived hooks inside the
            # 404px-wide frame instead of clipping off both ends
            # (measured: DejaVu Bold 26px, 18 chars ≈ 330px max).
            hook_file = workdir / f"{base}-hook.txt"
            lines = textwrap.wrap(moment["hook"], width=18, max_lines=3,
                                  placeholder="…") or [moment["hook"]]
            hook_file.write_text("\n".join(lines), encoding="utf-8")
            filters.append(drawtext_filter(hook_file, font))
        else:
            log("[vod] no bold font found -- hook text skipped, captions still burned")
    if not filters:
        with contextlib.suppress(OSError):
            os.replace(vertical, out)
        return out
    vf2 = ",".join(filters)
    r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-i", str(vertical), "-vf", vf2, "-c:a", "aac", str(out)])
    if r.returncode != 0:
        log(f"[vod] caption/hook burn failed ({r.stderr[-300:]}) -- keeping plain clip")
        with contextlib.suppress(OSError):
            os.replace(vertical, out)
        return out
    with contextlib.suppress(OSError):
        os.remove(vertical)
    return out


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vod_clipper.py",
        description="Clip Watcher VOD mode: find the best moments in an "
                    "already-uploaded video and cut them to vertical 9:16 clips.")
    p.add_argument("source",
                   help="YouTube / Twitch VOD / Kick URL, or a local video file")
    p.add_argument("--top", type=int, default=10,
                   help="how many top moments to list (default 10)")
    p.add_argument("--clip-seconds", type=int, default=30,
                   help="clip length in seconds (default 30)")
    p.add_argument("--cut", type=int, default=1,
                   help="rank to cut (1 = best moment); 0 = list only, do not cut "
                        "(default 1)")
    p.add_argument("--list-only", action="store_true",
                   help="only list the Top 10, do not cut")
    p.add_argument("--layout", choices=["crop", "facecam"], default="crop",
                   help="crop = plain 9:16 center crop (works for any video); "
                        "facecam = facecam on top, main video below -- optional, "
                        "only use it when the video has a facecam (default crop)")
    p.add_argument("--cam", choices=["auto", "tl", "tr", "bl", "br"],
                   default="auto", help="facecam position (default auto)")
    p.add_argument("--cam-zoom", type=float, default=CAM_ZOOM_DEFAULT,
                   help=f"facecam zoom (default {CAM_ZOOM_DEFAULT})")
    p.add_argument("--height", type=int, default=720,
                   help="output height in pixels (default 720)")
    p.add_argument("--aspect", default="9:16",
                   help="output aspect ratio (default 9:16)")
    p.add_argument("--model", default="base",
                   help="whisper model for --transcribe (default base)")
    p.add_argument("--language", default="",
                   help="force whisper/transcript language, e.g. en")
    p.add_argument("--crf", type=int, default=23,
                   help="ffmpeg CRF quality 0-51 (default 23)")
    p.add_argument("--preset", default="veryfast",
                   help="ffmpeg encoding preset (default veryfast)")
    p.add_argument("--transcript", default=None,
                   help="path to an .srt transcript file to use for scoring/captions")
    p.add_argument("--transcribe", action="store_true",
                   help="transcribe the full audio with Whisper when no transcript "
                        "is found (slow for long videos)")
    p.add_argument("--no-whisper", action="store_true",
                   help="skip captions (still cuts the clip)")
    p.add_argument("--no-hook", action="store_true",
                   help="do not burn hook text on the clip")
    p.add_argument("--out-dir", default="clips",
                   help="clip directory (default clips)")
    p.add_argument("--work-dir", default="work",
                   help="working directory for audio/transcript (default work)")
    p.add_argument("--log-dir", default="logs",
                   help="log directory (default logs)")
    p.add_argument("--ffmpeg", dest="ffmpeg_bin", default=None,
                   help="path to ffmpeg")
    p.add_argument("--ffprobe", dest="ffprobe_bin", default=None,
                   help="path to ffprobe")
    p.add_argument("--whisper", dest="whisper_bin", default=None,
                   help="path to whisper")
    return p


def resolve_binary(explicit, name):
    if explicit:
        if not os.path.exists(explicit):
            raise SystemExit(f"error: --{name} path not found: {explicit!r}")
        return explicit
    found = shutil.which(name)
    if found:
        return found
    return None


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    args.ffmpeg = resolve_binary(args.ffmpeg_bin, "ffmpeg")
    if not args.ffmpeg:
        raise SystemExit("error: ffmpeg not found -- install it or pass --ffmpeg PATH")
    args.ffprobe = resolve_binary(args.ffprobe_bin, "ffprobe")
    if not args.ffprobe:
        raise SystemExit("error: ffprobe not found -- install ffmpeg (it ships together)")
    args.whisper = resolve_binary(args.whisper_bin, "whisper")
    if args.transcribe and not args.whisper:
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
        audio = extract_audio(Path(source), workdir)
        transcript = get_transcript(source, "", workdir, args.transcript)
    else:
        log(f"[vod] {detect_platform(source)} video: {source}")
        info = get_info(source)
        duration = float(info.get("duration") or 0)
        if duration <= 0:
            raise SystemExit("error: could not read video duration")
        log(f"[vod] {info.get('title', '')[:80]} ({fmt_time(duration)})")
        audio = download_audio(source, workdir)
        transcript = get_transcript(source, extract_video_id(source),
                                    workdir, args.transcript)
    if not transcript and args.transcribe:
        transcript = transcribe_audio(args.whisper, audio, workdir,
                                      args.model, args.language)
    if not transcript:
        log("[vod] no transcript found -- scoring by loudness only")
    args._transcript = transcript

    loudness = loudness_per_window(audio, duration, window=args.clip_seconds)
    moments = score_moments(duration, loudness, transcript,
                            clip_seconds=args.clip_seconds, top_n=args.top)
    if not moments:
        log("[vod] no moments found")
        return 1
    print(f"\nTop {len(moments)} moments ({fmt_time(duration)} video):")
    for m in moments:
        # Truncate the preview at a word boundary so the GUI card never
        # ends mid-word ("look at t").
        preview = m['text'][:80]
        if len(m['text']) > 80:
            preview = preview.rsplit(" ", 1)[0] + "…"
        print(f"  #{m['rank']:>2}  {fmt_time(m['start_seconds'])}  "
              f"score {m['score']:>3}  {m['reason']}  |  {preview}")

    if args.list_only or args.cut == 0:
        return 0
    pick = next((m for m in moments if m["rank"] == args.cut), moments[0])
    log(f"[vod] cutting #{pick['rank']} at {fmt_time(pick['start_seconds'])} "
        f"(score {pick['score']}) -- hook: {pick['hook']}")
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
