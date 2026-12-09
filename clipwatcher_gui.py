#!/usr/bin/env python3
"""Desktop front-end for clip-watcher — light professional UI.

Copyright (c) 2025 Ankur Yadav.
Licensed under CC BY-NC 4.0; see LICENSE.

Design system (Dec 2026, user-approved light direction — NOT dark):
warm-white canvas #FAFAF8, white surfaces, hairline borders, one orange
accent used only for the primary action. Sidebar navigation instead of
top tabs; large 9:16 preview; Top 10 as ranked score cards; log as a
collapsible drawer. Accent #EA580C is the audit page's refinement of
the brand orange #F97316 (same hue, darker for contrast on warm white).
Radii: cards 12px, buttons/inputs 8px (token section governs; the
Fluent 2 citation on the audit page says 8px/4px — recorded here as
the one inconsistency and resolved in favour of the token section).
"""

import hashlib
import importlib.util
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
from tkinter import filedialog, messagebox

import customtkinter as ctk

from clip_engine import no_window, resolve_binary

try:
    # First-run provisioning (frozen exe only auto-runs; on a dev
    # machine it only runs from the Settings button). Guarded so a
    # broken setup module can never stop the app from opening.
    import first_run_setup as _setup
except Exception:  # pragma: no cover - defensive
    _setup = None

ROOT = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(ROOT, "clip_watcher.py")
VOD = os.path.join(ROOT, "vod_clipper.py")


def _runtime_dir():
    """Where the app may write at runtime.

    Dev: next to the code (ROOT). Installed (frozen): %LOCALAPPDATA%
    so the install folder stays clean and uninstall never deletes
    the user's clips or working files.
    """
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ClipWatcher")
    return ROOT


def _default_clips_dir():
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.expanduser("~"), "Videos", "Clip Watcher")
    return os.path.join(ROOT, "clips")


STOP_FILE = os.path.join(_runtime_dir(), ".stop-request")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
VERSION = "1.0.0"

QUALITIES = ["best", "1080p60", "720p60", "480p30", "360p30", "worst"]
MODELS    = ["tiny", "base", "small", "medium", "large"]
CAM_ZOOM_MIN = 0.7
CAM_ZOOM_MAX = 1.5
CAM_ZOOM_DEFAULT = 1.0

# ── light professional tokens ─────────────────────────────────────────────
CANVAS       = "#FAFAF8"   # warm white
SURFACE      = "#FFFFFF"   # cards, main surfaces
SIDEBAR      = "#F8F7F5"   # sidebar / subtle
SIDEBAR_HOVER = "#F1F0ED"
BORDER       = "#E7E5E0"   # hairline, one step darker than the surface
TRACK        = "#E7E5E0"   # progress / slider track
TXT          = "#111111"
TXT_MUTED    = "#6B7280"
ACCENT       = "#EA580C"   # primary action ONLY (refined brand orange)
ACCENT_HO    = "#C2410C"
SUCCESS      = "#15803D"
WARNING      = "#92400E"
ERROR        = "#B91C1C"
ERROR_HO     = "#991B1B"
LOG_BG       = "#FFFFFF"
FONT_TITLE   = ("Segoe UI", 22, "bold")
FONT         = ("Segoe UI", 14)
FONT_BOLD    = ("Segoe UI", 14, "bold")
FONT_SM      = ("Segoe UI", 12)
FONT_SM_BOLD = ("Segoe UI", 12, "bold")
FONT_MONO    = ("Consolas", 10)

# Log text colours only (functional tags, never UI fills).
LOG_COLORS = {
    "[clip]":    "#EA580C",
    "[whisper]": "#0E7490",
    "[chat]":    "#1D4ED8",
    "[rec]":     "#15803D",
    "[watch]":   "#6B7280",
    "[vod]":     "#EA580C",
    "[gui]":     "#9CA3AF",
    "error":     "#B91C1C",
    "warning":   "#92400E",
}


