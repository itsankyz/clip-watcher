#!/usr/bin/env python3
"""clip_engine: shared clip-cutting engine for Clip Watcher.

Used by both modes of the one unified app:
  * Live mode  -- clip_watcher.py (record a live stream, clip chat spikes)
  * VOD mode   -- vod_clipper.py (find the best moments in an uploaded video)

Copyright (c) 2025 Ankur Yadav.
Licensed under CC BY-NC 4.0; see LICENSE.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CAM_CORNER_MARGIN = 0.35
CAM_DIVIDER_PX = 4
CAM_FACE_SCALE = 2.2
CAM_ZOOM_MIN = 0.7
CAM_ZOOM_MAX = 1.5
CAM_ZOOM_DEFAULT = 1.0
CAM_ASPECT = 1.125

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

CAM_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)

_ENCODER_CACHE: dict[str, str] = {}
_ENCODER_LOCK = threading.Lock()
_LOG_LOCK = threading.Lock()


def _default_tools_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "ClipWatcher", "tools")


def _cam_model_path() -> str:
    """Where the YuNet face-detection model lives."""
    override = os.environ.get("CLIP_WATCHER_CAM_MODEL")
    if override:
        return override
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ClipWatcher", "models", "face_detection_yunet_2023mar.onnx")
    return os.path.join(ASSETS, "face_detection_yunet_2023mar.onnx")


CAM_MODEL = _cam_model_path()


def no_window() -> dict[str, int]:
    return {"creationflags": CREATE_NO_WINDOW} if CREATE_NO_WINDOW else {}


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def open_rotating_log(log_path: str, max_bytes: int = 10 * 1024 * 1024, backups: int = 3):
    """Open log_path in binary append mode, rotating if it exceeds max_bytes."""
    parent = os.path.dirname(os.path.abspath(log_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _LOG_LOCK:
        try:
            if os.path.exists(log_path) and os.path.getsize(log_path) >= max_bytes:
                for idx in range(backups - 1, 0, -1):
                    src = f"{log_path}.{idx}"
                    dst = f"{log_path}.{idx + 1}"
                    if os.path.exists(src):
                        os.replace(src, dst)
                os.replace(log_path, f"{log_path}.1")
        except OSError:
            pass
    return open(log_path, "ab")


def resolve_binary(explicit: str | None, name: str, siblings: tuple[str, ...] = ()) -> str | None:
    """Resolve an external tool path across explicit flag, PATH, executable dir, tools dir, and siblings."""
    if explicit:
        if not os.path.exists(explicit):
            raise SystemExit(f"error: --{name} path not found: {explicit!r}")
        return explicit
    found = shutil.which(name)
    if found:
        return found
    here = os.path.dirname(os.path.abspath(sys.executable))
    tools = _default_tools_dir()
    for base_dir in (here, tools):
        for suffix in (".exe", ""):
            candidate = os.path.join(base_dir, name + suffix)
            if os.path.exists(candidate):
                return candidate
    for candidate in siblings:
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def aspect_dimensions(aspect: str = "9:16", height: int = 1920) -> tuple[int, int]:
    aw, ah = (int(part) for part in aspect.split(":"))
    h = int(height) if height else 1920
    w = max(2, int(round(h * aw / ah / 2)) * 2)
    h = max(2, (h // 2) * 2)
    return w, h


def detect_video_encoder(ffmpeg: str) -> str:
    """Detect the fastest working H.264 encoder, falling back safely to libx264."""
    override = os.environ.get("CLIP_WATCHER_ENCODER", "").strip()
    if override and override != "auto":
        return override

    with _ENCODER_LOCK:
        cached = _ENCODER_CACHE.get(ffmpeg)
        if cached:
            return cached

        chosen = "libx264"
        try:
            enc_list = subprocess.check_output(
                [ffmpeg, "-hide_banner", "-encoders"],
                stderr=subprocess.DEVNULL,
                timeout=10,
                text=True,
                **no_window(),
            )
            for candidate in ("h264_nvenc", "h264_qsv", "h264_amf"):
                if candidate not in enc_list:
                    continue
                probe = subprocess.run(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=black:s=128x128:d=0.1",
                        "-frames:v",
                        "1",
                        "-c:v",
                        candidate,
                        "-f",
                        "null",
                        "-",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    **no_window(),
                )
                if probe.returncode == 0:
                    chosen = candidate
                    break
        except (OSError, subprocess.SubprocessError):
            chosen = "libx264"

        _ENCODER_CACHE[ffmpeg] = chosen
        return chosen


def video_encoder_args(ffmpeg: str, crf: int = 23, preset: str = "veryfast") -> list[str]:
    """Return ffmpeg video encoder flags tailored to the active encoder."""
    encoder = detect_video_encoder(ffmpeg)
    if encoder == "h264_nvenc":
        nv_preset = {
            "ultrafast": "p1",
            "superfast": "p2",
            "veryfast": "p3",
            "faster": "p4",
            "fast": "p4",
            "medium": "p5",
            "slow": "p6",
            "slower": "p7",
            "veryslow": "p7",
        }.get(preset, "p4")
        return ["-c:v", "h264_nvenc", "-preset", nv_preset, "-rc", "vbr", "-cq", str(crf)]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "faster", "-global_quality", str(crf)]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-rc", "cqp", "-qp_i", str(crf), "-qp_p", str(crf)]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]


def build_vf(aspect: str = "9:16", height: int = 1920) -> str:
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


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def srt_to_ass(
    srt_path: str,
    ass_path: str,
    video_width: int = 1080,
    cam_h: int = 768,
    video_height: int = 1920,
) -> None:
    """Convert Whisper's word-highlighted SRT to ASS with resolution-aware styling."""

    def ts_to_cs(ts: str) -> int:
        parts = ts.strip().replace(",", ".").split(":")
        if len(parts) == 3:
            h, m, s_ms = parts
        elif len(parts) == 2:
            h = "0"
            m, s_ms = parts
        else:
            raise ValueError(f"invalid SRT timestamp: {ts!r}")
        if "." in s_ms:
            s_str, ms_str = s_ms.split(".", 1)
            ms = int((ms_str + "000")[:3])
        else:
            s_str, ms = s_ms, 0
        return (int(h) * 3600 + int(m) * 60 + int(s_str)) * 100 + ms // 10

    def cs_to_ass(cs: int) -> str:
        cs = max(0, cs)
        h = cs // 360000
        cs %= 360000
        m = cs // 6000
        cs %= 6000
        s = cs // 100
        cs %= 100
        return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

    with open(srt_path, encoding="utf-8", errors="replace") as f:
        raw = f.read()

    blocks: list[tuple[int, int, str]] = []
    for block in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_idx = 1 if lines[0].isdigit() and len(lines) >= 2 else 0
        m = re.match(r"(\S+)\s*-->\s*(\S+)", lines[ts_idx])
        if not m:
            continue
        try:
            start_cs = ts_to_cs(m.group(1))
            end_cs = ts_to_cs(m.group(2))
        except ValueError:
            continue
        text = " ".join(lines[ts_idx + 1 :]).strip()
        if text:
            blocks.append((start_cs, end_cs, text))

    vh = max(2, int(video_height))
    vw = max(2, int(video_width))
    scale = vh / 1920.0
    font_size = max(24, int(round(72 * scale)))
    outline = max(2, int(round(4 * scale)))
    margin_lr = max(12, int(round(20 * scale)))
    margin_v = int(cam_h) if cam_h and cam_h > 0 else max(40, int(round(vh * 0.14)))

    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {vw}
