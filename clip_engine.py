#!/usr/bin/env python3
"""clip_engine: shared clip-cutting engine for Clip Watcher.

Used by both modes of the one unified app:
  * Live mode  -- clip_watcher.py (record a live stream, clip chat spikes)
  * VOD mode   -- vod_clipper.py (find the best moments in an uploaded video)

Extracted verbatim from clip_watcher.py (Phase 1 refactor). No behaviour
change: same functions, same defaults, same ffmpeg filters.

Copyright (c) 2025 Ankur Yadav.
Licensed under CC BY-NC 4.0; see LICENSE.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

CAM_CORNER_MARGIN = 0.35


CAM_DIVIDER_PX = 4


CAM_FACE_SCALE = 2.2


CAM_ZOOM_MIN = 0.7


CAM_ZOOM_MAX = 1.5


CAM_ZOOM_DEFAULT = 1.0


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def _cam_model_path():
    """Where the YuNet face-detection model lives.

    Dev: next to the code in assets/ (unchanged). Frozen single-file
    exe: the provisioned models folder under %LOCALAPPDATA% — the
    onefile bundle unpacks to a throwaway temp dir each launch, so a
    model stored next to the code would not survive. An explicit
    CLIP_WATCHER_CAM_MODEL path always wins.
    """
    override = os.environ.get("CLIP_WATCHER_CAM_MODEL")
    if override:
        return override
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ClipWatcher", "models",
                            "face_detection_yunet_2023mar.onnx")
    return os.path.join(ASSETS, "face_detection_yunet_2023mar.onnx")


CAM_MODEL = _cam_model_path()


CAM_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)


CAM_ASPECT = 1.125


def no_window():
    return {"creationflags": CREATE_NO_WINDOW} if CREATE_NO_WINDOW else {}


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def build_vf(aspect="9:16", height=1920):
    aw, ah = (int(part) for part in aspect.split(":"))
    vf = (
        f"crop=w='min(iw,ih*{aw}/{ah})':h='min(ih,iw*{ah}/{aw})'"
        f":x='(iw-ow)/2':y='(ih-oh)/2'"
    )
    if height:
        width = int(round(height * aw / ah / 2)) * 2
        vf += f",scale={width}:{height}:flags=lanczos"
    else:
        vf += ",scale=trunc(iw/2)*2:trunc(ih/2)*2"
    return vf + ",setsar=1"


def srt_to_ass(srt_path, ass_path, video_width=1080, cam_h=768):
    """Convert Whisper's word-highlighted SRT to ASS with timed word emphasis."""
    import re as _re

    def ts_to_cs(ts):
        """SRT timestamp -> centiseconds."""
        h, m, s_ms = ts.strip().split(":")
        s, ms = s_ms.replace(",", ".").split(".")
        return (int(h)*3600 + int(m)*60 + int(s)) * 100 + int(ms) // 10

    def cs_to_ass(cs):
        h = cs // 360000; cs %= 360000
        m = cs // 6000;   cs %= 6000
        s = cs // 100;    cs %= 100
        return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

    with open(srt_path, encoding="utf-8", errors="replace") as f:
        raw = f.read()

    # parse SRT blocks
    blocks = []
    for block in _re.split(r"\n{2,}", raw.strip()):
        lines = block.strip().splitlines()
        if len(lines) < 2:
            continue
        m = _re.match(r"(\S+)\s*-->\s*(\S+)", lines[1] if lines[0].isdigit() else lines[0])
        if not m:
            continue
        start_cs = ts_to_cs(m.group(1))
        end_cs   = ts_to_cs(m.group(2))
        text = " ".join(lines[2:] if lines[0].isdigit() else lines[1:]).strip()
        if text:
            blocks.append((start_cs, end_cs, text))

    # ASS header — captions centered at the cam/game boundary
    margin_v = cam_h  # vertical position = bottom of cam strip
    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {video_width}
