# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build for Clip Watcher — Windows only. SINGLE-FILE exe.

Build ON Windows (PyInstaller does not cross-build). See BUILD_WINDOWS.md
and build-windows.cmd. Produces ONE file, dist/ClipWatcher.exe
(--onefile --windowed, UPX off). Everything the app needs to *run* is
inside that one file — including streamlink, which runs in-process via
`ClipWatcher.exe --worker streamlink` (no separate streamlink binary).

What is deliberately NOT inside the exe: ffmpeg, ffprobe, yt-dlp and
the Whisper + YuNet models. Bundling ~100 MB of tools into a onefile
would make every launch re-unpack them to a temp folder. Instead they
install on the device after install: on first launch the app downloads
them into %LOCALAPPDATA%\\ClipWatcher (tools + models) — see
first_run_setup.py and Settings -> First-run setup. No Python is
needed on the user's PC.

Tradeoff, stated plainly (the user chose one-file anyway): --onefile
is slower to cold-start than --onedir (it unpacks to a temp _MEI
folder every launch) and trips antivirus heuristics more often. The
installer is one setup exe either way.

No --add-data is needed: the GUI's design tokens are code constants,
there is no theme JSON, icon or asset folder yet. When a
multi-resolution .ico exists (16/32/48/64/256px), set icon=... on the
EXE below.
"""
import os

from PyInstaller.utils.hooks import collect_submodules

BRANCH = os.path.abspath(SPECPATH)
block_cipher = None

gui_hiddenimports = [
    # Frozen worker mode: the exe re-runs itself with --worker and
    # imports these modules in-process, so PyInstaller must bundle them.
    "clip_watcher",
    "vod_clipper",
    "clip_engine",
    "first_run_setup",
    "PIL._tkinter_finder",  # CustomTkinter images (CTkImage/Pillow)
    "customtkinter",
    "pytchat",              # YouTube live chat
    "cv2",                  # face detection (YuNet) via opencv-python-headless
    # streamlink runs in-process via --worker streamlink: bundle the
    # whole library (plus its CLI entry point) inside the one file.
    "streamlink_cli",
    "streamlink",
] + collect_submodules("streamlink")

a = Analysis(
    ["clipwatcher_gui.py"],
    pathex=[BRANCH],
    binaries=[],
    datas=[],
    hiddenimports=gui_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch",
        "torchaudio",
        "torchvision",
        "triton",
        "numba",
        "llvmlite",
        "sympy",
        "scipy",
        "matplotlib",
        "pytest",
        "mypy",
        "ruff",
        "IPython",
        "jupyter",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ClipWatcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed binaries trip antivirus heuristics; keep off.
    console=False,  # --windowed: no console window, no flash on start.
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,  # TODO: add a multi-resolution .ico and set icon=... here.
)
