#!/usr/bin/env python3
"""clip-watcher: record a live Twitch or YouTube stream, watch its chat
anonymously, auto-clip the moments where chat explodes (vertical 9:16)
and subtitle them.

Copyright (c) 2025 Ankur Yadav.
Licensed under CC BY-NC 4.0; see LICENSE.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import datetime as dt
import math
import os
import queue
import random
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from clip_engine import (
    CAM_FACE_SCALE,
    CAM_ZOOM_DEFAULT,
    CAM_ZOOM_MAX,
    CAM_ZOOM_MIN,
    WhisperSession,
    _cleanup_rec,
    build_facecam_filter,
    build_vf,
    detect_cam,
    ffmpeg_cut,
    log,
    manual_cam_rect,
    no_window,
    notify_clip,
    open_rotating_log,
    probe_duration,
    probe_size,
    resolve_binary,
    transcribe,
)


IRC_HOST = "irc.chat.twitch.tv"
IRC_PORT = 6667
CHAT_STABLE_SECONDS = 30
REC_CLEANUP_INTERVAL = 60
PLATFORM_TWITCH = "twitch"
PLATFORM_YOUTUBE = "youtube"


def parse_channel(target):
    """Return (platform, login, url) for a Twitch or YouTube target."""
    t = target.strip()

    # ---- YouTube ----
    yt_patterns = ("youtube.com/", "youtu.be/", "youtube.com/@", "youtube.com")
    if any(p in t.lower() for p in yt_patterns) or t.startswith("@"):
        vid = re.search(r"(?:watch\?v=|/live/|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})", t)
        if vid:
            login = vid.group(1)
            return PLATFORM_YOUTUBE, login, f"https://www.youtube.com/watch?v={login}"

        handle = re.search(r"/@([A-Za-z0-9_.-]+)", t)
        if handle:
            login = handle.group(1)
            return PLATFORM_YOUTUBE, login, f"https://www.youtube.com/@{login}/live"

        if t.startswith("@"):
            login = t.lstrip("@").strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", login):
                raise SystemExit(f"error: cannot parse a YouTube handle from {target!r}")
            return PLATFORM_YOUTUBE, login, f"https://www.youtube.com/@{login}/live"

        parsed = urllib.parse.urlsplit(t if "://" in t else f"https://{t}")
        segs = [s for s in parsed.path.split("/") if s]
        if len(segs) >= 2 and segs[0].lower() in ("channel", "c", "user"):
            login = segs[1]
            return PLATFORM_YOUTUBE, login, f"https://www.youtube.com/{segs[0]}/{login}/live"
        if len(segs) == 1 and segs[0].lower() not in ("live", "watch", "feed", "results", "shorts"):
            login = segs[0].lstrip("@")
            return PLATFORM_YOUTUBE, login, f"https://www.youtube.com/@{login}/live"
        raise SystemExit(f"error: cannot parse a YouTube channel or video from {target!r}")

    # ---- Twitch ----
    if t.lower().startswith("twitch:"):
        t = t.split(":", 1)[1]
    if "twitch.tv/" in t:
        t = t.split("twitch.tv/", 1)[1]
    elif "://" in t:
        rest = t.split("://", 1)[1]
        t = rest.split("/", 1)[1] if "/" in rest else ""
    t = re.split(r"[/?#]", t.lstrip("#"), maxsplit=1)[0].lower()
    if not re.fullmatch(r"[a-z0-9_]{2,25}", t):
        raise SystemExit(f"error: cannot parse a Twitch channel or YouTube URL from {target!r}")
    return PLATFORM_TWITCH, t, f"https://twitch.tv/{t}"


class SpikeDetector:
    def __init__(self, bucket=10, window=180, multiplier=2.5, min_msgs=10,
                 warmup=60, cooldown=60):
        self.bucket = bucket
        self.multiplier = multiplier
        self.min_msgs = min_msgs
        self.cooldown = cooldown
        capacity = max(1, window // bucket)
        self.warmup_buckets = min(max(1, math.ceil(warmup / bucket)), capacity)
        self.history = collections.deque(maxlen=capacity)
        self.last_spike = float("-inf")
        self.count = 0
        self.last = (0, 0.0)

    def add(self, n=1):
        self.count += n

    def close(self, bucket_start):
        count, self.count = self.count, 0
        med = statistics.median(self.history) if self.history else 0.0
        ready = len(self.history) >= self.warmup_buckets
        thin = (bucket_start - self.last_spike) < self.cooldown
        spike = (
            ready
            and not thin
            and count >= self.min_msgs
            and count >= self.multiplier * med
        )
        self.history.append(count)
        self.last = (count, float(med))
        if spike:
            self.last_spike = bucket_start
            return count, float(med)
        return None


def _streamlink_cmd(base, *extra):
    """Expand the streamlink binary spec into a runnable command.

    base == "self" (frozen single-file exe only) means: re-run this
    exe with --worker streamlink, so streamlink runs in-process from
    the library bundled in the exe and no separate streamlink binary
    is needed. Any other base is a plain binary path (dev behaviour
    is unchanged).
    """
    if base == "self":
        return [sys.executable, "--worker", "streamlink"] + list(extra)
    return [base] + list(extra)


class Recorder(threading.Thread):
    def __init__(self, args, stop):
        super().__init__(daemon=True, name="recorder")
        self.args = args
        self.stop = stop
        self.proc = None
        self.path = None
        self.lock = threading.Lock()
        self.ended = threading.Event()
        self.failed = threading.Event()

    def segment(self):
        with self.lock:
            path = self.path
        if not path or not os.path.exists(path):
            return None
        try:
            return path, os.path.getsize(path)
        except OSError:
            return None

    def _command(self, path):
        cmd = _streamlink_cmd(self.args.streamlink)
        if self.args.platform == PLATFORM_TWITCH and self.args.streamlink_disable_ads:
            cmd.append("--twitch-disable-ads")
        cmd += ["-o", path, self.args.url, self.args.quality]
        return cmd

    def _terminate(self):
        proc = self.proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=5)
        self.proc = None

    def run(self):
        log_path = os.path.join(self.args.log_dir, "streamlink.log")
        while not self.stop.is_set():
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            path = os.path.join(self.args.rec_dir, f"{self.args.login}-{stamp}.ts")
            log(f"[rec] recording -> {path}")
            with self.lock:
                self.path = path
            with open_rotating_log(log_path) as logf:
                try:
                    self.proc = subprocess.Popen(
                        self._command(path),
                        stdin=subprocess.DEVNULL,
                        stdout=logf,
                        stderr=subprocess.STDOUT,
                        **no_window(),
                    )
                except OSError as exc:
                    log(f"[rec] could not start streamlink: {exc}")
                    with self.lock:
                        self.path = None
                    self.failed.set()
                    return
                last_cleanup = time.monotonic()
                while not self.stop.is_set() and self.proc.poll() is None:
                    self.stop.wait(1)
                    if self.stop.is_set():
                        break
                    now = time.monotonic()
                    if now - last_cleanup >= REC_CLEANUP_INTERVAL:
                        _cleanup_rec(
                            self.args.rec_dir,
                            keep_bytes=self.args.rec_keep_gb * 1024 ** 3,
                            exclude=path,
                        )
                        last_cleanup = now
                rc = self.proc.poll()
            if self.stop.is_set():
                self._terminate()
                return
            if rc == 0:
                log("[rec] stream ended")
                self.ended.set()
                return
            with self.lock:
                self.path = None
            with contextlib.suppress(OSError):
                if os.path.getsize(path) < 1024:
                    os.remove(path)
            log(f"[rec] streamlink exited (code {rc}) -- retrying in 20 s "
                f"(see {log_path})")
            self.stop.wait(20)


class _ChatBase(threading.Thread):
    """Shared drain/pending logic for all chat backends."""
    def __init__(self):
        super().__init__(daemon=True, name="chat")
        self.pending = 0
        self.lock = threading.Lock()
        self.connected = threading.Event()

    def drain(self):
        with self.lock:
            n, self.pending = self.pending, 0
        return n

    def _inc(self):
        with self.lock:
            self.pending += 1


def _extract_youtube_video_id(value):
    if not isinstance(value, str) or not value:
        return ""
    parsed = urllib.parse.urlsplit(value)
    candidates = urllib.parse.parse_qs(parsed.query).get("v", [])
    for candidate in candidates:
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            return candidate

    segments = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    if parsed.hostname and parsed.hostname.lower() in ("youtu.be", "www.youtu.be"):
        if segments and re.fullmatch(r"[A-Za-z0-9_-]{11}", segments[0]):
            return segments[0]
    for index, segment in enumerate(segments[:-1]):
        if segment.lower() in ("live", "embed", "shorts"):
            candidate = segments[index + 1]
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
                return candidate
    return ""


def _chat_retries_exhausted(retries, max_retries):
    return max_retries > 0 and retries >= max_retries


def _next_chat_retry(retries, connected_at, now=None):
    now = time.monotonic() if now is None else now
    if connected_at is not None and now - connected_at >= CHAT_STABLE_SECONDS:
        retries = 0
    return retries + 1


class TwitchChat(_ChatBase):
    def __init__(self, args, stop):
        super().__init__()
        self.args = args
        self.stop = stop

    def run(self):
        nick = f"justinfan{random.randint(10000, 99999)}"
        backoff = 3
        retries = 0
        while not self.stop.is_set():
            sock = None
            connected_at = None
            buf = b""  # reset buffer on every (re)connect
            try:
                sock = socket.create_connection(
                    (self.args.irc_host, self.args.irc_port), timeout=15)
                sock.settimeout(1.0)
                sock.sendall(
                    f"PASS SCHMOOPIIE\r\nNICK {nick}\r\n"
                    f"JOIN #{self.args.login}\r\n".encode())
                log(f"[chat] connected to #{self.args.login} as {nick}")
                self.connected.set()
                backoff = 3
                connected_at = time.monotonic()
                while not self.stop.is_set():
                    try:
                        data = sock.recv(8192)
                    except socket.timeout:
                        continue
                    if not data:
                        raise ConnectionError("server closed the connection")
                    buf += data
                    while b"\r\n" in buf:
                        raw, buf = buf.split(b"\r\n", 1)
                        if raw.startswith(b"PING"):
                            sock.sendall(b"PONG :tmi.twitch.tv\r\n")
                        elif b" PRIVMSG " in raw:
                            self._inc()
            except Exception as exc:
                if not self.stop.is_set():
                    retries = _next_chat_retry(retries, connected_at)
                    if _chat_retries_exhausted(retries, self.args.chat_max_retries):
                        log(f"[chat] retry limit ({self.args.chat_max_retries}) reached; "
                            "disabling Twitch chat")
                        return
                    log(f"[chat] {exc} -- reconnecting in {backoff}s")
                    self.stop.wait(backoff)
                    backoff = min(backoff * 2, 30)
            finally:
                self.connected.clear()
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()


class YouTubeChat(_ChatBase):
    """Polls YouTube live chat via pytchat (pip install pytchat)."""
    def __init__(self, args, stop):
        super().__init__()
        self.args = args
        self.stop = stop

    def run(self):
        try:
            import pytchat
        except ImportError:
            log("[chat] pytchat not installed -- pip install pytchat")
            log("[chat] spike detection will use zero chat counts")
            self.stop.wait()
            return

        backoff = 5
        retries = 0
        while not self.stop.is_set():
            chat = None
            connected_at = None
            try:
                # pytchat needs a video ID; if we have a channel /live URL
                # streamlink resolves it, but pytchat needs the actual video id.
                # We resolve it once via yt-dlp / streamlink --json.
                video_id = self._resolve_video_id()
                if not video_id:
                    log(f"[chat] YouTube: stream not live yet, retrying in {backoff}s")
                    self.stop.wait(backoff)
                    backoff = min(backoff * 2, 60)
                    continue
                log(f"[chat] YouTube: reading chat for video {video_id}")
                chat = pytchat.create(video_id=video_id, interruptable=False)
                self.connected.set()
                backoff = 5
                connected_at = time.monotonic()
                while not self.stop.is_set() and chat.is_alive():
                    for item in chat.get().sync_items():
                        self._inc()
                    self.stop.wait(1)
                if not self.stop.is_set():
                    raise ConnectionError("YouTube live chat disconnected")
            except Exception as exc:
                if not self.stop.is_set():
                    retries = _next_chat_retry(retries, connected_at)
                    if _chat_retries_exhausted(retries, self.args.chat_max_retries):
                        log(f"[chat] retry limit ({self.args.chat_max_retries}) reached; "
                            "disabling YouTube chat")
                        return
                    log(f"[chat] YouTube error: {exc} -- retrying in {backoff}s")
                    self.stop.wait(backoff)
                    backoff = min(backoff * 2, 60)
            finally:
                self.connected.clear()
                if chat is not None:
                    with contextlib.suppress(Exception):
                        chat.terminate()

    def _resolve_video_id(self):
        """Resolve a YouTube live ID from the URL or available stream tools."""
        video_id = _extract_youtube_video_id(self.args.url)
        if video_id:
            return video_id

        try:
            import json
            out = subprocess.check_output(
                _streamlink_cmd(self.args.streamlink, "--json",
                                self.args.url, "best"),
                stderr=subprocess.DEVNULL, timeout=30, text=True, **no_window())
            data = json.loads(out)
            if isinstance(data, dict):
                video_id = _extract_youtube_video_id(data.get("url", ""))
                metadata = data.get("metadata")
                metadata_id = metadata.get("id", "") if isinstance(metadata, dict) else ""
            else:
                metadata_id = ""
            if not video_id:
                if re.fullmatch(r"[A-Za-z0-9_-]{11}", metadata_id):
                    video_id = metadata_id
            if video_id:
                return video_id
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            log(f"[chat] streamlink could not resolve YouTube live ID: {exc}")

        yt_dlp = resolve_binary(None, "yt-dlp")
        if yt_dlp:
            try:
                out = subprocess.check_output(
                    [yt_dlp, "--get-id", "--no-warnings", "--no-playlist",
                     "--skip-download", self.args.url],
                    stderr=subprocess.DEVNULL, timeout=30, text=True, **no_window())
                for candidate in out.splitlines():
                    if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate.strip()):
                        return candidate.strip()
            except (OSError, subprocess.SubprocessError) as exc:
                log(f"[chat] yt-dlp could not resolve YouTube live ID: {exc}")
        return ""


class Transcriber(threading.Thread):
    def __init__(self, args):
        super().__init__(daemon=True, name="whisper")
        self.args = args
        self.jobs = queue.Queue()
        self.session = WhisperSession()

    def submit(self, clip):
        self.jobs.put(clip)

    def finish(self, timeout=None):
        self.jobs.put(None)
        self.join(timeout)

    def run(self):
        while True:
            clip = self.jobs.get()
            try:
                if clip is None:
                    return
                transcribe(self.args.whisper, clip, self.args, session=self.session)
            except Exception as exc:
                log(f"[whisper] error: {exc}")
            finally:
                self.jobs.task_done()


class Clipper(threading.Thread):
    def __init__(self, args):
        super().__init__(daemon=True, name="clipper")
        self.args = args
        self.abort = threading.Event()
        self.jobs = queue.Queue()
        self.transcriber = Transcriber(args)
        self.cam_cache = {}
        self.done = 0
        self.made = 0
        self.submitted = 0
        self.lock = threading.Lock()

    def submit(self, path, spike_end, count, median):
        with self.lock:
            self.submitted += 1
        self.jobs.put(dict(path=path, spike_end=spike_end,
                           count=count, median=median))

    def finish(self, timeout=None):
        self.jobs.put(None)
        self.join(timeout)
        if self.transcriber.is_alive():
            self.transcriber.finish(timeout)

    def run(self):
        self.transcriber.start()
        while True:
            job = self.jobs.get()
            if job is None:
                self.jobs.task_done()
                return
            try:
                self._process(job)
            except Exception as exc:
                log(f"[clip] error: {exc}")
            finally:
                self.jobs.task_done()
                with self.lock:
                    self.done += 1

    def _process(self, job):
        args = self.args
        due = job["spike_end"] + args.post + args.latency
        while not self.abort.is_set():
            remaining = due - time.time()
            if remaining <= 0:
                break
            self.abort.wait(min(remaining, 1.0))
        if self.abort.is_set():
            return
        late = time.time() - due
        if late > 5:
            log(f"[clip] warning: clipper is {late:.0f}s behind schedule; "
                "adjusting seek to preserve the requested window")

        try:
            file_size = os.path.getsize(job["path"])
        except OSError:
            file_size = 0
        if file_size < 200_000:
            log(f"[clip] skipped {job['count']}-message spike -- recording vanished or too small")
            return

        stamp = dt.datetime.fromtimestamp(job["spike_end"]).strftime("%Y%m%d-%H%M%S")
        base = f"clip-{args.login}-{stamp}"
        out = os.path.join(args.clips_dir, base + ".mp4")
        n = 2
        while os.path.exists(out):
            out = os.path.join(args.clips_dir, f"{base}-{n}.mp4")
            n += 1

        duration = args.pre + args.post
        seek_back = duration + args.latency + max(0.0, late)
        log(f"[clip] cutting {duration}s ({args.pre}s before + {args.post}s after) "
            f"-> {os.path.basename(out)}")
        ffmpeg_log = os.path.join(args.log_dir, "ffmpeg.log")
        vf = build_vf(args.aspect, args.height)
        layout_filter = None
        if args.layout == "facecam":
            rect = self._cam_rect(job["path"], duration)
            if rect:
                layout_filter = build_facecam_filter(rect, args.aspect, args.height)
        ok = ffmpeg_cut(args.ffmpeg, ["-sseof", f"-{seek_back:.3f}"],
                        job["path"], out, duration, vf, ffmpeg_log,
                        filter_complex=layout_filter,
                        crf=args.crf, preset=args.preset)
        if ok and not all(probe_size(args.ffprobe, out)):
            log("[clip] ffmpeg output has no video stream; retrying with absolute seek")
            ok = False
            with contextlib.suppress(OSError):
                os.remove(out)
        if not ok:
            total = probe_duration(args.ffprobe, job["path"])
            start = max(0.0, total - seek_back)
            if total > 0:
                ok = ffmpeg_cut(args.ffmpeg, ["-ss", f"{start:.3f}"],
                                job["path"], out, duration, vf, ffmpeg_log,
                                filter_complex=layout_filter,
                                crf=args.crf, preset=args.preset)
                if ok and not all(probe_size(args.ffprobe, out)):
                    log("[clip] fallback output has no video stream")
                    ok = False
        if not ok:
            log(f"[clip] ffmpeg failed (see {ffmpeg_log})")
            with contextlib.suppress(OSError):
                os.remove(out)
            return

        log(f"[clip] saved {out}  ({job['count']} msgs in {args.bucket} s, "
            f"median {job['median']:.1f})")
        with self.lock:
            self.made += 1
        notify_clip(out, args.discord_webhook_url)
        _cleanup_rec(args.rec_dir, keep_bytes=args.rec_keep_gb * 1024 ** 3,
                     exclude=job["path"])
        if args.whisper and not args.no_whisper:
            self.transcriber.submit(out)
    def _cam_rect(self, path, duration):
        args = self.args
        if args.cam != "auto":
            width, height = probe_size(args.ffprobe, path)
            return manual_cam_rect(args.cam, width, height, zoom=args.cam_zoom)
        cached = self.cam_cache.get(path)
        now = time.monotonic()
        if cached and (now - cached[1]) < 1800:
            return cached[0]
        rect = detect_cam(args.ffmpeg, args.ffprobe, path, duration,
                          os.path.join(args.log_dir, "ffmpeg.log"),
                          face_scale=CAM_FACE_SCALE / args.cam_zoom)
        if rect:
            self.cam_cache[path] = (rect, now)
        return rect


def streamlink_supports(streamlink, flag):
    try:
        out = subprocess.run(_streamlink_cmd(streamlink, "--help"),
                             capture_output=True,
                             text=True, timeout=20, **no_window()).stdout
        return flag in out
    except Exception:
        return False


def make_chat(args, stop):
    if args.platform == PLATFORM_YOUTUBE:
        return YouTubeChat(args, stop)
    return TwitchChat(args, stop)


def prepare(args):
    if not re.fullmatch(r"\d+:\d+", args.aspect):
        raise SystemExit(f"error: --aspect must look like 9:16, got {args.aspect!r}")
    aw, ah = (int(part) for part in args.aspect.split(":"))
    if aw < 1 or ah < 1:
        raise SystemExit(f"error: --aspect parts must be positive, got {args.aspect!r}")
    if args.pre + args.post < 1:
        raise SystemExit("error: --pre + --post must be at least 1 second")
    checks = {
        "--bucket": (args.bucket, 1),
        "--window": (args.window, 1),
        "--warmup": (args.warmup, 0),
        "--min": (args.min_msgs, 1),
        "--mult": (args.multiplier, 0),
        "--cooldown": (args.cooldown, 0),
        "--pre": (args.pre, 0),
        "--post": (args.post, 0),
        "--latency": (args.latency, 0),
        "--height": (args.height, 0),
        "--max-clips": (args.max_clips, 0),
    }
    for flag, (value, low) in checks.items():
        if value < low:
            raise SystemExit(f"error: {flag} must be >= {low}, got {value}")
    args.platform, args.login, args.url = parse_channel(args.channel)
    for d in (args.rec_dir, args.clips_dir, args.log_dir):
        os.makedirs(d, exist_ok=True)

    args.ffmpeg = resolve_binary(args.ffmpeg_bin, "ffmpeg")
    if not args.ffmpeg:
        raise SystemExit("error: ffmpeg not found -- install it or pass --ffmpeg PATH")
    ffmpeg_dir = os.path.dirname(args.ffmpeg)
    args.ffprobe = resolve_binary(
        args.ffprobe_bin, "ffprobe",
        (os.path.join(ffmpeg_dir, "ffprobe.exe"),
         os.path.join(ffmpeg_dir, "ffprobe")))
    if not args.ffprobe:
        raise SystemExit("error: ffprobe not found -- install ffmpeg (it ships together)")
    if args.streamlink_bin == "self":
        # Frozen single-file exe (or an explicit --streamlink self):
        # no streamlink binary is shipped; the exe re-runs itself with
        # --worker streamlink instead (see _streamlink_cmd).
        args.streamlink = "self"
        log("[watch] using bundled streamlink "
            "(ClipWatcher.exe --worker streamlink)")
    else:
        args.streamlink = resolve_binary(args.streamlink_bin, "streamlink")
    if not args.streamlink:
        if getattr(sys, "frozen", False):
            args.streamlink = "self"
            log("[watch] using bundled streamlink "
                "(ClipWatcher.exe --worker streamlink)")
        else:
            raise SystemExit("error: streamlink not found -- pip install streamlink")
    args.streamlink_disable_ads = (
        args.platform == PLATFORM_TWITCH
        and not args.no_twitch_ads
        and streamlink_supports(args.streamlink, "--twitch-disable-ads"))

    args.whisper = None if args.no_whisper else resolve_binary(
        args.whisper_bin, "whisper")
    if not args.no_whisper and not args.whisper:
        if WhisperSession().available():
            args.whisper = "inprocess"
        else:
            log("[watch] whisper not found -- clips will be made without subtitles "
                "(pip install openai-whisper)")
            args.no_whisper = True
    return args


def run(args):
    log(f"[watch] watching {args.url} [{args.platform}]")
    log(f"[watch] spike = >= {args.min_msgs} msgs/{args.bucket}s and "
        f"{args.multiplier}x the {args.window}s median "
        f"(cooldown {args.cooldown}s, warmup {args.warmup}s)")
    log(f"[watch] clips: {args.pre}s before + {args.post}s after, "
        f"{args.aspect}, whisper model {args.model}")
    if args.layout == "facecam":
        log("[watch] layout: facecam on top + gameplay below"
            + (" (auto-detecting camera)" if args.cam == "auto" else
               f" (camera {args.cam})"))
    log("[watch] Ctrl-C to stop")

    stop = threading.Event()
    detector = SpikeDetector(
        bucket=args.bucket, window=args.window, multiplier=args.multiplier,
        min_msgs=args.min_msgs, warmup=args.warmup, cooldown=args.cooldown)
    chat = make_chat(args, stop)
    recorder = Recorder(args, stop)
    clipper = Clipper(args)
    chat.start()
    recorder.start()
    clipper.start()

    current = int(time.time() // args.bucket)
    interrupted = False
    limit_hit = False
    try:
        while not stop.is_set():
            time.sleep(0.25)
            if args.stop_file and os.path.exists(args.stop_file):
                log("[watch] stop requested")
                break
            if recorder.failed.is_set():
                log("[watch] recorder failed; stopping watcher")
                break
            idx = int(time.time() // args.bucket)
            while current < idx:
                bucket_start = current * args.bucket
                detector.add(chat.drain() if current == idx - 1 else 0)
                result = detector.close(bucket_start)
                if args.verbose:
                    count, med = detector.last
                    log(f"[chat] {count:>3} msgs in bucket "
                        f"{dt.datetime.fromtimestamp(bucket_start):%H:%M:%S} "
                        f"(median {med:.1f})")
                elif not result and detector.last[0] > 0:
                    count, med = detector.last
                    log(f"[chat] {count:>3} msgs (median {med:.1f}, need "
                        f">={args.min_msgs} and >={args.multiplier}x median)")
                if result:
                    count, med = result
                    seg = recorder.segment()
                    if not seg or seg[1] < 200_000:
                        log(f"[clip] {count}-message spike ignored -- "
                            f"recording not ready yet")
                    else:
                        clipper.submit(seg[0], bucket_start + args.bucket, count, med)
                        log(f"[clip] SPIKE {count} msgs/{args.bucket}s "
                            f"(median {med:.1f}) -- clip queued")
                        if args.max_clips and clipper.submitted >= args.max_clips:
                            log(f"[watch] reached --max-clips {args.max_clips}")
                            limit_hit = True
                            break
                current += 1
            if limit_hit:
                break
            if recorder.ended.is_set():
                log("[watch] stream ended")
                break
    except KeyboardInterrupt:
        interrupted = True
        log("[watch] interrupted")
    finally:
        stop.set()
        recorder.join(10)
        chat.join(2)
        if args.stop_file:
            with contextlib.suppress(OSError):
                os.remove(args.stop_file)
        try:
            if interrupted:
                clipper.abort.set()
                clipper.finish(10)
            else:
                log("[watch] finishing queued clips (Ctrl-C to abandon)...")
                clipper.finish()
        except KeyboardInterrupt:
            log("[watch] forced stop -- some clips may still be pending")
        with clipper.lock:
            made = clipper.made
        log(f"[watch] done -- {made} clip(s) in {args.clips_dir}{os.sep}")
    return 1 if recorder.failed.is_set() else 0


def _non_negative_int(value):
    if isinstance(value, bool):
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from exc
    if number < 0 or isinstance(value, float) and not value.is_integer():
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return number


def _non_negative_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("must be a non-negative number") from exc
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be a finite non-negative number")
    return number


def _cam_zoom_value(value):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"must be a number from {CAM_ZOOM_MIN} to {CAM_ZOOM_MAX}"
        ) from exc
    if not math.isfinite(number) or not CAM_ZOOM_MIN <= number <= CAM_ZOOM_MAX:
        raise argparse.ArgumentTypeError(
            f"must be a number from {CAM_ZOOM_MIN} to {CAM_ZOOM_MAX}"
        )
    return number


def _crf_value(value):
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("must be an integer from 0 to 51") from exc
    if isinstance(value, float) and not value.is_integer() or not 0 <= number <= 51:
        raise argparse.ArgumentTypeError("must be an integer from 0 to 51")
    return number


def _read_toml_config(config_path, parser):
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib

    with open(config_path, "rb") as config_file:
        data = tomllib.load(config_file)
    if not isinstance(data, dict):
        raise ValueError("the TOML document must contain a table")
    if set(data) - {"watch", "notifications"}:
        unknown = sorted(set(data) - {"watch", "notifications"})
        raise ValueError(f"unknown config section(s): {', '.join(unknown)}")

    actions = {
        action.dest: action
        for action in parser._actions
        if action.option_strings
    }
    values = {}
    watch_values = data.get("watch", {})
    notifications = data.get("notifications", {})
    if not isinstance(watch_values, dict) or not isinstance(notifications, dict):
        raise ValueError("[watch] and [notifications] must be TOML tables")

    for key, value in watch_values.items():
        action = actions.get(key)
        if action is None or key in ("config", "discord_webhook_url"):
            raise ValueError(f"unknown [watch] option: {key}")
        if action.type:
            if isinstance(value, bool):
                raise ValueError(f"invalid value for [watch].{key}: {value!r}")
            try:
                value = action.type(value)
            except (TypeError, ValueError, argparse.ArgumentTypeError) as exc:
                raise ValueError(f"invalid value for [watch].{key}: {value!r}") from exc
        elif action.default in (True, False) and not isinstance(value, bool):
            raise ValueError(f"[watch].{key} must be true or false")
        if action.choices and value not in action.choices:
            raise ValueError(
                f"invalid [watch].{key}: {value!r}; expected one of {action.choices}"
            )
        values[key] = value

    if set(notifications) - {"discord_webhook_url"}:
        unknown = sorted(set(notifications) - {"discord_webhook_url"})
        raise ValueError(f"unknown [notifications] option(s): {', '.join(unknown)}")
    if "discord_webhook_url" in notifications:
        url = notifications["discord_webhook_url"]
        if not isinstance(url, str):
            raise ValueError("[notifications].discord_webhook_url must be a string")
        if url:
            values["discord_webhook_url"] = url
    return values


def parse_args(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument("--config")
    config_args, _ = config_parser.parse_known_args(argv)

    parser = build_parser()
    config_path = config_args.config
    if config_path is None:
        default_config = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "config.toml")
        if os.path.isfile(default_config):
            config_path = default_config
    if config_path:
        try:
            parser.set_defaults(**_read_toml_config(config_path, parser))
        except (OSError, ValueError) as exc:
            parser.error(f"cannot load config {config_path!r}: {exc}")
    args = parser.parse_args(argv)
    if not getattr(args, "vod", None) and not args.channel:
        parser.error("channel is required unless --vod is given")
    return args


def build_parser():
    p = argparse.ArgumentParser(
        prog="watch.sh",
        description="Record a live Twitch or YouTube stream, watch chat anonymously and "
                    "auto-clip chat spikes to vertical video with subtitles.")
    p.add_argument("channel", nargs="?", default=None,
                   help="twitch channel, twitch.tv URL, @YouTubeHandle, or youtube.com URL "
                        "(not needed with --vod)")
    p.add_argument("--vod", default=None, metavar="URL",
                   help="VOD mode: clip an already-uploaded video (YouTube / Twitch "
                        "VOD / Kick URL or local file) instead of watching a live "
                        "stream")
    p.add_argument("--config", help="TOML settings file (defaults to config.toml if present)")
    p.add_argument("--min", dest="min_msgs", type=int, default=10,
                   help="messages per bucket required for a spike (default 10; "
                        "quiet chats: --min 5)")
    p.add_argument("--mult", dest="multiplier", type=float, default=2.5,
                   help="spike multiplier over the median (default 2.5)")
    p.add_argument("--bucket", type=int, default=10,
                   help="bucket size in seconds (default 10)")
    p.add_argument("--window", type=int, default=180,
                   help="median window in seconds (default 180)")
    p.add_argument("--warmup", type=int, default=60,
                   help="seconds of chat history required before clipping (default 60)")
    p.add_argument("--cooldown", type=int, default=60,
                   help="minimum seconds between two clips (default 60)")
    p.add_argument("--max-clips", type=int, default=0,
                   help="stop after this many clips, 0 = never stop (default 0)")
    p.add_argument("--pre", type=int, default=20,
                   help="seconds of video before the spike (default 20)")
    p.add_argument("--post", type=int, default=10,
                   help="seconds of video after the spike (default 10)")
    p.add_argument("--latency", type=float, default=4.0,
                   help="extra seconds to let the recorder flush before cutting "
                        "(default 4)")
    p.add_argument("--aspect", default="9:16", help="output aspect ratio (default 9:16)")
    p.add_argument("--layout", choices=["crop", "facecam"], default="crop",
                   help="crop = plain 9:16 center crop; facecam = facecam on top, "
                        "gameplay below (default crop)")
    p.add_argument("--cam", choices=["auto", "tl", "tr", "bl", "br"],
                   default="auto",
                   help="facecam position: auto-detect or top/bottom left/right "
                        "(default auto)")
    p.add_argument("--cam-zoom", type=_cam_zoom_value, default=CAM_ZOOM_DEFAULT,
                   help=f"facecam zoom from {CAM_ZOOM_MIN} (wider) to "
                        f"{CAM_ZOOM_MAX} (closer), default {CAM_ZOOM_DEFAULT}")
    p.add_argument("--height", type=int, default=1920,
                   help="output height in pixels, 0 to keep the source size (default 1920)")
    p.add_argument("--quality", default="best",
                   help="streamlink quality, e.g. best, 1080p60, 720p (default best)")
    p.add_argument("--model", default="base",
                   help="whisper model: tiny/base/small/medium/large (default base)")
    p.add_argument("--language", default="",
                   help="force whisper language, e.g. en (default auto-detect)")
    p.add_argument("--crf", type=_crf_value, default=23,
                   help="ffmpeg CRF quality from 0 to 51 (lower = better, default 23)")
    p.add_argument("--preset", default="veryfast",
                   choices=["ultrafast","superfast","veryfast","faster",
                             "fast","medium","slow","slower","veryslow"],
                   help="ffmpeg encoding preset (default veryfast)")
    p.add_argument("--rec-keep-gb", type=_non_negative_float, default=2.0,
                   help="max GB to keep in rec/ before deleting oldest files (default 2)")
    p.add_argument("--chat-max-retries", type=_non_negative_int, default=10,
                   help="maximum consecutive chat connection retries, 0 = unlimited (default 10)")
    p.add_argument("--discord-webhook-url",
                   default=os.environ.get("CLIP_WATCHER_DISCORD_WEBHOOK", ""),
                   help="Discord webhook for new-clip notifications")
    p.add_argument("--no-whisper", action="store_true",
                   help="skip subtitle generation")
    p.add_argument("--rec-dir", default="rec", help="recording directory (default rec)")
    p.add_argument("--clips-dir", default="clips", help="clip directory (default clips)")
    p.add_argument("--log-dir", default="logs", help="log directory (default logs)")
    p.add_argument("--ffmpeg", dest="ffmpeg_bin", help="path to ffmpeg")
    p.add_argument("--ffprobe", dest="ffprobe_bin", help="path to ffprobe")
    p.add_argument("--streamlink", dest="streamlink_bin", help="path to streamlink")
    p.add_argument("--whisper", dest="whisper_bin", help="path to whisper")
    p.add_argument("--no-twitch-ads", action="store_true",
                   help="do not pass --twitch-disable-ads to streamlink")
    p.add_argument("--irc-host", default=IRC_HOST,
                   help=f"twitch chat IRC host (default {IRC_HOST})")
    p.add_argument("--irc-port", type=int, default=IRC_PORT,
                   help=f"twitch chat IRC port (default {IRC_PORT})")
    p.add_argument("--verbose", action="store_true", help="log every chat bucket")
    p.add_argument("--stop-file", default=None,
                   help="exit gracefully when this file appears (used by the GUI)")
    return p


def main(argv=None):
    args = parse_args(argv)
    if getattr(args, "vod", None):
        # VOD mode: additive dispatch only -- the live path below is untouched.
        from vod_clipper import main as vod_main
        vod_argv = [args.vod,
                    "--layout", args.layout, "--cam", args.cam,
                    "--cam-zoom", str(args.cam_zoom),
                    "--aspect", args.aspect,
                    "--crf", str(args.crf), "--preset", args.preset,
                    "--model", args.model,
                    "--out-dir", args.clips_dir, "--log-dir", args.log_dir]
        if args.language:
            vod_argv += ["--language", args.language]
        if args.no_whisper:
            vod_argv.append("--no-whisper")
        # Live --height defaults to 1920; VOD defaults to 720 (no upscale
        # of the 720p section download), so only pass it when changed.
        if args.height != 1920:
            vod_argv += ["--height", str(args.height)]
        if args.ffmpeg_bin:
            vod_argv += ["--ffmpeg", args.ffmpeg_bin]
        if args.ffprobe_bin:
            vod_argv += ["--ffprobe", args.ffprobe_bin]
        if args.whisper_bin:
            vod_argv += ["--whisper", args.whisper_bin]
        return vod_main(vod_argv)
    args = prepare(args)
    return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        sys.exit(130)