PlayResY: 1920
WrapStyle: 1

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,Strikeout,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Default,Arial,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,4,0,2,20,20,{margin_v},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""

    lines_out = []
    for start_cs, end_cs, text in blocks:
        active_word = _re.search(r"<u>(.*?)</u>", text, flags=_re.IGNORECASE)
        if active_word:
            text = _re.sub(
                r"<u>(.*?)</u>",
                r"{\\1c&H00FFFFFF&\\3c&HFF0080&\\bord4\\shad0}\1{\\rDefault}",
                text,
                flags=_re.IGNORECASE,
            )
        text = _re.sub(r"<[^>]+>", "", text).strip()
        if not text:
            continue
        lines_out.append(
            "Dialogue: 0," + cs_to_ass(start_cs) + "," + cs_to_ass(end_cs) +
            ",Default,,0,0,0,," + text
        )

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_header)
        f.write("\n".join(lines_out) + "\n")


def burn_captions(ffmpeg, clip, srt, out, log_path, cam_h=768, crf=23, preset="veryfast"):
    """Burn word-by-word ASS captions into the clip."""
    import tempfile as _tmp
    ass = _tmp.mktemp(suffix=".ass")
    try:
        srt_to_ass(srt, ass, video_width=1080, cam_h=cam_h)
        ass_escaped = ass.replace("\\", "/").replace(":", "\\:")
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", clip,
            "-vf", f"subtitles='{ass_escaped}'",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-c:a", "copy",
            "-movflags", "+faststart",
            out,
        ]
        with open(log_path, "ab") as logf:
            rc = subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT,
                                 **no_window())
        return rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0
    finally:
        with contextlib.suppress(OSError):
            os.remove(ass)


def probe_duration(ffprobe, path):
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            stderr=subprocess.DEVNULL, timeout=20, text=True, **no_window())
        return float(out.strip())
    except Exception:
        return 0.0


def build_facecam_filter(rect, aspect="9:16", height=1920):
    """Cam top 40%, gameplay bottom 60% — both crop-fill, no black bars.
    Game gets a sharpening pass. Captions are burned in separately via burn_captions().
    """
    aw, ah = (int(part) for part in aspect.split(":"))
    width = int(round(height * aw / ah / 2)) * 2
    cam_h  = int(height * 0.40) // 2 * 2   # 768 px at 1920
    game_h = height - cam_h                 # 1152 px at 1920
    divider_y = cam_h - CAM_DIVIDER_PX // 2
    x, y, cw, ch = rect
    return (
        "[0:v]split=2[f][g];"
        # facecam: crop detected region → scale+crop to fill top 40%
        f"[f]crop={cw}:{ch}:{x}:{y},"
        f"scale={width}:{cam_h}:force_original_aspect_ratio=increase,"
        f"crop={width}:{cam_h},setsar=1[fc];"
        # gameplay: scale+crop to fill bottom 60%, then sharpen
        f"[g]scale={width}:{game_h}:force_original_aspect_ratio=increase,"
        f"crop={width}:{game_h},"
        f"unsharp=lx=3:ly=3:la=0.8:cx=3:cy=3:ca=0.4,setsar=1[gp];"
        "[fc][gp]vstack=inputs=2,"
        f"drawbox=x=0:y={divider_y}:w={width}:h={CAM_DIVIDER_PX}:"
        "color=black@0.65:t=fill,setsar=1,format=yuv420p[out]"
    )


def probe_size(ffprobe, path):
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
            stderr=subprocess.DEVNULL, timeout=20, text=True, **no_window())
        line = next((ln for ln in out.splitlines() if ln.strip()), "")
        width, height = line.split(",")[:2]
        return int(width), int(height)
    except Exception:
        return 0, 0


def manual_cam_rect(corner, width, height, zoom=CAM_ZOOM_DEFAULT):
    if corner == "auto" or not width or not height:
        return None
    cw = int(width * 0.38 / zoom) // 2 * 2
    ch = int(cw / CAM_ASPECT) // 2 * 2
    if ch > height:
        ch = height // 2 * 2
    x = 0 if corner in ("tl", "bl") else width - cw
    y = 0 if corner in ("tl", "tr") else height - ch
    return x, y, cw, ch