def _fmt_hms(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


def _hms_to_seconds(text):
    try:
        h, m, s = text.split(":")
        return int(h) * 3600 + int(m) * 60 + int(s)
    except (ValueError, AttributeError):
        return 0


def _runtime_event(line):
    if line.startswith("[rec] recording ->"):
        return "recorder_state", "recording"
    if line.startswith("[rec] streamlink exited") and "retrying" in line:
        return "recorder_state", "retrying"
    if line.startswith("[rec] could not start streamlink"):
        return "recorder_state", "error"
    if line.startswith(("[rec] stream ended", "[watch] stream ended")):
        return "recorder_state", "ended"
    if line.startswith("[chat] connected to") or line.startswith(
            "[chat] YouTube: reading chat"):
        return "chat_state", "connected"
    if (line.startswith("[chat] pytchat not installed") or
            line.startswith("[chat] retry limit")):
        return "chat_state", "unavailable"
    if line.startswith("[chat] YouTube: stream not live yet"):
        return "chat_state", "waiting"
    if line.startswith("[chat]") and any(
            marker in line for marker in ("reconnecting in", "retrying in", "error:")):
        return "chat_state", "retrying"
    if line.startswith("[clip] SPIKE"):
        return "clip_state", "queued"
    if line.startswith("[clip] saved"):
        return "clip_state", "saved"
    if line.startswith(("[clip] ffmpeg failed", "[clip] error:")):
        return "clip_state", "error"
    if line.startswith("[clip] skipped"):
        return "clip_state", "skipped"
    if (line.startswith("[whisper] failed") or
            "caption burn failed" in line):
        return "clip_state", "subtitle_warning"
    if line.startswith("[gui] read error:"):
        return "recorder_state", "error"
    return None


def _runtime_status(recorder_state, chat_state, clip_state, stopping=False):
    if recorder_state == "error":
        return "Watcher error - see log", "error"
    if clip_state == "error":
        return "Clip failed - see log", "error"
    if stopping:
        return "Stopping - finishing queued clips", "warning"
    if recorder_state == "retrying":
        return "Stream interrupted - reconnecting", "warning"
    if recorder_state == "ended":
        return "Stream ended - finishing clips", "warning"
    if clip_state == "queued":
        return "Spike detected - clip queued", "active"
    if clip_state == "skipped":
        return "Clip skipped - see log", "warning"
    if clip_state == "subtitle_warning":
        return "Clip saved; subtitles failed - see log", "warning"
    if clip_state == "saved":
        return "Clip saved - recording continues", "active"
    if recorder_state == "starting":
        return "Starting stream and chat...", "active"
    if recorder_state == "recording":
        if chat_state == "unavailable":
            return "Recording only - chat unavailable", "warning"
        if chat_state == "retrying":
            return "Recording - chat reconnecting", "warning"
        if chat_state == "waiting":
            return "Recording - waiting for YouTube chat", "warning"
        if chat_state == "connected":
            return "Recording - chat connected", "active"
        return "Recording - connecting chat", "active"
    return "Idle - enter a channel or URL", "idle"


def _find_python():
    venv_py = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
    if not os.path.exists(venv_py):
        venv_py = os.path.join(ROOT, ".venv", "bin", "python")
    return venv_py if os.path.exists(venv_py) else sys.executable


PYTHON = _find_python()


def _worker_cmd(kind, args):
    """Command that runs the Live/VOD worker subprocess.

    On a dev machine (not frozen) this is exactly what it was before:
    [python, -u, clip_watcher.py | vod_clipper.py, ...args].
    In the frozen exe there is no .py file and no system Python, so
    the exe re-runs itself with --worker and main() below dispatches
    to clip_watcher.main / vod_clipper.main in-process. This is the
    one frozen-only behaviour change; the dev path is untouched.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker", kind] + list(args)
    script = CORE if kind == "live" else VOD
    return [PYTHON, "-u", script] + list(args)


# ── reusable widgets ────────────────────────────────────────────────────────

def _card(parent, **kw):
    return ctk.CTkFrame(parent, fg_color=SURFACE, border_color=BORDER,
                        border_width=1, corner_radius=12, **kw)


def _label(parent, text, font=FONT, color=TXT, **kw):
    return ctk.CTkLabel(parent, text=text, font=font, text_color=color,
                        fg_color="transparent", **kw)


def _entry(parent, textvariable, width=None):
    e = ctk.CTkEntry(parent, textvariable=textvariable, font=FONT,
                     text_color=TXT, fg_color=SURFACE, border_color=BORDER,
                     border_width=1, corner_radius=8, height=36)
    if width:
        e.configure(width=width * 10)
    return e


def _btn(parent, text, command, primary=False, width=None, danger=False):
    if primary:
        bg, fg, hov = ACCENT, "#ffffff", ACCENT_HO
    elif danger:
        bg, fg, hov = ERROR, "#ffffff", ERROR_HO
    else:
        bg, fg, hov = SURFACE, TXT, SIDEBAR_HOVER
    b = ctk.CTkButton(
        parent, text=text, command=command, font=FONT,
        text_color=fg, fg_color=bg, hover_color=hov,
        border_width=0 if (primary or danger) else 1, border_color=BORDER,
        corner_radius=8, height=36, cursor="hand2",
    )
    if width:
        b.configure(width=width * 10)
    return b


def _small_btn(parent, text, command, primary=False, width=None):
    b = _btn(parent, text, command, primary=primary)
    b.configure(height=28, font=FONT_SM)
    if width:
        b.configure(width=width)
    return b


def _dropdown(parent, variable, values, width=12):
    return ctk.CTkOptionMenu(
        parent, variable=variable, values=values, width=width * 10,
        font=FONT, text_color=TXT, fg_color=SURFACE,
        button_color=ACCENT, button_hover_color=ACCENT_HO,
        dropdown_fg_color=SURFACE, dropdown_text_color=TXT,
        dropdown_hover_color=SIDEBAR_HOVER, corner_radius=8, height=36,
    )


def _spinbox(parent, variable, width=6):
    return ctk.CTkEntry(parent, textvariable=variable, font=FONT,
                        text_color=TXT, fg_color=SURFACE,
                        border_color=BORDER, border_width=1,
                        corner_radius=8, height=36, width=width * 10,
                        justify="center")


def _sep(parent):
    return ctk.CTkFrame(parent, fg_color=BORDER, height=1, corner_radius=0)


def _chip(parent, text):
    f = ctk.CTkFrame(parent, fg_color=SIDEBAR_HOVER, corner_radius=12,
                     border_width=0)
    _label(f, text, font=FONT_SM, color=TXT_MUTED).pack(padx=8, pady=2)
    return f

# ── main app ────────────────────────────────────────────────────────────────

VIEW_TITLES = {
    "Live": ("Live", "Clip chat spikes as they happen"),
    "VOD": ("VOD", "Find the best moments in an uploaded video"),
    "Clips": ("Clips", "Your saved clips, newest first"),
    "Settings": ("Settings", "Output, defaults, diagnostics"),
}


class App:
    def __init__(self, root):
        self.root = root
        self.proc = None
        self.closing = False
        self.messages = queue.Queue()
        self.clip_paths = []
        self.clip_sig = None
        self.recorder_state = "idle"
        self.chat_state = "idle"
        self.clip_state = None
        self.stop_requested = False
        self.view = "Live"
        self._run_started_at = None
        self._vod_started_at = None
        self.spike_marks = []          # elapsed seconds of "[clip] SPIKE"
        self._log_lines = []           # (line, tag)
        self._log_expanded = False
        self._checking_updates = False

        # ── VOD state ──
        self.vod_proc = None
        self.vod_running = False
        self._vod_cutting = False  # cut re-prints Top 10; ignore those lines
        self.vod_moments = []          # parsed Top 10 dicts from vod_clipper
        self._selected_moment = None   # index into vod_moments
        self._deleted_moment = None    # (index, moment) for Undo
        self.vod_var = tk.StringVar()
        self.vod_top_var = tk.StringVar(value="10")
        self.vod_clip_var = tk.StringVar(value="30")
        self.vod_transcribe_var = tk.BooleanVar(value=False)
        self.vod_sort_var = tk.StringVar(value="Score")
        self.log_filter_var = tk.StringVar(value="All")

        # ── clips library state ──
        self._selected_clip_index = None
        self._latest_clip_path = None
        self.live_preview_image = None
        self.clips_preview_image = None
        self.vod_thumb_image = None

        root.title("Clip Watcher")
        root.geometry("1280x860")
        root.minsize(1100, 720)
        root.configure(fg_color=CANVAS)
        root.columnconfigure(0, minsize=216, weight=0)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        self.channel_var = tk.StringVar()
        self.min_var     = tk.StringVar(value="5")
        self.mult_var    = tk.StringVar(value="2.0")
        self.quality_var = tk.StringVar(value="best")
        self.model_var   = tk.StringVar(value="small")
        self.subs_var    = tk.BooleanVar(value=True)
        self.layout_var  = tk.StringVar(value="Facecam + gameplay")
        self.cam_var     = tk.StringVar(value="auto")
        self.clips_var   = tk.StringVar(value=_default_clips_dir())
        self._load_settings()

        self._build()
        self._refresh_clips()
        # First-run setup runs on a thread shortly after the window
        # opens, so a slow download can never block startup. It only
        # auto-runs in the frozen (installed) app — on a dev machine
        # it runs from Settings -> Download missing tools.
        self._setup_status = []
        self._setup_running = False
        self._setup_base = None  # tests may point this at a temp dir
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(100, self._pump)
        root.after(500, self._tick)
        root.after(400, self._start_first_run_setup)

    # ── shell: sidebar + header + content + status strip + log drawer ──────

    def _build(self):
        # ── sidebar (216px, NavigationView pattern) ──
        sb = ctk.CTkFrame(self.root, fg_color=SIDEBAR, corner_radius=0)
        sb.grid(row=0, column=0, sticky="nsew")
        sb.grid_propagate(False)

        _label(sb, "Clip Watcher", font=("Segoe UI", 18, "bold")).pack(
            anchor="w", padx=16, pady=(16, 0))
        _label(sb, "Live + VOD clipper", font=FONT_SM,
               color=TXT_MUTED).pack(anchor="w", padx=16, pady=(2, 16))

        self._nav_buttons = {}
        for name in ("Live", "VOD", "Clips", "Settings"):
            b = ctk.CTkButton(
                sb, text=name, command=lambda n=name: self._show_view(n),
                font=FONT, text_color=TXT, fg_color="transparent",
                hover_color=SIDEBAR_HOVER, border_width=0, corner_radius=8,
                height=40, anchor="w", cursor="hand2")
            b.pack(fill="x", padx=12, pady=2)
            self._nav_buttons[name] = b
        self.nav_clips_btn = self._nav_buttons["Clips"]

        spacer = ctk.CTkFrame(sb, fg_color="transparent")
        spacer.pack(fill="both", expand=True)

        _sep(sb).pack(fill="x", padx=16, pady=8)
        _label(sb, "Theme: Light", font=FONT_SM, color=TXT_MUTED).pack(
            anchor="w", padx=16, pady=(0, 2))
        _label(sb, f"Clip Watcher v{VERSION}", font=FONT_SM,
               color=TXT_MUTED).pack(anchor="w", padx=16, pady=(0, 8))
        _small_btn(sb, "Check for updates", self._check_updates).pack(
            fill="x", padx=12, pady=(0, 4))
        _small_btn(sb, "About", self._show_about).pack(
            fill="x", padx=12, pady=(0, 16))

        # ── main column ──
        main = ctk.CTkFrame(self.root, fg_color=CANVAS, corner_radius=0)
        main.grid(row=0, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        # ── header ──
        hdr = ctk.CTkFrame(main, fg_color=SURFACE, corner_radius=0)
        hdr.grid(row=0, column=0, sticky="ew")
        hdr.columnconfigure(1, weight=1)

        title_f = ctk.CTkFrame(hdr, fg_color="transparent")
        title_f.grid(row=0, column=0, sticky="w", padx=16, pady=12)
        self.view_title_lbl = _label(title_f, "Live", font=FONT_TITLE)
        self.view_title_lbl.pack(anchor="w")
        self.view_sub_lbl = _label(title_f, VIEW_TITLES["Live"][1],
                                   font=FONT_SM, color=TXT_MUTED)
        self.view_sub_lbl.pack(anchor="w", pady=(2, 0))

        self.pill = ctk.CTkFrame(hdr, fg_color=SIDEBAR_HOVER,
                                 corner_radius=16, border_width=0)
        self.pill.grid(row=0, column=2, padx=(8, 4), pady=12, sticky="e")
        self.pill_dot = _label(self.pill, "●", font=FONT_SM, color=TXT_MUTED)
        self.pill_dot.pack(side="left", padx=(10, 2))
        self.pill_lbl = _label(self.pill, "Idle", font=FONT_SM_BOLD,
                               color=TXT_MUTED)
        self.pill_lbl.pack(side="left", padx=(0, 10), pady=4)

        self.elapsed_lbl = _label(hdr, "Elapsed 00:00:00", font=FONT_SM,
                                  color=TXT_MUTED)
        self.elapsed_lbl.grid(row=0, column=3, padx=12, pady=12, sticky="e")

        self.header_btn = _btn(hdr, "Start watching", self.start,
                               primary=True)
        self.header_btn.grid(row=0, column=4, padx=(0, 16), pady=12,
                             sticky="e")
        # The header button doubles as the VOD "Find" button.
        self.vod_find_btn = self.header_btn

        hairline = ctk.CTkFrame(main, fg_color=BORDER, height=1,
                                corner_radius=0)
        hairline.grid(row=0, column=0, sticky="sew")

        # ── content (one frame per view, only one visible) ──
        self.content = ctk.CTkFrame(main, fg_color="transparent")
        self.content.grid(row=1, column=0, sticky="nsew", padx=16, pady=16)
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.views = {}
        self._build_live_view()
        self._build_vod_view()
        self._build_clips_view()
        self._build_settings_view()

        # ── status strip ──
        strip = ctk.CTkFrame(main, fg_color="transparent")
        strip.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 8))
        self.deps_lbl = _label(strip, self._deps_summary(), font=FONT_SM,
                               color=TXT_MUTED)
        self.deps_lbl.pack(side="left")
        _label(strip, "VOD default: Facecam + gameplay",
               font=FONT_SM, color=TXT_MUTED).pack(side="right")

        # ── log drawer (collapsed by default) ──
        drawer = _card(main)
        drawer.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 12))
        drawer.columnconfigure(1, weight=1)
        self.log_drawer = drawer

        _label(drawer, "Log", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=12, pady=10)
        self.log_last_lbl = _label(drawer, "No messages yet", font=FONT_SM,
                                   color=TXT_MUTED)
        self.log_last_lbl.grid(row=0, column=1, sticky="w", padx=8, pady=10)
        _dropdown(drawer, self.log_filter_var,
                  ["All", "Info", "Warning", "Error"], width=10).grid(
            row=0, column=2, padx=4, pady=6)
        self.log_filter_var.trace_add(
            "write", lambda *_a: self._apply_log_filter())
        _small_btn(drawer, "Copy", self._copy_log).grid(
            row=0, column=3, padx=4, pady=6)
        _small_btn(drawer, "Clear", self._clear_log).grid(
            row=0, column=4, padx=4, pady=6)
        self.log_toggle_btn = _small_btn(drawer, "Expand", self._toggle_log)
        self.log_toggle_btn.grid(row=0, column=5, padx=(4, 12), pady=6)

        self.log_body = ctk.CTkFrame(drawer, fg_color="transparent")
        self.log_body.grid(row=1, column=0, columnspan=6, sticky="nsew",
                           padx=12, pady=(0, 12))
        self.log_body.columnconfigure(0, weight=1)
        self.log_text = tk.Text(
            self.log_body, font=FONT_MONO, fg=TXT, bg=LOG_BG,
            relief="flat", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT,
            state="disabled", wrap="word", borderwidth=0, height=8)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_sb = tk.Scrollbar(self.log_body, orient="vertical",
                              command=self.log_text.yview,
                              bg=CANVAS, troughcolor=CANVAS, relief="flat")
        log_sb.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_sb.set)
        for tag, color in LOG_COLORS.items():
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.tag_configure("muted", foreground=TXT_MUTED)
        self.log_body.grid_remove()

        self._show_view("Live")

    # ── navigation ──────────────────────────────────────────────────────────

    def _show_view(self, name):
        self.view = name
        for key, btn in self._nav_buttons.items():
            if key == name:
                btn.configure(fg_color=SURFACE, border_width=1,
                              border_color=BORDER, hover_color=SURFACE)
            else:
                btn.configure(fg_color="transparent", border_width=0,
                              hover_color=SIDEBAR_HOVER)
        for key, frame in self.views.items():
            if key == name:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_remove()
        title, sub = VIEW_TITLES[name]
        self.view_title_lbl.configure(text=title)
        self.view_sub_lbl.configure(text=sub)
        if name == "Settings":
            self._refresh_diagnostics()
        self._sync_header()

    def _sync_header(self):
        """One primary action in the header, following the live state
        first, then the current view. Never two primary buttons."""
        live_running = self.proc is not None and self.proc.poll() is None
        b = self.header_btn
        if live_running:
            b.configure(text="■  Stop", command=self.stop, state="normal",
                        fg_color=ERROR, hover_color=ERROR_HO,
                        text_color="#ffffff", border_width=0)
        elif self.vod_running:
            b.configure(text="Analysing…", command=lambda: None,
                        state="disabled", fg_color=TRACK,
                        text_color=TXT_MUTED, border_width=0)
        elif self.view == "Live":
            b.configure(text="▶  Start watching", command=self.start,
                        state="normal", fg_color=ACCENT,
                        hover_color=ACCENT_HO, text_color="#ffffff",
                        border_width=0)
        elif self.view == "VOD":
            b.configure(text="Find Best Clips", command=self._vod_find,
                        state="normal", fg_color=ACCENT,
                        hover_color=ACCENT_HO, text_color="#ffffff",
                        border_width=0)
        elif self.view == "Clips":
            b.configure(text="Open folder", command=self._open_folder,
                        state="normal", fg_color=SURFACE,
                        hover_color=SIDEBAR_HOVER, text_color=TXT,
                        border_width=1, border_color=BORDER)
        else:  # Settings
            b.configure(text="Check for updates", command=self._check_updates,
                        state="normal", fg_color=SURFACE,
                        hover_color=SIDEBAR_HOVER, text_color=TXT,
                        border_width=1, border_color=BORDER)

    def _set_status(self, text, active=False, error=False, warning=False):
        if error:
            bg, dot, fg = "#FEF2F2", ERROR, ERROR
        elif warning:
            bg, dot, fg = "#FFFBEB", WARNING, WARNING
        elif active:
            bg, dot, fg = "#F0FDF4", SUCCESS, SUCCESS
        else:
            bg, dot, fg = SIDEBAR_HOVER, TXT_MUTED, TXT_MUTED
        self.pill.configure(fg_color=bg)
        self.pill_dot.configure(text_color=dot)
        self.pill_lbl.configure(text=text, text_color=fg)

    def _refresh_runtime_status(self):
        text, severity = _runtime_status(
            self.recorder_state, self.chat_state, self.clip_state,
            stopping=self.stop_requested)
        self._set_status(
            text, active=severity == "active",
            warning=severity == "warning", error=severity == "error")

    def _tick(self):
        started = self._run_started_at or self._vod_started_at
        if started:
            self.elapsed_lbl.configure(
                text="Elapsed " + _fmt_hms(time.time() - started))
        else:
            self.elapsed_lbl.configure(text="Elapsed 00:00:00")
        if self.proc is not None and self.proc.poll() is None \
                and self.view == "Live":
            self._draw_timeline()
        self.root.after(500, self._tick)

    def _deps_summary(self):
        ffmpeg = "ffmpeg ready" if shutil.which("ffmpeg") else "ffmpeg missing"
        # yt-dlp is a provisioned binary now (tools dir on PATH), not a
        # bundled library — check the binary, not the import.
        ytdlp = ("yt-dlp ready"
                 if shutil.which("yt-dlp") else "yt-dlp missing")
        streamlink = ("streamlink ready"
                      if importlib.util.find_spec("streamlink")
                      or shutil.which("streamlink")
                      else "streamlink missing")
        return f"{ffmpeg} · {ytdlp} · {streamlink} · Output: {self._clips_dir()}"

    # ── views ───────────────────────────────────────────────────────────────

    def _build_live_view(self):
        view = ctk.CTkFrame(self.content, fg_color="transparent")
        view.columnconfigure(0, weight=3)
        view.columnconfigure(1, weight=2)
        self.views["Live"] = view

        left = ctk.CTkFrame(view, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)

        # source card
        src = _card(left)
        src.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        src.columnconfigure(0, weight=1)
        _label(src, "Channel or live URL", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        self.channel_entry = _entry(src, self.channel_var)
        self.channel_entry.grid(row=1, column=0, sticky="ew",
                                padx=16, pady=(0, 4))
        self.channel_entry.bind("<Return>", lambda _e: self.start())
        _label(src, "Twitch name · @YouTubeHandle · stream URL",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=2, column=0, sticky="w", padx=16, pady=(0, 14))

        # options card — every original control, same defaults.
        # Three columns: the old five-across row requested 809px and
        # overflowed the 669px column (verified by measurement).
        opt = _card(left)
        opt.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        _label(opt, "Watch settings", font=FONT_BOLD).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(14, 6))

        def _opt_col(row, col, label, widget_fn):
            f = ctk.CTkFrame(opt, fg_color="transparent")
            f.grid(row=row, column=col, sticky="w", padx=(16, 12), pady=8)
            _label(f, label, color=TXT_MUTED, font=FONT_SM).pack(anchor="w")
            widget_fn(f).pack(anchor="w", pady=(4, 0))

        _opt_col(1, 0, "Min msgs / 10 s",
                 lambda p: _spinbox(p, self.min_var, width=7))
        _opt_col(1, 1, "Spike multiplier",
                 lambda p: _spinbox(p, self.mult_var, width=7))
        _opt_col(1, 2, "Quality",
                 lambda p: _dropdown(p, self.quality_var, QUALITIES, width=10))
        _opt_col(2, 0, "Whisper model",
                 lambda p: _dropdown(p, self.model_var, MODELS, width=10))

        sub_f = ctk.CTkFrame(opt, fg_color="transparent")
        sub_f.grid(row=2, column=1, sticky="w", padx=(16, 12), pady=8)
        _label(sub_f, "Subtitles", color=TXT_MUTED, font=FONT_SM).pack(
            anchor="w")
        ctk.CTkCheckBox(sub_f, text="", variable=self.subs_var,
                        fg_color=ACCENT, hover_color=ACCENT_HO,
                        border_color=BORDER, checkbox_width=20,
                        checkbox_height=20).pack(anchor="w", pady=(4, 0))

        _sep(opt).grid(row=3, column=0, columnspan=3, sticky="ew",
                       padx=16, pady=4)

        _opt_col(4, 0, "Clip layout",
                 lambda p: _dropdown(p, self.layout_var,
                                     ["Facecam + gameplay", "9:16 center crop"],
                                     width=18))
        _opt_col(4, 1, "Camera corner",
                 lambda p: _dropdown(p, self.cam_var,
                                     ["auto", "top-left", "top-right",
                                      "bottom-left", "bottom-right"], width=12))

        zoom_f = ctk.CTkFrame(opt, fg_color="transparent")
        zoom_f.grid(row=4, column=2, sticky="w", padx=(16, 12), pady=8)
        zoom_hdr = ctk.CTkFrame(zoom_f, fg_color="transparent")
        zoom_hdr.pack(fill="x")
        _label(zoom_hdr, "Face zoom", color=TXT_MUTED,
               font=FONT_SM).pack(side="left")
        self.cam_zoom_value = _label(zoom_hdr, "1.0x", color=TXT_MUTED,
                                     font=FONT_SM)
        self.cam_zoom_value.pack(side="right")
        self.cam_zoom_slider = ctk.CTkSlider(
            zoom_f, from_=CAM_ZOOM_MIN, to=CAM_ZOOM_MAX, number_of_steps=8,
            command=self._update_cam_zoom, width=160,
            fg_color=TRACK, progress_color=ACCENT, button_color=ACCENT,
            button_hover_color=ACCENT_HO)
        saved_zoom = getattr(self, "_saved_cam_zoom", CAM_ZOOM_DEFAULT)
        self.cam_zoom_slider.set(saved_zoom)
        self._update_cam_zoom(saved_zoom)
        self.cam_zoom_slider.pack(anchor="w", pady=(4, 0))

        folder_f = ctk.CTkFrame(opt, fg_color="transparent")
        folder_f.grid(row=5, column=0, columnspan=3, sticky="ew",
                      padx=16, pady=(4, 14))
        folder_f.columnconfigure(0, weight=1)
        _label(folder_f, "Clips folder", color=TXT_MUTED,
               font=FONT_SM).grid(row=0, column=0, columnspan=3, sticky="w",
                                  pady=(0, 4))
        _entry(folder_f, self.clips_var).grid(row=1, column=0, sticky="ew",
                                              padx=(0, 8))
        _btn(folder_f, "Browse", self._browse, width=10).grid(
            row=1, column=1, padx=(0, 6))
        _btn(folder_f, "Open folder", self._open_folder, width=11).grid(
            row=1, column=2)

        _label(left, "Watches the live chat — clips appear in Clips when "
                     "chat spikes.", font=FONT_SM, color=TXT_MUTED).grid(
            row=2, column=0, sticky="w")

        # right column: large 9:16 preview + spike timeline
        right = ctk.CTkFrame(view, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right.columnconfigure(0, weight=1)

        prev_card = _card(right)
        prev_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        prev_card.columnconfigure(0, weight=1)
        _label(prev_card, "Latest clip", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(prev_card, "9:16 preview", font=FONT_SM,
               color=TXT_MUTED).grid(row=1, column=0, sticky="w",
                                     padx=16, pady=(0, 8))
        self.live_preview_label = tk.Label(
            prev_card, text="No clips yet\nStart watching to capture "
                            "your first clip.",
            font=FONT_SM, fg=TXT_MUTED, bg=SIDEBAR_HOVER,
            width=30, height=24, wraplength=280, compound="center",
            highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT)
        self.live_preview_label.grid(row=2, column=0, padx=16, pady=(0, 8))
        self.live_preview_name = _label(prev_card, "", font=FONT_SM,
                                        color=TXT_MUTED)
        self.live_preview_name.grid(row=3, column=0, sticky="w",
                                    padx=16, pady=(0, 14))

        tl_card = _card(right)
        tl_card.grid(row=1, column=0, sticky="ew")
        tl_card.columnconfigure(0, weight=1)
        _label(tl_card, "Chat spikes", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(tl_card, "Each mark is a chat spike while watching.",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        self.spike_canvas = tk.Canvas(
            tl_card, bg=SURFACE, height=56, highlightthickness=0)
        self.spike_canvas.grid(row=2, column=0, sticky="ew",
                               padx=16, pady=(0, 8))
        self.spike_canvas.bind("<Configure>",
                               lambda _e: self._draw_timeline())
        self.spike_canvas.bind("<Button-1>", self._timeline_click)
        self.live_stats_lbl = _label(tl_card, "Spikes: 0 · Clips: 0",
                                     font=FONT_SM, color=TXT_MUTED)
        self.live_stats_lbl.grid(row=3, column=0, sticky="w",
                                 padx=16, pady=(0, 14))

    def _build_vod_view(self):
        view = ctk.CTkFrame(self.content, fg_color="transparent")
        view.columnconfigure(0, weight=3)
        view.columnconfigure(1, weight=2)
        self.views["VOD"] = view

        left = ctk.CTkFrame(view, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)

        src = _card(left)
        src.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        src.columnconfigure(0, weight=1)
        _label(src, "Video link or file", font=FONT_BOLD).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(14, 4))
        self.vod_entry = _entry(src, self.vod_var)
        self.vod_entry.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 4))
        self.vod_entry.bind("<Return>", lambda _e: self._vod_find())
        _btn(src, "Browse file", self._vod_browse_file).grid(
            row=1, column=1, padx=(8, 16), pady=(0, 4))
        _label(src, "YouTube / Twitch VOD / Kick URL, or a local video — "
                    "any kind, not just gaming",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=2, column=0, columnspan=2, sticky="w", padx=16, pady=(0, 14))

        opt = _card(left)
        opt.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        _label(opt, "Find settings", font=FONT_BOLD).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(14, 6))

        def _vod_opt_col(col, label, widget_fn):
            f = ctk.CTkFrame(opt, fg_color="transparent")
            f.grid(row=1, column=col, sticky="w", padx=(16, 12), pady=8)
            _label(f, label, color=TXT_MUTED, font=FONT_SM).pack(anchor="w")
            widget_fn(f).pack(anchor="w", pady=(4, 0))

        _vod_opt_col(0, "Top moments",
                     lambda p: _spinbox(p, self.vod_top_var, width=7))
        _vod_opt_col(1, "Clip length (s)",
                     lambda p: _spinbox(p, self.vod_clip_var, width=7))

        tr_f = ctk.CTkFrame(opt, fg_color="transparent")
        tr_f.grid(row=1, column=2, sticky="w", padx=(16, 12), pady=8)
        _label(tr_f, "Transcribe with Whisper", color=TXT_MUTED,
               font=FONT_SM).pack(anchor="w")
        ctk.CTkCheckBox(tr_f, text="", variable=self.vod_transcribe_var,
                        fg_color=ACCENT, hover_color=ACCENT_HO,
                        border_color=BORDER, checkbox_width=20,
                        checkbox_height=20).pack(anchor="w", pady=(4, 0))
        _label(tr_f, "Slow — only if no captions found",
               color=TXT_MUTED, font=FONT_SM).pack(anchor="w")

        _label(opt, "Layout, Quality, Whisper model and Subtitles come "
                    "from the Live settings — VOD uses the same settings.",
               font=FONT_SM, color=TXT_MUTED, wraplength=520).grid(
            row=2, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 14))

        # honest progress: indeterminate bar + real stage text, never a %
        self.vod_progress_frame = _card(left)
        self.vod_progress_frame.grid(row=2, column=0, sticky="ew",
                                     pady=(0, 12))
        self.vod_progress_frame.columnconfigure(0, weight=1)
        self.vod_stage_lbl = _label(self.vod_progress_frame,
                                    "Analysing video…", font=FONT_SM,
                                    color=TXT_MUTED)
        self.vod_stage_lbl.grid(row=0, column=0, sticky="w",
                                padx=16, pady=(12, 4))
        self.vod_progress = ctk.CTkProgressBar(
            self.vod_progress_frame, mode="indeterminate",
            fg_color=TRACK, progress_color=ACCENT, height=8,
            corner_radius=4)
        self.vod_progress.grid(row=1, column=0, sticky="ew",
                               padx=16, pady=(0, 14))
        self.vod_progress_frame.grid_remove()

        act = ctk.CTkFrame(left, fg_color="transparent")
        act.grid(row=3, column=0, sticky="ew")
        self.vod_cut_btn = _btn(act, "Cut Selected Clip", self._vod_cut)
        self.vod_cut_btn.configure(state="disabled", text_color=TXT_MUTED)
        self.vod_cut_btn.pack(side="left")
        _label(left, "Find lists the Top 10 moments. Select one on the "
                     "right, then Cut.", font=FONT_SM,
               color=TXT_MUTED).grid(row=4, column=0, sticky="w",
                                     pady=(10, 0))

        # right column: ranked Top 10 score cards
        right = ctk.CTkFrame(view, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)

        top_card = _card(right)
        top_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        top_card.columnconfigure(0, weight=1)
        top_hdr = ctk.CTkFrame(top_card, fg_color="transparent")
        top_hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 4))
        _label(top_hdr, "Top moments", font=FONT_BOLD).pack(side="left")
        self.vod_undo_btn = _small_btn(top_hdr, "Undo delete",
                                       self._vod_undo_delete)
        self.vod_undo_btn.configure(state="disabled", text_color=TXT_MUTED)
        self.vod_undo_btn.pack(side="right")
        ctk.CTkSegmentedButton(
            top_card, values=["Score", "Newest"],
            variable=self.vod_sort_var, command=self._on_vod_sort,
            font=FONT_SM, fg_color=SIDEBAR_HOVER,
            selected_color=SURFACE, selected_hover_color=SURFACE,
            unselected_color=SIDEBAR_HOVER,
            unselected_hover_color=BORDER, text_color=TXT,
            corner_radius=8, height=32).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        self.vod_thumb_label = tk.Label(
            top_card, text="Select a moment to preview it here.",
            font=FONT_SM, fg=TXT_MUTED, bg=SIDEBAR_HOVER,
            width=40, height=8, wraplength=320, compound="center",
            highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT)
        self.vod_thumb_label.grid(row=2, column=0, padx=16, pady=(0, 14))

        self.vod_scroll = ctk.CTkScrollableFrame(
            right, fg_color="transparent", corner_radius=0)
        self.vod_scroll.grid(row=1, column=0, sticky="nsew")
        self.vod_empty_lbl = _label(
            self.vod_scroll,
            "No moments yet.\n\nPaste a link or choose a file, then press "
            "Find Best Clips in the header.",
            font=FONT, color=TXT_MUTED)
        self.vod_empty_lbl.pack(padx=16, pady=24)

    def _build_clips_view(self):
        view = ctk.CTkFrame(self.content, fg_color="transparent")
        view.columnconfigure(0, weight=1)
        view.columnconfigure(1, weight=2)
        self.views["Clips"] = view

        prev_card = _card(view)
        prev_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        prev_card.columnconfigure(0, weight=1)
        _label(prev_card, "Preview", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(prev_card, "9:16 preview", font=FONT_SM,
               color=TXT_MUTED).grid(row=1, column=0, sticky="w",
                                     padx=16, pady=(0, 8))
        self.clips_preview_label = tk.Label(
            prev_card, text="Select a clip to preview",
            font=FONT_SM, fg=TXT_MUTED, bg=SIDEBAR_HOVER,
            width=30, height=24, wraplength=280, compound="center",
            highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT)
        self.clips_preview_label.grid(row=2, column=0, padx=16, pady=(0, 8))
        self.clips_preview_name = _label(prev_card, "", font=FONT_SM,
                                         color=TXT_MUTED)
        self.clips_preview_name.grid(row=3, column=0, sticky="w",
                                     padx=16, pady=(0, 14))

        lib_card = _card(view)
        lib_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        lib_card.columnconfigure(0, weight=1)
        lib_card.rowconfigure(2, weight=1)
        lib_hdr = ctk.CTkFrame(lib_card, fg_color="transparent")
        lib_hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 4))
        self.clips_title = _label(lib_hdr, "Clips", font=FONT_BOLD)
        self.clips_title.pack(side="left")
        _small_btn(lib_hdr, "Open folder", self._open_folder).pack(
            side="right")
        _label(lib_card, "Double-click a clip to play it.",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        self.clips_scroll = ctk.CTkScrollableFrame(
            lib_card, fg_color="transparent", corner_radius=0)
        self.clips_scroll.grid(row=2, column=0, sticky="nsew",
                               padx=8, pady=(0, 12))
        self.clips_empty_lbl = _label(
            self.clips_scroll,
            "No clips yet.\n\nYour clips will appear here, newest first.",
            font=FONT, color=TXT_MUTED)
        self.clips_empty_lbl.pack(padx=16, pady=24)
        self._clip_rows = []

    def _build_settings_view(self):
        view = ctk.CTkScrollableFrame(self.content, fg_color="transparent",
                                      corner_radius=0)
        view.columnconfigure(0, weight=1)
        self.views["Settings"] = view

        out = _card(view)
        out.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        out.columnconfigure(0, weight=1)
        _label(out, "Output", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(out, "Clips are saved here. This folder is never deleted "
                    "on uninstall.", font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        row = ctk.CTkFrame(out, fg_color="transparent")
        row.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))
        row.columnconfigure(0, weight=1)
        _entry(row, self.clips_var).grid(row=0, column=0, sticky="ew",
                                         padx=(0, 8))
        _btn(row, "Browse", self._browse).grid(row=0, column=1, padx=(0, 6))
        _btn(row, "Open folder", self._open_folder).grid(row=0, column=2)

        defaults = _card(view)
        defaults.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        defaults.columnconfigure(0, weight=1)
        _label(defaults, "Clip defaults", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(defaults, "Shared — Live and VOD use the same settings.",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        grid = ctk.CTkFrame(defaults, fg_color="transparent")
        grid.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))

        def _set_col(col, label, widget_fn):
            f = ctk.CTkFrame(grid, fg_color="transparent")
            f.grid(row=0, column=col, sticky="w", padx=(0, 16))
            _label(f, label, color=TXT_MUTED, font=FONT_SM).pack(anchor="w")
            widget_fn(f).pack(anchor="w", pady=(4, 0))

        _set_col(0, "Clip length",
                 lambda p: ctk.CTkSegmentedButton(
                     p, values=["30", "45", "60"],
                     variable=self.vod_clip_var, font=FONT_SM,
                     fg_color=SIDEBAR_HOVER, selected_color=SURFACE,
                     selected_hover_color=SURFACE,
                     unselected_color=SIDEBAR_HOVER,
                     unselected_hover_color=BORDER, text_color=TXT,
                     corner_radius=8, height=32))
        _set_col(1, "Clip layout",
                 lambda p: _dropdown(p, self.layout_var,
                                     ["Facecam + gameplay", "9:16 center crop"],
                                     width=18))
        _set_col(2, "Whisper model",
                 lambda p: _dropdown(p, self.model_var, MODELS, width=10))
        _set_col(3, "Quality",
                 lambda p: _dropdown(p, self.quality_var, QUALITIES, width=10))
        sub_f = ctk.CTkFrame(grid, fg_color="transparent")
        sub_f.grid(row=0, column=4, sticky="w", padx=(0, 16))
        _label(sub_f, "Subtitles", color=TXT_MUTED, font=FONT_SM).pack(
            anchor="w")
        ctk.CTkCheckBox(sub_f, text="", variable=self.subs_var,
                        fg_color=ACCENT, hover_color=ACCENT_HO,
                        border_color=BORDER, checkbox_width=20,
                        checkbox_height=20).pack(anchor="w", pady=(4, 0))

        app_card = _card(view)
        app_card.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        app_card.columnconfigure(0, weight=1)
        _label(app_card, "Appearance", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(app_card, "Theme: Light. Light is the product theme — a "
                         "dark variant may be added later as a setting, "
                         "never as the default.",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 14))

        setup = _card(view)
        setup.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        setup.columnconfigure(0, weight=1)
        _label(setup, "First-run setup", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        self.setup_lbl = _label(setup, "Checking tools and models…",
                                font=FONT_SM, color=TXT_MUTED)
        self.setup_lbl.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        self.setup_progress = ctk.CTkProgressBar(
            setup, fg_color=TRACK, progress_color=ACCENT, height=8)
        self.setup_progress.grid(row=2, column=0, sticky="ew", padx=16,
                                 pady=(0, 8))
        self.setup_progress.grid_remove()
        self.setup_btn = _small_btn(
            setup, "Download missing tools",
            lambda: self._start_first_run_setup(force=True))
        self.setup_btn.grid(row=3, column=0, sticky="w", padx=16, pady=(0, 8))
        _label(setup, "On Windows, tools and models install into "
                      "%LOCALAPPDATA%\\ClipWatcher after you install the "
                      "app — about 100 MB for ffmpeg + yt-dlp, plus the "
                      "face model (~1 MB). The Whisper model downloads on "
                      "first use (~150 MB for base). Nothing here is "
                      "downloaded twice.",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=4, column=0, sticky="w", padx=16, pady=(0, 14))

        diag = _card(view)
        diag.grid(row=4, column=0, sticky="ew", pady=(0, 12))
        diag.columnconfigure(0, weight=1)
        _label(diag, "Diagnostics", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        self.diag_lbl = _label(diag, "Checking…", font=FONT_SM,
                               color=TXT_MUTED)
        self.diag_lbl.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        _small_btn(diag, "Copy diagnostics",
                   self._copy_diagnostics).grid(
            row=2, column=0, sticky="w", padx=16, pady=(0, 14))

        about = _card(view)
        about.grid(row=5, column=0, sticky="ew")
        about.columnconfigure(0, weight=1)
        _label(about, "Updates & About", font=FONT_BOLD).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 4))
        _label(about, f"Clip Watcher v{VERSION} — created by Ankur Yadav. "
                      "Licensed under CC BY-NC 4.0.",
               font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=16, pady=(0, 8))
        btns = ctk.CTkFrame(about, fg_color="transparent")
        btns.grid(row=2, column=0, sticky="w", padx=16, pady=(0, 14))
        _small_btn(btns, "Check for updates", self._check_updates).pack(
            side="left", padx=(0, 8))
        _small_btn(btns, "About", self._show_about).pack(side="left")

    # ── VOD: ranked score cards ─────────────────────────────────────────────

    def _on_vod_sort(self, _value):
        self._render_vod_moments()

    def _vod_sorted_moments(self):
        moments = list(self.vod_moments)
        if self.vod_sort_var.get() == "Newest":
            moments.sort(key=lambda m: m.get("seconds", 0))
        else:
            moments.sort(key=lambda m: -m.get("score", 0))
        return moments

    def _render_vod_moments(self):
        for card in getattr(self, "_vod_cards", []):
            card.destroy()
        self._vod_cards = []
        if not self.vod_moments:
            self.vod_empty_lbl.pack(padx=16, pady=24)
            self._selected_moment = None
            self.vod_cut_btn.configure(state="disabled",
                                       text_color=TXT_MUTED)
            return
        self.vod_empty_lbl.pack_forget()
        for moment in self._vod_sorted_moments():
            idx = self.vod_moments.index(moment)
            card = self._vod_moment_card(self.vod_scroll, moment, idx)
            card.pack(fill="x", padx=4, pady=4)
            self._vod_cards.append(card)
        self._vod_refresh_selection()

    def _vod_moment_card(self, parent, moment, idx):
        # Rank + score on the top row, hook full-width below: the old
        # three-across row requested 475px and overflowed the 384px
        # viewport (verified by measurement).
        card = ctk.CTkFrame(parent, fg_color=SURFACE, border_color=BORDER,
                            border_width=1, corner_radius=12)
        card.columnconfigure(0, weight=1)
        moment["_card"] = card

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 0))
        top.columnconfigure(0, weight=1)
        rank = _label(top, f"#{moment['rank']}",
                      font=("Segoe UI", 16, "bold"), color=TXT_MUTED)
        rank.grid(row=0, column=0, sticky="w")
        score_f = ctk.CTkFrame(top, fg_color="transparent")
        score_f.grid(row=0, column=1, sticky="e")
        _label(score_f, str(moment["score"]),
               font=("Segoe UI", 16, "bold")).pack(side="left", padx=(0, 8))
        bar = ctk.CTkProgressBar(score_f, width=90, height=8,
                                 fg_color=TRACK, progress_color=TXT,
                                 corner_radius=4)
        bar.set(max(0, min(100, moment["score"])) / 100)
        bar.pack(side="left", pady=(4, 0))
        _label(score_f, "Clip score", font=FONT_SM,
               color=TXT_MUTED).pack(side="left", padx=(8, 0))

        hook = _label(card, moment["text"] or moment["reason"],
                      font=FONT)
        hook.grid(row=1, column=0, sticky="w", padx=12, pady=(8, 0))
        hook.configure(wraplength=330, justify="left", anchor="nw")

        chips = ctk.CTkFrame(card, fg_color="transparent")
        chips.grid(row=2, column=0, sticky="w",
                   padx=12, pady=(8, 4))
        _chip(chips, moment["time"]).pack(side="left", padx=(0, 6))
        _chip(chips, f"{self.vod_clip_var.get()}s").pack(
            side="left", padx=(0, 6))
        _label(chips, moment["reason"], font=FONT_SM,
               color=TXT_MUTED).pack(side="left")

        acts = ctk.CTkFrame(card, fg_color="transparent")
        acts.grid(row=3, column=0, sticky="w",
                  padx=12, pady=(0, 12))
        _small_btn(acts, "Preview",
                   lambda i=idx: self._vod_select(i, preview=True),
                   width=80).pack(side="left", padx=(0, 6))
        _small_btn(acts, "Cut",
                   lambda i=idx: self._vod_cut(i), width=80).pack(
            side="left", padx=(0, 6))
        _small_btn(acts, "Remove",
                   lambda i=idx: self._vod_remove_moment(i),
                   width=80).pack(side="left")

        for widget in (card, top, rank, hook):
            widget.bind("<Button-1>",
                        lambda _e, i=idx: self._vod_select(i))
        return card

    def _vod_select(self, idx, preview=False):
        if idx is None or idx >= len(self.vod_moments):
            return
        self._selected_moment = idx
        self._vod_refresh_selection()
        moment = self.vod_moments[idx]
        self._set_status(
            f"Selected #{moment['rank']} at {moment['time']} "
            f"(score {moment['score']}) — press Cut Selected Clip",
            active=True)
        if preview:
            self._vod_preview_thumb(moment)

    def _vod_refresh_selection(self):
        sel = self._selected_moment
        ok = (not self.vod_running and sel is not None
              and sel < len(self.vod_moments))
        self.vod_cut_btn.configure(
            state="normal" if ok else "disabled",
            text_color=TXT if ok else TXT_MUTED)
        for moment in self.vod_moments:
            card = moment.get("_card")
            if card is not None and card.winfo_exists():
                is_sel = (self.vod_moments.index(moment) == sel)
                card.configure(border_color=ACCENT if is_sel else BORDER,
                               border_width=2 if is_sel else 1)

    def _vod_preview_thumb(self, moment):
        source = self.vod_var.get().strip()
        if not source or not os.path.isfile(source):
            self.vod_thumb_label.config(
                image="", text="Preview available after cutting — "
                               "select Cut to save the clip.")
            self.vod_thumb_image = None
            return
        self.vod_thumb_label.config(text="Loading preview...", image="")
        threading.Thread(target=self._make_moment_thumb, args=(moment,),
                         daemon=True).start()

    def _make_moment_thumb(self, moment):
        source = self.vod_var.get().strip()
        try:
            cache_dir = os.path.join(tempfile.gettempdir(),
                                     "clip-watcher-previews")
            os.makedirs(cache_dir, exist_ok=True)
            out = os.path.join(
                cache_dir,
                f"vod-{moment['rank']}-{hashlib.sha256(source.encode()).hexdigest()[:10]}.png")
            if not os.path.isfile(out):
                ffmpeg_bin = resolve_binary(None, "ffmpeg") or "ffmpeg"
                subprocess.run(
                    [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                     "-ss", str(moment.get("seconds", 0)), "-i", source,
                     "-frames:v", "1",
                     "-vf", "scale=270:152:force_original_aspect_ratio=decrease,"
                            "pad=270:152:(ow-iw)/2:(oh-ih)/2",
                     "-f", "image2", out],
                    check=True, stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE, timeout=30,
                    **no_window())
            self.messages.put(("vod_thumb", (moment["rank"], out, None)))
        except (OSError, subprocess.SubprocessError) as exc:
            self.messages.put(("vod_thumb", (moment["rank"], None, str(exc))))

    def _show_vod_thumb(self, rank, path, error):
        if error or not path:
            self.vod_thumb_label.config(
                image="", text=f"Preview unavailable\n{(error or '')[:120]}")
            self.vod_thumb_image = None
            return
        try:
            image = tk.PhotoImage(file=path)
        except tk.TclError as exc:
            self.vod_thumb_label.config(text=f"Preview unavailable\n{exc}")
            self.vod_thumb_image = None
            return
        self.vod_thumb_image = image
        self.vod_thumb_label.config(image=image, text="")

    def _vod_remove_moment(self, idx):
        if idx >= len(self.vod_moments):
            return
        self._deleted_moment = (idx, self.vod_moments.pop(idx))
        if self._selected_moment == idx:
            self._selected_moment = None
        elif self._selected_moment is not None and self._selected_moment > idx:
            self._selected_moment -= 1
        self.vod_undo_btn.configure(state="normal", text_color=TXT)
        self._render_vod_moments()
        self._set_status("Moment removed — Undo is available", warning=True)

    def _vod_undo_delete(self):
        if not self._deleted_moment:
            return
        idx, moment = self._deleted_moment
        self._deleted_moment = None
        self.vod_moments.insert(min(idx, len(self.vod_moments)), moment)
        self.vod_undo_btn.configure(state="disabled", text_color=TXT_MUTED)
        self._render_vod_moments()
        self._set_status("Moment restored", active=True)

    # ── clips library ───────────────────────────────────────────────────────

    def _select_clip(self, idx):
        if idx is None or idx >= len(self.clip_paths):
            return
        self._selected_clip_index = idx
        for i, (_path, frame) in enumerate(self._clip_rows):
            frame.configure(border_color=ACCENT if i == idx else BORDER,
                            border_width=2 if i == idx else 1)
        path = self.clip_paths[idx]
        self.clips_preview_name.configure(text=os.path.basename(path))
        self._preview_selected(path)

    def _clip_row(self, parent, path, idx):
        frame = ctk.CTkFrame(parent, fg_color=SURFACE, border_color=BORDER,
                             border_width=1, corner_radius=12)
        frame.columnconfigure(0, weight=1)
        try:
            size_mb = os.path.getsize(path) / (1024 * 1024)
            mtime = time.strftime("%H:%M",
                                  time.localtime(os.path.getmtime(path)))
            meta = f"{size_mb:.1f} MB · {mtime}"
        except OSError:
            meta = ""
        name = _label(frame, os.path.basename(path), font=FONT_BOLD)
        name.grid(row=0, column=0, sticky="w", padx=12, pady=(10, 0))
        _label(frame, meta, font=FONT_SM, color=TXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=12, pady=(0, 10))
        _small_btn(frame, "Open",
                   lambda p=path: self._open_clip(p), width=80).grid(
            row=0, column=1, rowspan=2, padx=12, pady=8)
        for widget in (frame, name):
            widget.bind("<Button-1>",
                        lambda _e, i=idx: self._select_clip(i))
            widget.bind("<Double-Button-1>",
                        lambda _e, p=path: self._open_clip(p))
        return frame

    # ── spike timeline ──────────────────────────────────────────────────────

    def _draw_timeline(self):
        canvas = self.spike_canvas
        try:
            width = canvas.winfo_width()
        except tk.TclError:
            return
        if width < 40:
            width = 360
        height = 56
        canvas.delete("all")
        elapsed = 0
        if self._run_started_at:
            elapsed = time.time() - self._run_started_at
        window = max(60.0, elapsed, max(self.spike_marks, default=0) + 10)
        pad = 8
        span = width - 2 * pad
        y = height // 2
        canvas.create_line(pad, y, width - pad, y, fill=BORDER, width=2)
        for mark in self.spike_marks:
            x = pad + (mark / window) * span
            canvas.create_line(x, y - 14, x, y + 14, fill=ACCENT, width=3)
            canvas.create_oval(x - 3, y - 17, x + 3, y - 11,
                               fill=ACCENT, outline="")
        canvas.create_text(pad, height - 8, text="0:00", anchor="sw",
                           font=("Segoe UI", 9), fill=TXT_MUTED)
        canvas.create_text(width - pad, height - 8,
                           text=_fmt_hms(window), anchor="se",
                           font=("Segoe UI", 9), fill=TXT_MUTED)

    def _timeline_click(self, event):
        if not self.spike_marks:
            return
        try:
            width = self.spike_canvas.winfo_width()
        except tk.TclError:
            return
        elapsed = 0
        if self._run_started_at:
            elapsed = time.time() - self._run_started_at
        window = max(60.0, elapsed, max(self.spike_marks) + 10)
        pad = 8
        span = max(1, width - 2 * pad)
        clicked = max(0.0, (event.x - pad) / span) * window
        nearest = min(self.spike_marks, key=lambda m: abs(m - clicked))
        self._set_status(f"Spike at {_fmt_hms(nearest)} — clip queued",
                         active=True)

    # ── log drawer ──────────────────────────────────────────────────────────

    def _log_level(self, line, tag):
        low = line.lower()
        if tag == "error" or "error" in low or "failed" in low:
            return "Error"
        if tag == "warning" or "warning" in low:
            return "Warning"
        return "Info"

    def _log(self, line):
        tag = "muted"
        low = line.lower()
        for key in LOG_COLORS:
            if key in low:
                tag = key
                break
        self._log_lines.append((line, tag))
        if len(self._log_lines) > 3000:
            del self._log_lines[:500]
        self.log_last_lbl.configure(text="last: " + line[:90])
        if self._log_level(line, tag) == self.log_filter_var.get() \
                or self.log_filter_var.get() == "All":
            self.log_text.configure(state="normal")
            self.log_text.insert("end", line + "\n", tag)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

    def _apply_log_filter(self):
        wanted = self.log_filter_var.get()
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        for line, tag in self._log_lines:
            if wanted == "All" or self._log_level(line, tag) == wanted:
                self.log_text.insert("end", line + "\n", tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _copy_log(self):
        text = "\n".join(line for line, _tag in self._log_lines)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._set_status("Log copied to clipboard", active=True)

    def _clear_log(self):
        self._log_lines.clear()
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.log_last_lbl.configure(text="No messages yet")

    def _toggle_log(self):
        self._log_expanded = not self._log_expanded
        if self._log_expanded:
            self.log_body.grid()
            self.log_toggle_btn.configure(text="Collapse")
        else:
            self.log_body.grid_remove()
            self.log_toggle_btn.configure(text="Expand")

    def _update_cam_zoom(self, value):
        self.cam_zoom_value.configure(text=f"{float(value):.1f}x")

    # ── clips folder / opening ──────────────────────────────────────────────

    def _clips_dir(self):
        return os.path.abspath(os.path.expanduser(
            self.clips_var.get().strip() or os.path.join(ROOT, "clips")))

    def _browse(self):
        chosen = filedialog.askdirectory(initialdir=self._clips_dir(),
                                         title="Where should clips go?")
        if chosen:
            self.clips_var.set(os.path.normpath(chosen))
            self.deps_lbl.configure(text=self._deps_summary())

    def _open_folder(self):
        folder = self._clips_dir()
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Clip Watcher", f"Cannot create folder:\n{exc}")
            return
        self._open_path(folder)

    def _open_path(self, path):
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            messagebox.showerror("Clip Watcher", str(exc))

    def _open_clip(self, path=None):
        if path is None:
            if self._selected_clip_index is None:
                return
            path = self.clip_paths[self._selected_clip_index]
        self._open_path(path)

    # ── preview machinery ───────────────────────────────────────────────────

    def _preview_selected(self, path):
        self.clips_preview_label.config(text="Loading preview...", image="")
        self.clips_preview_image = None
        threading.Thread(target=self._make_preview, args=(path, "clips"),
                         daemon=True).start()

    def _make_preview(self, path, target):
        try:
            stat = os.stat(path)
            identity = (os.path.normcase(os.path.abspath(path)) +
                        f":{stat.st_size}:{stat.st_mtime_ns}")
            cache_name = hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".png"
            cache_dir = os.path.join(tempfile.gettempdir(), "clip-watcher-previews")
            os.makedirs(cache_dir, exist_ok=True)
            preview_path = os.path.join(cache_dir, cache_name)
            if not os.path.isfile(preview_path):
                last_error = None
                ffmpeg_bin = resolve_binary(None, "ffmpeg") or "ffmpeg"
                temp_preview = f"{preview_path}.{threading.get_ident()}.tmp.png"
                for seek in ("1", "0"):
                    try:
                        subprocess.run(
                            [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                             "-ss", seek, "-i", path, "-frames:v", "1",
                             "-vf", "scale=270:480:force_original_aspect_ratio=decrease,"
                                    "pad=270:480:(ow-iw)/2:(oh-ih)/2",
                             "-f", "image2", temp_preview],
                            check=True, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=30,
                            **no_window(),
                        )
                        if (not os.path.isfile(temp_preview) or
                                os.path.getsize(temp_preview) == 0):
                            last_error = "ffmpeg produced an empty preview"
                            if os.path.isfile(temp_preview):
                                os.remove(temp_preview)
                            continue
                        os.replace(temp_preview, preview_path)
                        break
                    except subprocess.CalledProcessError as exc:
                        last_error = (
                            exc.stderr.decode("utf-8", errors="replace").strip()
                            if exc.stderr else str(exc)
                        )
                        if os.path.isfile(temp_preview):
                            os.remove(temp_preview)
                if (not os.path.isfile(preview_path) or
                        os.path.getsize(preview_path) == 0):
                    raise RuntimeError(last_error or "ffmpeg could not create a preview")
            self.messages.put(("preview", (target, path, preview_path, None)))
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            self.messages.put(("preview", (target, path, None, str(exc))))

    def _show_preview(self, target, path, preview_path, error):
        if target == "live":
            if path != self._latest_clip_path:
                return
            label = self.live_preview_label
            attr = "live_preview_image"
        else:
            if (self._selected_clip_index is None
                    or self.clip_paths[self._selected_clip_index] != path):
                return
            label = self.clips_preview_label
            attr = "clips_preview_image"
        if error:
            label.config(image="", text=f"Preview unavailable\n{error[:140]}")
            setattr(self, attr, None)
            return
        try:
            image = tk.PhotoImage(file=preview_path)
        except tk.TclError as exc:
            label.config(text=f"Preview unavailable\n{exc}")
            setattr(self, attr, None)
            return
        setattr(self, attr, image)
        label.config(image=image, text="")

    def _update_live_preview(self):
        if not self.clip_paths:
            return
        newest = self.clip_paths[0]
        if newest == self._latest_clip_path:
            return
        self._latest_clip_path = newest
        self.live_preview_name.configure(text=os.path.basename(newest))
        self.live_preview_label.config(text="Loading preview...", image="")
        threading.Thread(target=self._make_preview, args=(newest, "live"),
                         daemon=True).start()

    def _refresh_clips(self):
        folder = self._clips_dir()
        try:
            paths = [os.path.join(folder, n) for n in os.listdir(folder)
                     if n.lower().endswith(".mp4") and not n.lower().endswith("-cap.mp4")]
        except OSError:
            paths = []
        paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        sig = tuple((os.path.basename(p), os.path.getsize(p),
                     int(os.path.getmtime(p))) for p in paths)
        if sig != self.clip_sig:
            self.clip_sig = sig
            self.clip_paths = paths
            for _path, frame in self._clip_rows:
                frame.destroy()
            self._clip_rows = []
            if self._selected_clip_index is not None \
                    and self._selected_clip_index >= len(paths):
                self._selected_clip_index = None
                self.clips_preview_label.config(
                    text="Select a clip to preview", image="")
                self.clips_preview_image = None
            for i, p in enumerate(paths):
                row = self._clip_row(self.clips_scroll, p, i)
                row.pack(fill="x", padx=4, pady=4)
                self._clip_rows.append((p, row))
            if paths:
                self.clips_empty_lbl.pack_forget()
            else:
                self.clips_empty_lbl.pack(padx=16, pady=24)
            self.clips_title.configure(
                text=f"Clips ({len(paths)})" if paths else "Clips")
            self.nav_clips_btn.configure(
                text=f"Clips ({len(paths)})" if paths else "Clips")
            self.live_stats_lbl.configure(
                text=f"Spikes: {len(self.spike_marks)} · Clips: {len(paths)}")
            self._update_live_preview()
        self.root.after(2000, self._refresh_clips)

    # ── message pump ────────────────────────────────────────────────────────

    def _pump(self):
        while True:
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._handle_watcher_log(payload)
            elif kind == "preview":
                self._show_preview(*payload)
            elif kind == "vod_thumb":
                self._show_vod_thumb(*payload)
            elif kind == "vod_log":
                self._handle_vod_log(payload)
            elif kind == "vod_exit":
                self._vod_exited(*payload)
            elif kind == "setup_progress":
                self._on_setup_progress(payload)
            elif kind == "setup_done":
                self._on_setup_done(payload)
            elif kind == "update_result":
                self._set_status(payload[0], active=payload[1] == "ok",
                                 warning=payload[1] == "warning",
                                 error=payload[1] == "error")
                messagebox.showinfo("Clip Watcher", payload[0])
            else:
                self._exited(payload)
        self.root.after(100, self._pump)

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self.messages.put(("log", line.rstrip()))
        except Exception as exc:
            self.messages.put(("log", f"[gui] read error: {exc}"))
        finally:
            self.messages.put(("exit", proc.wait()))

    # ── watcher control ─────────────────────────────────────────────────────

    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        channel = self.channel_var.get().strip()
        if not channel:
            messagebox.showwarning("Clip Watcher",
                                   "Enter a Twitch channel or YouTube URL first.")
            return
        try:
            min_msgs = max(1, int(self.min_var.get()))
        except ValueError:
            messagebox.showwarning("Clip Watcher", "Min messages must be a number.")
            return
        try:
            mult_val = float(self.mult_var.get())
            if not math.isfinite(mult_val) or mult_val <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Clip Watcher", "Spike multiplier must be a positive number.")
            return
        self._save_settings()
        clips = self._clips_dir()
        try:
            os.makedirs(clips, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Clip Watcher",
                                 f"Cannot create clips folder:\n{exc}")
            return
        self.clips_var.set(clips)
        try:
            os.remove(STOP_FILE)
        except OSError:
            pass

        cams = {"auto": "auto", "top-left": "tl", "top-right": "tr",
                "bottom-left": "bl", "bottom-right": "br"}
        rest = [channel,
                "--min", str(min_msgs),
                "--mult", self.mult_var.get(),
                "--quality", self.quality_var.get(),
                "--model", self.model_var.get(),
                "--clips-dir", clips,
                # Keep recordings/logs out of the install folder when frozen.
                "--rec-dir", os.path.join(_runtime_dir(), "rec"),
                "--log-dir", os.path.join(_runtime_dir(), "logs"),
                "--stop-file", STOP_FILE]
        if self.layout_var.get().startswith("Facecam"):
            rest += ["--layout", "facecam", "--cam",
                     cams.get(self.cam_var.get(), "auto"),
                     "--cam-zoom", f"{self.cam_zoom_slider.get():.1f}"]
        else:
            rest += ["--layout", "crop"]
        if not self.subs_var.get():
            rest.append("--no-whisper")
        cmd = _worker_cmd("live", rest)

        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._log_lines.clear()
        self._log(f"[gui] starting watcher for {channel} ...")
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, text=True, bufsize=1,
                creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            self._log(f"[gui] cannot start watcher: {exc}")
            self._set_status("Could not start watcher", error=True)
            messagebox.showerror("Clip Watcher", f"Cannot start watcher:\n{exc}")
            return

        self.recorder_state = "starting"
        self.chat_state = "connecting"
        self.clip_state = None
        self.stop_requested = False
        self._run_started_at = time.time()
        self.spike_marks = []
        self._refresh_runtime_status()
        self._sync_header()
        threading.Thread(target=self._read, args=(self.proc,),
                         daemon=True).start()

    def _request_stop(self, proc):
        if not proc or proc.poll() is not None:
            return
        try:
            with open(STOP_FILE, "w", encoding="utf-8") as fh:
                fh.write("stop")
        except OSError as exc:
            self._log(f"[gui] could not write stop file: {exc}")
        self._log("[gui] stop requested — finishing current clip ...")
        self.stop_requested = True
        self._refresh_runtime_status()
        self._sync_header()
        self.root.after(15000, lambda: self._force_kill(proc))

    def stop(self):
        self._request_stop(self.proc)

    def _handle_watcher_log(self, line):
        self._log(line)
        event = _runtime_event(line)
        if event:
            attribute, value = event
            setattr(self, attribute, value)
            if event == ("clip_state", "queued"):
                base = self._run_started_at or time.time()
                self.spike_marks.append(time.time() - base)
                self.live_stats_lbl.configure(
                    text=f"Spikes: {len(self.spike_marks)} · "
                         f"Clips: {len(self.clip_paths)}")
                self._draw_timeline()
            self._refresh_runtime_status()

    def _force_kill(self, proc):
        if not proc or proc.poll() is not None:
            return
        self._log("[gui] watcher did not stop in time — killing process")
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, creationflags=CREATE_NO_WINDOW)
            else:
                proc.kill()
        except Exception as exc:
            self._log(f"[gui] kill failed: {exc}")
            self._set_status("Could not stop watcher - see log", error=True)

    def _exited(self, rc):
        self._log(f"[gui] watcher exited (code {rc})")
        self.proc = None
        try:
            os.remove(STOP_FILE)
        except OSError:
            pass
        if self.closing:
            self.root.destroy()
            return
        self.recorder_state = "idle"
        self.chat_state = "idle"
        self.clip_state = None
        self.stop_requested = False
        self._run_started_at = None
        if rc:
            self._set_status(f"Watcher stopped with error (code {rc})",
                             error=True)
        else:
            self._set_status("Stopped", active=False)
        self._sync_header()

    # ── VOD control ─────────────────────────────────────────────────────────

    def _vod_browse_file(self):
        chosen = filedialog.askopenfilename(
            title="Choose a video file",
            filetypes=[("Video files", "*.mp4 *.mkv *.mov *.webm *.avi *.m4v"),
                       ("All files", "*.*")])
        if chosen:
            self.vod_var.set(os.path.normpath(chosen))

    def _vod_shared_args(self):
        """Layout / quality / model / subtitles come from the Live settings."""
        args = ["--model", self.model_var.get(),
                "--out-dir", self._clips_dir(),
                "--work-dir", os.path.join(_runtime_dir(), "work"),
                "--log-dir", os.path.join(_runtime_dir(), "logs")]
        cams = {"auto": "auto", "top-left": "tl", "top-right": "tr",
                "bottom-left": "bl", "bottom-right": "br"}
        if self.layout_var.get().startswith("Facecam"):
            args += ["--layout", "facecam", "--cam",
                     cams.get(self.cam_var.get(), "auto"),
                     "--cam-zoom", f"{self.cam_zoom_slider.get():.1f}"]
        else:
            args += ["--layout", "crop"]
        if not self.subs_var.get():
            args.append("--no-whisper")
        if self.vod_transcribe_var.get():
            args.append("--transcribe")
        return args

    def _vod_cmd(self, source, mode, rank=1):
        try:
            top = max(1, min(20, int(self.vod_top_var.get())))
        except ValueError:
            top = 10
        try:
            clip_seconds = max(5, min(120, int(self.vod_clip_var.get())))
        except ValueError:
            clip_seconds = 30
        cmd = [source,
               "--top", str(top),
               "--clip-seconds", str(clip_seconds)]
        if mode == "find":
            cmd.append("--list-only")
        else:
            cmd += ["--cut", str(rank)]
        return _worker_cmd("vod", cmd + self._vod_shared_args())

    def _vod_set_running(self, running):
        self.vod_running = running
        if running:
            self._vod_started_at = time.time()
            self.vod_stage_lbl.configure(text="Analysing video…")
            self.vod_progress_frame.grid()
            self.vod_progress.start()
            self.vod_cut_btn.configure(state="disabled",
                                       text_color=TXT_MUTED)
        else:
            self._vod_started_at = None
            self.vod_progress.stop()
            self.vod_progress_frame.grid_remove()
            self._vod_refresh_selection()
        self._sync_header()

    def _vod_find(self):
        if self.vod_running:
            return
        source = self.vod_var.get().strip()
        if not source:
            messagebox.showwarning(
                "Clip Watcher",
                "Paste a video link or choose a local file first.")
            return
        try:
            int(self.vod_top_var.get())
            int(self.vod_clip_var.get())
        except ValueError:
            messagebox.showwarning(
                "Clip Watcher",
                "Top moments and clip length must be numbers.")
            return
        self.vod_moments = []
        self._selected_moment = None
        self._deleted_moment = None
        self._vod_cutting = False
        self.vod_undo_btn.configure(state="disabled", text_color=TXT_MUTED)
        self._render_vod_moments()
        self._vod_set_running(True)
        self._save_settings()
        self._set_status("Analysing video — this can take a few minutes "
                         "for long videos", active=True)
        self._log(f"[vod] analysing {source} ...")
        try:
            self.vod_proc = subprocess.Popen(
                self._vod_cmd(source, "find"), cwd=ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, text=True, bufsize=1,
                creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            self._log(f"[vod] cannot start VOD analysis: {exc}")
            self._set_status("Could not start VOD analysis", error=True)
            self._vod_set_running(False)
            messagebox.showerror("Clip Watcher",
                                 f"Cannot start VOD analysis:\n{exc}")
            return
        threading.Thread(target=self._vod_read,
                         args=(self.vod_proc, "find"), daemon=True).start()

    def _vod_cut(self, idx=None):
        if self.vod_running:
            return
        if idx is None:
            idx = self._selected_moment
        if idx is None or idx >= len(self.vod_moments):
            messagebox.showwarning(
                "Clip Watcher",
                "Select a moment from the Top 10 list first.")
            return
        moment = self.vod_moments[idx]
        source = self.vod_var.get().strip()
        if not source:
            messagebox.showwarning(
                "Clip Watcher", "Paste a video link or choose a local "
                "file first.")
            return
        self._vod_set_running(True)
        self._save_settings()
        self._vod_cutting = True
        self.vod_stage_lbl.configure(
            text=f"Cutting #{moment['rank']} at {moment['time']}…")
        self._set_status(f"Cutting #{moment['rank']} at "
                         f"{moment['time']} (score {moment['score']}) ...",
                         active=True)
        self._log(f"[vod] cutting #{moment['rank']} at {moment['time']} ...")
        try:
            self.vod_proc = subprocess.Popen(
                self._vod_cmd(source, "cut", rank=moment["rank"]), cwd=ROOT,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, text=True, bufsize=1,
                creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            self._log(f"[vod] cannot start cutting: {exc}")
            self._set_status("Could not start cutting", error=True)
            self._vod_set_running(False)
            messagebox.showerror("Clip Watcher",
                                 f"Cannot start cutting:\n{exc}")
            return
        threading.Thread(target=self._vod_read,
                         args=(self.vod_proc, "cut"), daemon=True).start()

    def _vod_read(self, proc, mode):
        try:
            for line in proc.stdout:
                self.messages.put(("vod_log", line.rstrip()))
        except Exception as exc:
            self.messages.put(("vod_log", f"[vod] read error: {exc}"))
        finally:
            self.messages.put(("vod_exit", (mode, proc.wait())))

    def _vod_stage_for(self, line):
        if line.startswith("[vod] local file:"):
            return "Extracting audio…"
        if line.startswith("[vod] ") and " video: " in line:
            return "Reading video…"
        if "transcribing audio with whisper" in line:
            return "Transcribing audio… (this takes a while)"
        if "no transcript found" in line:
            return "Scoring moments…"
        if line.startswith("[vod] cutting"):
            return "Cutting clip…"
        return None

    def _handle_vod_log(self, line):
        self._log(line)
        stage = self._vod_stage_for(line)
        if stage and self.vod_running:
            self.vod_stage_lbl.configure(text=stage)
        m = re.match(r"\s*#\s*(\d+)\s+(\d\d:\d\d:\d\d)\s+score\s+(\d+)\s+(.*?)\s*\|\s*(.*)$",
                     line)
        if m and not self._vod_cutting:
            rank, when, score, reason, text = m.groups()
            moment = {"rank": int(rank), "time": when,
                      "score": int(score), "reason": reason.strip(),
                      "text": text.strip(),
                      "seconds": _hms_to_seconds(when)}
            self.vod_moments.append(moment)
            if self.vod_running:
                self.vod_stage_lbl.configure(
                    text=f"Found {len(self.vod_moments)} moment(s) so far…")
            self._render_vod_moments()
        elif line.startswith("[vod] saved"):
            self._refresh_clips()

    def _vod_exited(self, mode, rc):
        self.vod_proc = None
        self._vod_cutting = False
        self._vod_set_running(False)
        self._sync_header()
        if mode == "find":
            if self.vod_moments:
                self._set_status(
                    f"Top {len(self.vod_moments)} ready — select a moment, "
                    "then Cut Selected Clip", active=True)
            elif rc:
                self._set_status("VOD failed — see log for details",
                                 error=True)
            else:
                self._set_status("No moments found — try a longer video",
                                 warning=True)
        else:
            if rc == 0:
                self._set_status("Clip saved — see the Clips panel",
                                 active=True)
                self._refresh_clips()
            else:
                self._set_status("Cutting failed — see log for details",
                                 error=True)

    # ── first-run setup ───────────────────────────────────────────────────

    def _refresh_setup_card(self, running=False, stage=""):
        if not getattr(self, "setup_lbl", None):
            return
        if running:
            self.setup_progress.grid()
            self.setup_progress.configure(mode="indeterminate")
            self.setup_progress.start()
            self.setup_btn.configure(state="disabled", text_color=TXT_MUTED)
            self.setup_lbl.configure(
                text=stage or "Downloading missing tools and models…")
            return
        self.setup_progress.stop()
        self.setup_progress.grid_remove()
        items = self._setup_status or []
        if not items:
            self.setup_lbl.configure(
                text="Setup status unknown — press the button to check.")
            self.setup_btn.configure(state="normal", text="Check again",
                                     text_color=TXT)
            return
        marks = {"ready": "✓", "missing": "…", "failed": "✗",
                 "not-installed": "–"}
        self.setup_lbl.configure(text="\n".join(
            f"{marks.get(i['status'], '?')} {i['label']}: {i['detail']}"
            for i in items))
        missing = [i for i in items if i["status"] in ("missing", "failed")]
        self.setup_btn.configure(
            state="normal",
            text="Retry download" if missing else "Check again",
            text_color=TXT)

    def _setup_progress_cb(self, key, stage, done, total):
        self.messages.put(("setup_progress", (key, stage, done, total)))

    def _on_setup_progress(self, payload):
        _key, stage, done, total = payload
        self.setup_lbl.configure(text=stage)
        if total:
            self.setup_progress.configure(mode="determinate")
            self.setup_progress.stop()
            self.setup_progress.set(max(0.0, min(1.0, done / total)))
        else:
            self.setup_progress.configure(mode="indeterminate")
            self.setup_progress.start()

    def _on_setup_done(self, results):
        self._setup_running = False
        self._setup_status = results or []
        self._refresh_setup_card()
        self._refresh_diagnostics()
        missing = [i for i in self._setup_status
                   if i["status"] in ("missing", "failed")]
        if missing:
            self._set_status(
                f"Setup incomplete — {len(missing)} item(s) missing "
                "(see Settings)", warning=True)
            self._log("[gui] first-run setup incomplete: " +
                      ", ".join(i["label"] for i in missing))
        else:
            self._log("[gui] first-run setup: all tools ready")

    def _start_first_run_setup(self, force=False):
        """Check tools/models; download whatever is missing on a thread.

        Auto-runs once shortly after launch, but only in the frozen
        (installed) app — on a dev machine it only runs from the
        Settings button, so development never downloads into the
        user's profile uninvited. Never blocks or crashes startup:
        every failure lands on the setup card with a Retry button.
        """
        if _setup is None or self._setup_running:
            return
        if not force and not getattr(sys, "frozen", False):
            try:
                self._setup_status = _setup.check_all(
                    base=self._setup_base, model=self.model_var.get())
            except Exception as exc:
                self._setup_status = [{"key": "setup", "label": "Setup",
                                       "status": "failed",
                                       "detail": f"check failed: {exc}"}]
            self._refresh_setup_card()
            return
        self._setup_running = True
        self._refresh_setup_card(running=True)
        self._set_status("Setting up tools…", active=True)

        def _run():
            try:
                results = _setup.ensure_missing(
                    base=self._setup_base, model=self.model_var.get(),
                    progress=self._setup_progress_cb)
            except Exception as exc:
                results = [{"key": "setup", "label": "Setup",
                            "status": "failed", "detail": str(exc)}]
            self.messages.put(("setup_done", results))

        threading.Thread(target=_run, daemon=True).start()

    # ── diagnostics / updates / close ───────────────────────────────────────

    def _refresh_diagnostics(self):
        lines = [f"Clip Watcher v{VERSION}",
                 f"Python {sys.version.split()[0]}",
                 f"CustomTkinter {ctk.__version__}"]
        for tool in ("ffmpeg", "ffprobe"):
            path = shutil.which(tool)
            lines.append(f"{tool}: {path or 'not found'}")
        for pkg in ("yt_dlp", "streamlink"):
            try:
                import importlib.metadata as _md
                lines.append(f"{pkg}: {_md.version(pkg)}")
            except Exception:
                lines.append(
                    f"{pkg}: "
                    f"{'installed' if importlib.util.find_spec(pkg) else 'not found'}")
        lines.append(f"Clips folder: {self._clips_dir()}")
        if _setup is not None:
            try:
                for item in _setup.check_all(
                        base=self._setup_base,
                        model=self.model_var.get()):
                    lines.append(
                        f"{item['label']}: {item['status']} — {item['detail']}")
            except Exception as exc:
                lines.append(f"setup check failed: {exc}")
        self._diag_text = "\n".join(lines)
        self.diag_lbl.configure(text=self._diag_text)

    def _copy_diagnostics(self):
        if not getattr(self, "_diag_text", ""):
            self._refresh_diagnostics()
        self.root.clipboard_clear()
        self.root.clipboard_append(self._diag_text)
        self._set_status("Diagnostics copied to clipboard", active=True)

    def _check_updates(self):
        if self._checking_updates:
            return
        self._checking_updates = True
        self._set_status("Checking for updates…", active=True)
        threading.Thread(target=self._do_check_updates, daemon=True).start()

    def _do_check_updates(self):
        try:
            req = urllib.request.Request(
                "https://api.github.com/repos/itsankyz/clip-watcher/releases/latest",
                headers={"User-Agent": f"ClipWatcher/{VERSION}",
                         "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                import json
                tag = json.load(resp).get("tag_name", "")
            latest = tag.lstrip("v")
            def _ver(s):
                return tuple(int(p) for p in s.split(".") if p.isdigit())
            if _ver(latest) > _ver(VERSION):
                self.messages.put(("update_result",
                    (f"Clip Watcher {latest} is available — you have "
                     f"{VERSION}. Download it from the GitHub releases page.",
                     "ok")))
            else:
                self.messages.put(("update_result",
                    (f"You are on the latest version ({VERSION}).", "ok")))
        except Exception as exc:
            self.messages.put(("update_result",
                (f"Could not check for updates: {exc}", "warning")))
        finally:
            self._checking_updates = False

    def _settings_path(self):
        return os.path.join(_runtime_dir(), "gui_settings.json")

    def _load_settings(self):
        try:
            with open(self._settings_path(), encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return
        except (OSError, ValueError):
            return
        str_map = {
            "channel": self.channel_var,
            "min": self.min_var,
            "mult": self.mult_var,
            "quality": self.quality_var,
            "model": self.model_var,
            "layout": self.layout_var,
            "cam": self.cam_var,
            "clips_dir": self.clips_var,
            "vod_top": self.vod_top_var,
            "vod_clip": self.vod_clip_var,
        }
        for key, var in str_map.items():
            if isinstance(data.get(key), str) and data[key]:
                var.set(data[key])
        if isinstance(data.get("subs"), bool):
            self.subs_var.set(data["subs"])
        if isinstance(data.get("vod_transcribe"), bool):
            self.vod_transcribe_var.set(data["vod_transcribe"])
        if isinstance(data.get("cam_zoom"), (int, float)):
            z = max(CAM_ZOOM_MIN, min(CAM_ZOOM_MAX, float(data["cam_zoom"])))
            self._saved_cam_zoom = z

    def _save_settings(self):
        payload = {
            "channel": self.channel_var.get(),
            "min": self.min_var.get(),
            "mult": self.mult_var.get(),
            "quality": self.quality_var.get(),
            "model": self.model_var.get(),
            "subs": bool(self.subs_var.get()),
            "layout": self.layout_var.get(),
            "cam": self.cam_var.get(),
            "cam_zoom": round(float(self.cam_zoom_slider.get()), 2)
            if hasattr(self, "cam_zoom_slider") else CAM_ZOOM_DEFAULT,
            "clips_dir": self.clips_var.get(),
            "vod_top": self.vod_top_var.get(),
            "vod_clip": self.vod_clip_var.get(),
            "vod_transcribe": bool(self.vod_transcribe_var.get()),
        }
        try:
            os.makedirs(_runtime_dir(), exist_ok=True)
            with open(self._settings_path(), "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
        except OSError:
            pass

    def _on_close(self):
        self._save_settings()
        if self.vod_proc and self.vod_proc.poll() is None:
            try:
                self.vod_proc.kill()
            except Exception:
                pass
            self.vod_proc = None
            self.vod_running = False
        if self.proc and self.proc.poll() is None:
            if not messagebox.askyesno("Clip Watcher",
                                       "A recording is running. Stop it and exit?"):
                return
            self.closing = True
            self._request_stop(self.proc)
            self.root.after(16000, self._force_close)
        else:
            self.root.destroy()

    def _show_about(self):
        messagebox.showinfo(
            "About Clip Watcher",
            "Clip Watcher\n"
            "Created by Ankur Yadav\n\n"
            "Copyright (c) 2025 Ankur Yadav\n"
            "Licensed under CC BY-NC 4.0.\n"
            "https://creativecommons.org/licenses/by-nc/4.0/\n"
            "https://github.com/itsankyz/clip-watcher",
        )

    def _force_close(self):
        self._force_kill(self.proc)
        self.root.destroy()


def main():
    if getattr(sys, "frozen", False):
        # Single-file exe: tools + models live in %LOCALAPPDATA%\ClipWatcher
        # after first-run setup (see first_run_setup.py). Put the tools
        # folder first on PATH so the workers resolve ffmpeg/ffprobe/yt-dlp
        # with shutil.which. There is no stable bundle folder in --onefile
        # (it unpacks to a temp dir each launch), so nothing is bundled
        # beside the exe itself.
        if _setup is not None:
            tools = _setup.tools_dir()
            os.environ["PATH"] = (tools + os.pathsep +
                                  os.environ.get("PATH", ""))
        if len(sys.argv) > 1 and sys.argv[1] == "--worker":
            kind = sys.argv[2] if len(sys.argv) > 2 else ""
            rest = sys.argv[3:]
            if kind == "vod":
                import vod_clipper
                sys.exit(vod_clipper.main(rest))
            if kind == "streamlink":
                # streamlink runs in-process: it is a library inside the
                # single-file exe, not a separate binary. Rewrite argv so
                # streamlink sees only its own arguments.
                sys.argv = [sys.argv[0]] + rest
                try:
                    from streamlink_cli.main import main as _sl_main
                except ImportError:
                    from streamlink.cli.main import main as _sl_main
                sys.exit(_sl_main())
            import clip_watcher
            sys.exit(clip_watcher.main(rest) or 0)
    ctk.set_appearance_mode("Light")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    root.configure(fg_color=CANVAS)
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
