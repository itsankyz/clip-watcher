#!/usr/bin/env python3
"""First-run provisioning for the frozen Clip Watcher exe.

The single-file exe (PyInstaller --onefile) contains only the app
itself — including streamlink, which runs in-process via
``ClipWatcher.exe --worker streamlink``. Everything else the app
needs to *work* installs on the device after install, into
``%LOCALAPPDATA%\\ClipWatcher``:

    tools/   ffmpeg.exe, ffprobe.exe, yt-dlp.exe
    models/  face_detection_yunet_2023mar.onnx  (YuNet face model)

Whisper is different: there is no standalone whisper binary to
download. The app shells out to a ``whisper`` command if one is on
PATH (``pip install openai-whisper``); if it is not there, clips are
still made, just without subtitles — that graceful fallback already
exists in clip_watcher.py. When a whisper binary IS present, setup
pre-downloads the selected model (it would otherwise download on
first clip anyway — see the repo README).

Rules this module follows:
  * Stdlib only — no third-party imports, so it works in the frozen
    exe and on a plain dev machine.
  * Never re-download what is already present and verified.
  * Downloads go to a ``.part`` file and are renamed into place only
    on success; a failed or interrupted download never leaves a
    half-written tool behind.
  * Nothing here raises out of ``ensure_missing`` per item: a failed
    item is reported with its error, the app still opens, and the
    Settings page offers Retry. The GUI runs this on a thread.
  * No invented URLs: ffmpeg comes from the same Gyan.dev essentials
    build the old fetch-ffmpeg.ps1 used, yt-dlp from its GitHub
    releases API, YuNet from the same opencv_zoo URL as
    assets/download_model.py (and clip_engine.CAM_MODEL_URL).
"""

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

FFMPEG_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
YTDLP_API_URL = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_NAME = "face_detection_yunet_2023mar.onnx"
YUNET_MIN_BYTES = 100_000  # the real file is ~1 MB; anything smaller is not it

# Whisper model files are ~150 MB (base) and larger for bigger models;
# the exact file is whatever the whisper CLI downloads on first use.
WHISPER_MODELS = ("tiny", "base", "small", "medium", "large")

USER_AGENT = "ClipWatcher/1.0.0 (first-run-setup)"


# ── locations ─────────────────────────────────────────────────────────────