def _face_is_in_corner(x, y, face_width, face_height, frame_width, frame_height):
    center_x = x + face_width / 2
    center_y = y + face_height / 2
    return (
        min(center_x, frame_width - center_x) <= frame_width * CAM_CORNER_MARGIN
        and min(center_y, frame_height - center_y) <= frame_height * CAM_CORNER_MARGIN
    )


def _best_facecam_candidate(candidates):
    corner_candidates = [
        candidate for candidate in candidates
        if _face_is_in_corner(*candidate[1:5], *candidate[5:7])
    ]
    return max(corner_candidates or candidates, key=lambda candidate: candidate[0], default=None)


def _facecam_rect_from_face(fx, fy, fw, fh, width, height,
                            face_scale=CAM_FACE_SCALE):
    cx, cy = fx + fw / 2, fy + fh / 2
    box_h = min(float(height), fh * face_scale)
    box_w = min(float(width), box_h * CAM_ASPECT)
    box_h = min(float(height), box_w / CAM_ASPECT)
    bw = int(box_w) // 2 * 2
    bh = int(box_h) // 2 * 2
    x = int(min(max(0.0, cx - box_w / 2), width - bw))
    y = int(min(max(0.0, cy - fh * 0.9), height - bh))
    return x, y, bw, bh


def _ensure_cam_model():
    """Download the YuNet face-detection model if it is not present."""
    if os.path.exists(CAM_MODEL):
        return True
    try:
        import urllib.request
        os.makedirs(os.path.dirname(CAM_MODEL), exist_ok=True)
        log(f"[clip] downloading face-detection model from opencv_zoo ...")
        urllib.request.urlretrieve(CAM_MODEL_URL, CAM_MODEL)
        log(f"[clip] model saved to {CAM_MODEL}")
        return True
    except Exception as exc:
        log(f"[clip] could not download model: {exc} -- using 9:16 crop")
        return False


def detect_cam(ffmpeg, ffprobe, src, duration, log_path,
               face_scale=CAM_FACE_SCALE):
    if not _ensure_cam_model():
        return None
    try:
        os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
        import cv2
    except ImportError:
        log("[clip] facecam: opencv missing -- pip install opencv-python-headless")
        return None

    width, height = probe_size(ffprobe, src)
    if not width or not height:
        return None
    detector = cv2.FaceDetectorYN_create(CAM_MODEL, "", (640, 360), 0.6, 0.3, 5000)
    candidates = []
    with tempfile.TemporaryDirectory(prefix="clipcam-") as tmp:
        pattern = os.path.join(tmp, "f%02d.jpg")
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-sseof", f"-{duration}", "-i", src, "-t", f"{duration}",
               "-vf", "fps=1/5,scale=640:-2", "-frames:v", "8", pattern]
        with open(log_path, "ab") as logf:
            subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT,
                            **no_window())
        for name in sorted(os.listdir(tmp)):
            img = cv2.imread(os.path.join(tmp, name))
            if img is None:
                continue
            sh, sw = img.shape[:2]
            detector.setInputSize((sw, sh))
            _, faces = detector.detect(img)
            if faces is None:
                continue
            for face in faces:
                fx, fy, fw, fh = face[:4]
                area = fw * fh
                candidates.append((area, fx, fy, fw, fh, sw, sh))

    best = _best_facecam_candidate(candidates)
    if best is None:
        log("[clip] facecam: no face found, using 9:16 crop "
            "(set the camera corner manually if this keeps happening)")
        return None
    _, fx, fy, fw, fh, sw, sh = best
    sx, sy = width / sw, height / sh
    fx, fy, fw, fh = fx * sx, fy * sy, fw * sx, fh * sy
    x, y, bw, bh = _facecam_rect_from_face(
        fx, fy, fw, fh, width, height, face_scale=face_scale)
    log(f"[clip] facecam: face at {x},{y} {bw}x{bh} (source {width}x{height})")
    return x, y, bw, bh