PlayResY: {vh}
WrapStyle: 1

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,Strikeout,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Default,Arial,{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,{outline},0,2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""

    lines_out: list[str] = []
    for start_cs, end_cs, text in blocks:
        # Preserve <u>active</u> tags while escaping ASS special characters around them.
        parts: list[str] = []
        pos = 0
        for match in re.finditer(r"<u>(.*?)</u>", text, flags=re.IGNORECASE):
            before = re.sub(r"<[^>]+>", "", text[pos : match.start()])
            if before:
                parts.append(_escape_ass_text(before))
            word = _escape_ass_text(re.sub(r"<[^>]+>", "", match.group(1)))
            parts.append(
                rf"{{\1c&H00FFFFFF&\3c&HFF0080&\bord{outline}\shad0}}{word}{{\rDefault}}"
            )
            pos = match.end()
        tail = re.sub(r"<[^>]+>", "", text[pos:])
        if tail:
            parts.append(_escape_ass_text(tail))
        rendered = "".join(parts).strip()
        if not rendered:
            continue
        lines_out.append(f"Dialogue: 0,{cs_to_ass(start_cs)},{cs_to_ass(end_cs)},Default,,0,0,0,,{rendered}")

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_header)
        if lines_out:
            f.write("\n".join(lines_out) + "\n")