def default_base():
    """%LOCALAPPDATA%\\ClipWatcher on Windows, ~/.cache/ClipWatcher
    elsewhere. This is the same base clipwatcher_gui._runtime_dir()
    uses when frozen, so GUI, workers and setup all agree."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = (os.environ.get("XDG_CACHE_HOME")
                or os.path.join(os.path.expanduser("~"), ".cache"))
    return os.path.join(base, "ClipWatcher")


def tools_dir(base=None):
    return os.path.join(base or default_base(), "tools")


def models_dir(base=None):
    return os.path.join(base or default_base(), "models")


def whisper_cache_dir():
    # openai-whisper caches models under ~/.cache/whisper/<model>.pt
    return os.path.join(os.path.expanduser("~"), ".cache", "whisper")


# ── small helpers ─────────────────────────────────────────────────────────

def _status(key, label, status, detail, path=None):
    return {"key": key, "label": label, "status": status,
            "detail": detail, "path": path}


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 256)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def _runs_ok(path, args, timeout=30):
    """True if `path args...` starts and exits 0."""
    try:
        proc = subprocess.run(
            [path] + args, capture_output=True, timeout=timeout,
            **({"creationflags": 0x08000000} if os.name == "nt" else {}))
        return proc.returncode == 0
    except Exception:
        return False


def _download(url, dest, progress=None, key=None, label=None, timeout=120,
              attempts=2):
    """Download url -> dest atomically (.part + rename). Returns
    (True, "") or (False, error). Retries once on failure."""
    last_err = ""
    for attempt in range(attempts):
        part = dest + ".part"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = resp.headers.get("Content-Length")
                total = int(total) if total and total.isdigit() else None
                done = 0
                with open(part, "wb") as fh:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(key, label, done, total)
            os.replace(part, dest)
            return True, ""
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            last_err = str(exc) or exc.__class__.__name__
            try:
                os.remove(part)
            except OSError:
                pass
            if progress is not None:
                progress(key, label, 0, None)
    return False, last_err


def _exe_name(name):
    """Platform binary name: ffmpeg.exe on Windows, ffmpeg elsewhere.
    The provisioned tools are Windows binaries, but the names must
    agree between _tool_ready and the installers on every platform,
    or a present tool would be re-downloaded on every run."""
    return name + ".exe" if os.name == "nt" else name


def _tool_ready(name, base):
    """A provisioned tool, or a system one on PATH, that actually runs."""
    exe = _exe_name(name)
    for cand in (os.path.join(tools_dir(base), exe), shutil.which(name)):
        if cand and os.path.exists(cand) and _runs_ok(
                cand, ["-version"] if name in ("ffmpeg", "ffprobe")
                else ["--version"]):
            return cand
    return None


# ── checks (no downloads, no writes) ──────────────────────────────────────

def check_all(base=None, model="small"):
    """Status of every item setup cares about. Never downloads."""
    base = base or default_base()
    items = []

    ffmpeg = _tool_ready("ffmpeg", base)
    items.append(_status("ffmpeg", "ffmpeg",
                         "ready" if ffmpeg else "missing",
                         ffmpeg or "not found — will download (~100 MB with ffprobe)",
                         ffmpeg))
    ffprobe = _tool_ready("ffprobe", base)
    items.append(_status("ffprobe", "ffprobe",
                         "ready" if ffprobe else "missing",
                         ffprobe or "not found — ships with ffmpeg",
                         ffprobe))

    ytdlp = _tool_ready("yt-dlp", base)
    items.append(_status("yt-dlp", "yt-dlp",
                         "ready" if ytdlp else "missing",
                         ytdlp or "not found — will download the release binary",
                         ytdlp))

    if shutil.which("streamlink") or importlib.util.find_spec("streamlink") is not None:
        items.append(_status("streamlink", "streamlink", "ready",
                             "bundled in ClipWatcher.exe "
                             "(runs via --worker streamlink)"))
    else:
        items.append(_status("streamlink", "streamlink", "failed",
                             "streamlink library missing from this build — "
                             "Live mode cannot record"))

    yunet = os.path.join(models_dir(base), YUNET_NAME)
    if os.path.exists(yunet) and os.path.getsize(yunet) > YUNET_MIN_BYTES:
        items.append(_status("yunet", "YuNet face model", "ready",
                             f"{yunet} ({os.path.getsize(yunet) // 1024} KB)",
                             yunet))
    else:
        items.append(_status("yunet", "YuNet face model", "missing",
                             "not found — will download (~1 MB)", yunet))

    whisper = shutil.which("whisper")
    has_inprocess = (
        importlib.util.find_spec("faster_whisper") is not None
        or importlib.util.find_spec("whisper") is not None
    )
    if not whisper and not has_inprocess:
        items.append(_status("whisper", "Whisper", "not-installed",
                             "not found — install Python + "
                             "'pip install openai-whisper' for subtitles, "
                             "or keep clipping without them"))
    else:
        model_file = os.path.join(whisper_cache_dir(), f"{model}.pt")
        if os.path.exists(model_file):
            items.append(_status("whisper", f"Whisper model ({model})",
                                 "ready", model_file, model_file))
        elif has_inprocess and not whisper:
            items.append(_status("whisper", f"Whisper ({model})",
                                 "ready", "in-process Python whisper ready"))
        else:
            items.append(_status("whisper", f"Whisper model ({model})",
                                 "missing",
                                 "not downloaded yet — will download on "
                                 "first use (~150 MB for base)", model_file))
    return items


# ── installers (one per item; each returns a status dict) ─────────────────

def _install_ffmpeg(base, progress):
    tools = tools_dir(base)
    os.makedirs(tools, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="clipwatcher-ffmpeg-")
    zippath = os.path.join(tmp, "ffmpeg-release-essentials.zip")
    ok, err = _download(FFMPEG_ZIP_URL, zippath, progress=progress,
                        key="ffmpeg", label="Downloading ffmpeg…")
    if not ok:
        return _status("ffmpeg", "ffmpeg", "failed",
                       f"download failed: {err}")
    try:
        with zipfile.ZipFile(zippath) as zf:
            names = {os.path.basename(n): n for n in zf.namelist()
                     if n.lower().endswith(".exe")}
            got = {}
            for want in ("ffmpeg", "ffprobe"):
                member = names.get(want + ".exe")
                if not member:
                    return _status("ffmpeg", "ffmpeg", "failed",
                                   f"{want}.exe not in the downloaded archive")
                dest = os.path.join(tools, _exe_name(want))
                with zf.open(member) as src, open(dest, "wb") as fh:
                    shutil.copyfileobj(src, fh)
                if os.name != "nt":
                    os.chmod(dest, 0o755)
                got[want] = dest
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return _status("ffmpeg", "ffmpeg", "failed",
                       f"could not extract the archive: {exc}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    bad = [w for w, p in got.items()
           if not _runs_ok(p, ["-version"])]
    if bad:
        return _status("ffmpeg", "ffmpeg", "failed",
                       f"installed but will not run: {', '.join(bad)}")
    return _status("ffmpeg", "ffmpeg", "ready",
                   f"{got['ffmpeg']} (ffprobe installed with it)")


def _install_ytdlp(base, progress):
    tools = tools_dir(base)
    os.makedirs(tools, exist_ok=True)
    dest = os.path.join(tools, _exe_name("yt-dlp"))
    try:
        req = urllib.request.Request(YTDLP_API_URL,
                                     headers={"User-Agent": USER_AGENT,
                                              "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            release = json.load(resp)
        asset = next((a for a in release.get("assets", [])
                      if a.get("name") == "yt-dlp.exe"), None)
        if not asset:
            return _status("yt-dlp", "yt-dlp", "failed",
                           "yt-dlp.exe not in the latest GitHub release")
        url = asset["browser_download_url"]
        sums_asset = next((a for a in release.get("assets", [])
                           if a.get("name") == "SHA2-256SUMS"), None)
        expected_sha = None
        if sums_asset:
            sums_req = urllib.request.Request(
                sums_asset["browser_download_url"],
                headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(sums_req, timeout=30) as sresp:
                for line in sresp.read().decode("utf-8", errors="replace").splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and parts[1].lstrip("*") == "yt-dlp.exe":
                        expected_sha = parts[0].lower()
                        break
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return _status("yt-dlp", "yt-dlp", "failed",
                       f"could not find the latest release: {exc}")
    ok, err = _download(url, dest, progress=progress,
                        key="yt-dlp", label="Downloading yt-dlp…")
    if not ok:
        return _status("yt-dlp", "yt-dlp", "failed",
                       f"download failed: {err}")
    if expected_sha and _sha256_file(dest) != expected_sha:
        try:
            os.remove(dest)
        except OSError:
            pass
        return _status("yt-dlp", "yt-dlp", "failed",
                       "SHA-256 checksum verification failed for yt-dlp.exe")
    if not _runs_ok(dest, ["--version"]):
        return _status("yt-dlp", "yt-dlp", "failed",
                       "installed but will not run")
    return _status("yt-dlp", "yt-dlp", "ready", dest, dest)


def _install_yunet(base, progress):
    models = models_dir(base)
    os.makedirs(models, exist_ok=True)
    dest = os.path.join(models, YUNET_NAME)
    ok, err = _download(YUNET_URL, dest, progress=progress,
                        key="yunet", label="Downloading face model…")
    if not ok:
        return _status("yunet", "YuNet face model", "failed",
                       f"download failed: {err}")
    if os.path.getsize(dest) <= YUNET_MIN_BYTES:
        return _status("yunet", "YuNet face model", "failed",
                       "downloaded file is too small to be the model")
    return _status("yunet", "YuNet face model", "ready",
                   f"{dest} ({os.path.getsize(dest) // 1024} KB)", dest)


def _install_whisper_model(base, model, progress):
    """Pre-download the Whisper model the way the first clip would:
    run the whisper CLI once on 1 second of silence. Best-effort —
    if this fails the model simply downloads on first clip instead."""
    whisper = shutil.which("whisper")
    if not whisper:
        return _status("whisper", f"Whisper model ({model})", "not-installed",
                       "whisper not found — subtitles stay off until it "
                       "is installed")
    model_file = os.path.join(whisper_cache_dir(), f"{model}.pt")
    if os.path.exists(model_file):
        return _status("whisper", f"Whisper model ({model})", "ready",
                       model_file, model_file)
    ffmpeg = _tool_ready("ffmpeg", base)
    if not ffmpeg:
        return _status("whisper", f"Whisper model ({model})", "failed",
                       "ffmpeg missing, so the model cannot be "
                       "pre-downloaded yet")
    tmp = tempfile.mkdtemp(prefix="clipwatcher-whisper-")
    try:
        silent = os.path.join(tmp, "silence.wav")
        win_flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
        proc = subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1",
             silent], capture_output=True, timeout=60, **win_flags)
        if proc.returncode != 0 or not os.path.exists(silent):
            return _status("whisper", f"Whisper model ({model})", "failed",
                           "could not make a silent test clip")
        if progress is not None:
            progress("whisper", f"Downloading Whisper model ({model})…",
                     0, None)
        proc = subprocess.run(
            [whisper, "--model", model, "--output_format", "srt",
             "--output_dir", tmp, silent],
            capture_output=True, timeout=900, **win_flags)
        if os.path.exists(model_file):
            return _status("whisper", f"Whisper model ({model})", "ready",
                           model_file, model_file)
        return _status("whisper", f"Whisper model ({model})", "failed",
                       "whisper ran but the model file did not appear — "
                       "it will download on first clip instead")
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return _status("whisper", f"Whisper model ({model})", "failed",
                       f"model download failed: {exc} — it will download "
                       "on first clip instead")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── top-level entry point used by the GUI ──────────────────────────────────

def ensure_missing(base=None, model="small", progress=None):
    """Download/install every missing item. Returns the fresh
    check_all() statuses afterwards. Never raises for a single item —
    failures are reported in the returned statuses."""
    base = base or default_base()
    if model not in WHISPER_MODELS:
        model = "small"
    current = {item["key"]: item for item in check_all(base, model)}

    # ffmpeg + ffprobe come from the same zip: one download covers both.
    if current["ffmpeg"]["status"] == "missing" or \
            current["ffprobe"]["status"] == "missing":
        result = _install_ffmpeg(base, progress)
        current["ffmpeg"] = result
        probe = _tool_ready("ffprobe", base)
        current["ffprobe"] = _status(
            "ffprobe", "ffprobe", "ready" if probe else "failed",
            probe or "ffprobe did not come with the ffmpeg download", probe)

    if current["yt-dlp"]["status"] == "missing":
        current["yt-dlp"] = _install_ytdlp(base, progress)

    if current["yunet"]["status"] == "missing":
        current["yunet"] = _install_yunet(base, progress)

    if current["whisper"]["status"] == "missing":
        current["whisper"] = _install_whisper_model(base, model, progress)

    return [current[key] for key in
            ("ffmpeg", "ffprobe", "yt-dlp", "streamlink", "yunet", "whisper")]


def missing_labels(items):
    return [item["label"] for item in items
            if item["status"] in ("missing", "failed")]