def ffmpeg_cut(ffmpeg, seek, src, out, duration, vf, log_path,
               filter_complex=None, crf=23, preset="veryfast"):
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        *seek, "-i", src, "-t", f"{duration:.3f}",
    ]
    if filter_complex:
        cmd += ["-filter_complex", filter_complex, "-map", "[out]"]
    else:
        cmd += ["-vf", vf, "-map", "0:v:0"]
    cmd += [
        "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        out,
    ]
    with open(log_path, "ab") as logf:
        rc = subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT,
                             **no_window())
    return rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0


def _detect_device():
    """Return 'cuda' if a CUDA GPU is available, else 'cpu'."""
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


def _cleanup_rec(rec_dir, keep_bytes=2 * 1024 ** 3, exclude=None):
    """Delete oldest completed .ts files while preserving the active recording."""
    excluded = (
        os.path.normcase(os.path.abspath(exclude))
        if exclude is not None else None
    )
    try:
        names = os.listdir(rec_dir)
    except OSError as exc:
        log(f"[rec] could not list recordings in {rec_dir}: {exc}")
        return

    files = []
    for name in names:
        path = os.path.join(rec_dir, name)
        if not name.lower().endswith(".ts") or os.path.normcase(os.path.abspath(path)) == excluded:
            continue
        try:
            stat = os.stat(path)
        except OSError as exc:
            log(f"[rec] could not inspect {path}: {exc}")
            continue
        if os.path.isfile(path):
            files.append((path, stat.st_mtime, stat.st_size))

    files.sort(key=lambda item: item[1])
    total = sum(size for _, _, size in files)
    for path, _, size in files:
        if total <= keep_bytes:
            break
        try:
            os.remove(path)
        except OSError as exc:
            log(f"[rec] could not delete old recording {path}: {exc}")
            continue
        total -= size
        log(f"[rec] deleted old recording {os.path.basename(path)} "
            f"(freed {size // 1024 // 1024} MB)")


def transcribe(whisper, clip, args):
    device = _detect_device()
    cmd = [whisper, clip, "--model", args.model,
           "--device", device,
           "--word_timestamps", "True",
           "--highlight_words", "True",
           "--output_format", "srt", "--output_dir", args.clips_dir]
    if args.language:
        cmd += ["--language", args.language]
    if device == "cuda":
        log(f"[whisper] using GPU (CUDA)")
    else:
        log(f"[whisper] using CPU")
    log_path = os.path.join(args.log_dir, "whisper.log")
    with open(log_path, "ab") as logf:
        rc = subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT,
                             **no_window())
    srt = os.path.join(args.clips_dir, os.path.splitext(os.path.basename(clip))[0] + ".srt")
    if rc != 0 or not os.path.exists(srt):
        log(f"[whisper] failed for {os.path.basename(clip)} (see {log_path})")
        return
    log(f"[whisper] subtitles -> {srt}")
    # burn word-by-word captions into the clip
    if args.layout == "facecam":
        aw, ah = (int(p) for p in args.aspect.split(":"))
        width = int(round(args.height * aw / ah / 2)) * 2
        cam_h = int(args.height * 0.40) // 2 * 2
        burned = clip.replace(".mp4", "-cap.mp4")
        ffmpeg_log = os.path.join(args.log_dir, "ffmpeg.log")
        ok = burn_captions(args.ffmpeg, clip, srt, burned, ffmpeg_log,
                            cam_h=cam_h, crf=args.crf, preset=args.preset)
        if ok:
            with contextlib.suppress(OSError):
                os.replace(burned, clip)
            log(f"[whisper] captions burned into {os.path.basename(clip)}")
        else:
            with contextlib.suppress(OSError):
                os.remove(burned)
            log(f"[whisper] caption burn failed, keeping plain clip")


def notify_clip(clip_path, webhook_url):
    if not webhook_url:
        return
    import json

    payload = json.dumps({
        "content": f"New clip saved: {os.path.basename(clip_path)}"
    }).encode("utf-8")
    request = urllib.request.Request(
        webhook_url, data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            if not 200 <= response.status < 300:
                raise urllib.error.URLError(f"unexpected HTTP status {response.status}")
    except (OSError, urllib.error.URLError, ValueError) as exc:
        log(f"[notify] Discord webhook failed: {exc}")
        return
    log(f"[notify] sent clip notification for {os.path.basename(clip_path)}")