def burn_captions(
    ffmpeg: str,
    clip: str,
    srt: str,
    out: str,
    log_path: str,
    cam_h: int = 768,
    crf: int = 23,
    preset: str = "veryfast",
    ffprobe: str | None = None,
    video_width: int | None = None,
    video_height: int | None = None,
) -> bool:
    """Burn word-by-word ASS captions into the clip."""
    if (video_width is None or video_height is None) and ffprobe:
        pw, ph = probe_size(ffprobe, clip)
        if pw and ph:
            video_width = video_width or pw
            video_height = video_height or ph
    vw = video_width or 1080
    vh = video_height or 1920

    fd, ass = tempfile.mkstemp(suffix=".ass")
    os.close(fd)
    try:
        srt_to_ass(srt, ass, video_width=vw, cam_h=cam_h, video_height=vh)
        ass_escaped = ass.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            clip,
            "-vf",
            f"subtitles='{ass_escaped}'",
            *video_encoder_args(ffmpeg, crf=crf, preset=preset),
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            out,
        ]
        with open_rotating_log(log_path) as logf:
            rc = subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT, **no_window())
        return rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0
    finally:
        with contextlib.suppress(OSError):
            os.remove(ass)


def probe_duration(ffprobe: str, path: str) -> float:
    try:
        out = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                path,
            ],
            stderr=subprocess.DEVNULL,
            timeout=20,
            text=True,
            **no_window(),
        )
        return float(out.strip())
    except Exception:
        return 0.0


def build_facecam_filter(rect: tuple[int, int, int, int], aspect: str = "9:16", height: int = 1920) -> str:
    """Cam top 40%, gameplay bottom 60% — both crop-fill, no black bars."""
    aw, ah = (int(part) for part in aspect.split(":"))
    width = int(round(height * aw / ah / 2)) * 2
    cam_h = int(height * 0.40) // 2 * 2
    game_h = height - cam_h
    divider_y = cam_h - CAM_DIVIDER_PX // 2
    x, y, cw, ch = rect
    return (
        "[0:v]split=2[f][g];"
        f"[f]crop={cw}:{ch}:{x}:{y},"
        f"scale={width}:{cam_h}:force_original_aspect_ratio=increase,"
        f"crop={width}:{cam_h},setsar=1[fc];"
        f"[g]scale={width}:{game_h}:force_original_aspect_ratio=increase,"
        f"crop={width}:{game_h},"
        f"unsharp=lx=3:ly=3:la=0.8:cx=3:cy=3:ca=0.4,setsar=1[gp];"
        "[fc][gp]vstack=inputs=2,"
        f"drawbox=x=0:y={divider_y}:w={width}:h={CAM_DIVIDER_PX}:"
        "color=black@0.65:t=fill,setsar=1,format=yuv420p[out]"
    )


def probe_size(ffprobe: str, path: str) -> tuple[int, int]:
    try:
        out = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0",
                path,
            ],
            stderr=subprocess.DEVNULL,
            timeout=20,
            text=True,
            **no_window(),
        )
        line = next((ln for ln in out.splitlines() if ln.strip()), "")
        width, height = line.split(",")[:2]
        return int(width), int(height)
    except Exception:
        return 0, 0


def manual_cam_rect(
    corner: str, width: int, height: int, zoom: float = CAM_ZOOM_DEFAULT
) -> tuple[int, int, int, int] | None:
    if corner == "auto" or not width or not height:
        return None
    cw = int(width * 0.38 / zoom) // 2 * 2
    ch = int(cw / CAM_ASPECT) // 2 * 2
    if ch > height:
        ch = height // 2 * 2
    x = 0 if corner in ("tl", "bl") else width - cw
    y = 0 if corner in ("tl", "tr") else height - ch
    return x, y, cw, ch


def _face_is_in_corner(
    x: float,
    y: float,
    face_width: float,
    face_height: float,
    frame_width: float,
    frame_height: float,
) -> bool:
    center_x = x + face_width / 2
    center_y = y + face_height / 2
    return (
        min(center_x, frame_width - center_x) <= frame_width * CAM_CORNER_MARGIN
        and min(center_y, frame_height - center_y) <= frame_height * CAM_CORNER_MARGIN
    )


def _best_facecam_candidate(candidates):
    corner_candidates = [
        candidate
        for candidate in candidates
        if _face_is_in_corner(*candidate[1:5], *candidate[5:7])
    ]
    return max(corner_candidates or candidates, key=lambda candidate: candidate[0], default=None)


def _facecam_rect_from_face(
    fx: float,
    fy: float,
    fw: float,
    fh: float,
    width: int,
    height: int,
    face_scale: float = CAM_FACE_SCALE,
) -> tuple[int, int, int, int]:
    cx, cy = fx + fw / 2, fy + fh / 2
    box_h = min(float(height), fh * face_scale)
    box_w = min(float(width), box_h * CAM_ASPECT)
    box_h = min(float(height), box_w / CAM_ASPECT)
    bw = int(box_w) // 2 * 2
    bh = int(box_h) // 2 * 2
    x = int(min(max(0.0, cx - box_w / 2), width - bw))
    y = int(min(max(0.0, cy - fh * 0.9), height - bh))
    return x, y, bw, bh


def _ensure_cam_model() -> bool:
    """Download the YuNet face-detection model if it is not present."""
    if os.path.exists(CAM_MODEL):
        return True
    try:
        os.makedirs(os.path.dirname(CAM_MODEL), exist_ok=True)
        log("[clip] downloading face-detection model from opencv_zoo ...")
        urllib.request.urlretrieve(CAM_MODEL_URL, CAM_MODEL)
        log(f"[clip] model saved to {CAM_MODEL}")
        return True
    except Exception as exc:
        log(f"[clip] could not download model: {exc} -- using 9:16 crop")
        return False


def detect_cam(
    ffmpeg: str,
    ffprobe: str,
    src: str,
    duration: float,
    log_path: str,
    face_scale: float = CAM_FACE_SCALE,
    seek_start: float | None = None,
) -> tuple[int, int, int, int] | None:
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
    if seek_start is not None:
        seek_args = ["-ss", f"{max(0.0, seek_start):.3f}"]
    else:
        total_dur = probe_duration(ffprobe, src)
        seek_args = (
            ["-ss", f"{max(0.0, total_dur - duration):.3f}"]
            if total_dur > 0
            else ["-sseof", f"-{duration}"]
        )

    detector = cv2.FaceDetectorYN_create(CAM_MODEL, "", (640, 360), 0.6, 0.3, 5000)
    candidates = []
    with tempfile.TemporaryDirectory(prefix="clipcam-") as tmp:
        pattern = os.path.join(tmp, "f%02d.jpg")
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-skip_frame",
            "nokey",
            *seek_args,
            "-i",
            src,
            "-t",
            f"{duration}",
            "-vf",
            "scale=640:-2",
            "-vsync",
            "vfr",
            "-frames:v",
            "6",
            pattern,
        ]
        with open_rotating_log(log_path) as logf:
            subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT, **no_window())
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
        log(
            "[clip] facecam: no face found, using 9:16 crop "
            "(set the camera corner manually if this keeps happening)"
        )
        return None
    _, fx, fy, fw, fh, sw, sh = best
    sx, sy = width / sw, height / sh
    fx, fy, fw, fh = fx * sx, fy * sy, fw * sx, fh * sy
    x, y, bw, bh = _facecam_rect_from_face(fx, fy, fw, fh, width, height, face_scale=face_scale)
    log(f"[clip] facecam: face at {x},{y} {bw}x{bh} (source {width}x{height})")
    return x, y, bw, bh


def ffmpeg_cut(
    ffmpeg: str,
    seek: list[str],
    src: str,
    out: str,
    duration: float,
    vf: str,
    log_path: str,
    filter_complex: str | None = None,
    crf: int = 23,
    preset: str = "veryfast",
    extra_vf: str | None = None,
) -> bool:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *seek,
        "-i",
        src,
        "-t",
        f"{duration:.3f}",
    ]
    if filter_complex:
        if extra_vf:
            fc = filter_complex.replace("[out]", "[base]")
            fc += f";[base]{extra_vf}[out]"
        else:
            fc = filter_complex
        cmd += ["-filter_complex", fc, "-map", "[out]"]
    else:
        full_vf = f"{vf},{extra_vf}" if extra_vf else vf
        cmd += ["-vf", full_vf, "-map", "0:v:0"]
    cmd += [
        "-map",
        "0:a:0?",
        *video_encoder_args(ffmpeg, crf=crf, preset=preset),
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        out,
    ]
    with open_rotating_log(log_path) as logf:
        rc = subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT, **no_window())
    return rc == 0 and os.path.exists(out) and os.path.getsize(out) > 0


def _detect_device() -> str:
    """Return 'cuda' if a CUDA GPU is available, else 'cpu'."""
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


def _cleanup_rec(rec_dir: str, keep_bytes: float = 2 * 1024**3, exclude: str | None = None) -> None:
    """Delete oldest completed .ts files while preserving the active recording."""
    excluded = os.path.normcase(os.path.abspath(exclude)) if exclude is not None else None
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
        log(f"[rec] deleted old recording {os.path.basename(path)} (freed {size // 1024 // 1024} MB)")


def _fmt_srt_ts(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _write_highlighted_srt(segments: list[dict], srt_path: str) -> None:
    """Write word-by-word <u>active</u> SRT blocks matching Whisper --highlight_words."""
    entries: list[str] = []
    idx = 1
    for seg in segments:
        words = seg.get("words") or []
        if not words:
            text = (seg.get("text") or "").strip()
            if text:
                entries.append(
                    f"{idx}\n{_fmt_srt_ts(seg['start'])} --> {_fmt_srt_ts(seg['end'])}\n{text}\n"
                )
                idx += 1
            continue
        tokens = [str(w.get("word", "")).strip() for w in words]
        for w_i, w in enumerate(words):
            w_start = float(w.get("start", seg["start"]))
            w_end = float(w.get("end", seg["end"]))
            if w_end <= w_start:
                continue
            rendered = " ".join(
                f"<u>{tok}</u>" if j == w_i else tok for j, tok in enumerate(tokens) if tok
            )
            if rendered:
                entries.append(f"{idx}\n{_fmt_srt_ts(w_start)} --> {_fmt_srt_ts(w_end)}\n{rendered}\n")
                idx += 1
    with open(srt_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(entries))


class WhisperSession:
    """Caches an in-process Whisper model across clips to avoid cold-start reload overhead."""

    def __init__(self) -> None:
        self._model = None
        self._model_name: str | None = None
        self._device: str | None = None
        self._backend: str | None = None  # "faster_whisper" | "whisper"

    def available(self) -> bool:
        import importlib.util

        return (
            importlib.util.find_spec("faster_whisper") is not None
            or importlib.util.find_spec("whisper") is not None
        )

    def _ensure_loaded(self, model_name: str, device: str) -> str:
        if self._model is not None and self._model_name == model_name and self._device == device:
            return self._backend or "whisper"

        try:
            from faster_whisper import WhisperModel

            compute = "float16" if device == "cuda" else "int8"
            self._model = WhisperModel(model_name, device=device, compute_type=compute)
            self._backend = "faster_whisper"
            self._model_name = model_name
            self._device = device
            return self._backend
        except ImportError:
            pass

        import whisper as _openai_whisper

        self._model = _openai_whisper.load_model(model_name, device=device)
        self._backend = "whisper"
        self._model_name = model_name
        self._device = device
        return self._backend

    def transcribe_to_srt(
        self, audio_or_clip: str, srt_path: str, model_name: str, language: str = ""
    ) -> bool:
        device = _detect_device()
        backend = self._ensure_loaded(model_name, device)
        lang = language or None
        if backend == "faster_whisper":
            seg_iter, _info = self._model.transcribe(
                audio_or_clip, language=lang, word_timestamps=True
            )
            segments = []
            for seg in seg_iter:
                words = [
                    {"word": w.word, "start": w.start, "end": w.end}
                    for w in (seg.words or [])
                ]
                segments.append(
                    {"start": seg.start, "end": seg.end, "text": seg.text, "words": words}
                )
        else:
            result = self._model.transcribe(
                audio_or_clip,
                language=lang,
                word_timestamps=True,
                fp16=(device == "cuda"),
            )
            segments = result.get("segments", [])
        _write_highlighted_srt(segments, srt_path)
        return os.path.exists(srt_path)


def transcribe(
    whisper: str | None, clip: str, args, session: WhisperSession | None = None
) -> None:
    device = _detect_device()
    log_path = os.path.join(args.log_dir, "whisper.log")
    srt = os.path.join(args.clips_dir, os.path.splitext(os.path.basename(clip))[0] + ".srt")
    log(f"[whisper] using {'GPU (CUDA)' if device == 'cuda' else 'CPU'}")

    ran_inprocess = False
    if session is not None and session.available():
        try:
            ok = session.transcribe_to_srt(clip, srt, args.model, getattr(args, "language", ""))
            ran_inprocess = ok
        except Exception as exc:
            with open_rotating_log(log_path) as logf:
                logf.write(f"in-process whisper failed ({exc}), falling back to CLI\n".encode())

    if not ran_inprocess:
        if not whisper:
            log(f"[whisper] failed for {os.path.basename(clip)} (whisper binary unavailable)")
            return
        cmd = [
            whisper,
            clip,
            "--model",
            args.model,
            "--device",
            device,
            "--word_timestamps",
            "True",
            "--highlight_words",
            "True",
            "--output_format",
            "srt",
            "--output_dir",
            args.clips_dir,
        ]
        if args.language:
            cmd += ["--language", args.language]
        with open_rotating_log(log_path) as logf:
            rc = subprocess.call(cmd, stdout=logf, stderr=subprocess.STDOUT, **no_window())
        if rc != 0 or not os.path.exists(srt):
            log(f"[whisper] failed for {os.path.basename(clip)} (see {log_path})")
            return

    log(f"[whisper] subtitles -> {srt}")
    video_width, video_height = aspect_dimensions(args.aspect, args.height)
    cam_h = (int(video_height * 0.40) // 2 * 2) if args.layout == "facecam" else 0
    burned = clip.replace(".mp4", "-cap.mp4")
    ffmpeg_log = os.path.join(args.log_dir, "ffmpeg.log")
    ok = burn_captions(
        args.ffmpeg,
        clip,
        srt,
        burned,
        ffmpeg_log,
        cam_h=cam_h,
        crf=args.crf,
        preset=args.preset,
        ffprobe=getattr(args, "ffprobe", None),
        video_width=video_width,
        video_height=video_height,
    )
    if ok:
        with contextlib.suppress(OSError):
            os.replace(burned, clip)
        log(f"[whisper] captions burned into {os.path.basename(clip)}")
    else:
        with contextlib.suppress(OSError):
            os.remove(burned)
        log("[whisper] caption burn failed, keeping plain clip")


def notify_clip(clip_path: str, webhook_url: str) -> None:
    if not webhook_url:
        return
    import json

    parsed = urllib.parse.urlsplit(webhook_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        log("[notify] ignoring invalid Discord webhook URL")
        return

    payload = json.dumps({"content": f"New clip saved: {os.path.basename(clip_path)}"}).encode("utf-8")
    request = urllib.request.Request(
        webhook_url,
        data=payload,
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
