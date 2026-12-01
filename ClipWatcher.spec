# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build for Clip Watcher — Windows only.

Build ON Windows (PyInstaller does not cross-build). See BUILD_WINDOWS.md
and build-windows.cmd. Produces dist/ClipWatcher/ (--onedir, NOT --onefile:
faster cold start, lower antivirus false-positive rate, patchable for
updates) with two executables:

  ClipWatcher.exe   the GUI (windowed, no console)
  streamlink.exe    console sidecar built from packaging/streamlink_launcher.py
                    (the Live worker shells out to a `streamlink` binary)

Sidecar binaries (ffmpeg.exe, ffprobe.exe, yt-dlp.exe) come from the
packaging/ folder — fetch-ffmpeg.ps1 downloads them. If one is missing
the spec prints a warning and the build script fails first with a
clear message; the spec never silently ships a bundle without them.

No --add-data is needed: the GUI's design tokens are code constants,
there is no theme JSON, icon or asset folder yet. When
packaging/clipwatcher.ico exists (multi-resolution 16/32/48/64/256px),
set icon="packaging\\clipwatcher.ico" on the ClipWatcher EXE below.
"""
import os

from PyInstaller.utils.hooks import collect_submodules

BRANCH = os.path.abspath(SPECPATH)
block_cipher = None


def _sidecar(filename, subdir="packaging"):
    """(bundle_name, source_path, 'BINARY') if present, else warn + skip."""
    src = os.path.join(BRANCH, subdir, filename)
    if os.path.exists(src):
        return [(filename, src, "BINARY")]
    print(f"WARNING: sidecar binary missing, not bundled: {src}")
    return []


def _ffmpeg_sidecars():
    out = []
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        src = os.path.join(BRANCH, "packaging", "ffmpeg", name)
        if os.path.exists(src):
            out.append((name, src, "BINARY"))
        else:
            print(f"WARNING: sidecar binary missing, not bundled: {src}")
    return out


sidecar_binaries = _ffmpeg_sidecars() + _sidecar("yt-dlp.exe")

gui_hiddenimports = [
    # Frozen worker mode: the exe re-runs itself with --worker and
    # imports these modules in-process, so PyInstaller must bundle them.
    "clip_watcher",
    "vod_clipper",
    "clip_engine",
    "PIL._tkinter_finder",  # CustomTkinter images (CTkImage/Pillow)
    "customtkinter",
    "pytchat",              # YouTube live chat
    "cv2",                  # face detection (YuNet) via opencv-python-headless
]

# ── ClipWatcher.exe (GUI) ────────────────────────────────────────────────
gui_a = Analysis(
    ["clipwatcher_gui.py"],
    pathex=[BRANCH],
    binaries=sidecar_binaries,
    datas=[],
    hiddenimports=gui_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
gui_pyz = PYZ(gui_a.pure, gui_a.zipped_data, cipher=block_cipher)
gui_exe = EXE(
    gui_pyz,
    gui_a.scripts,
    [],
    exclude_binaries=True,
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
    icon=None,  # TODO: packaging/clipwatcher.ico once it exists.
)

# ── streamlink.exe (console sidecar) ──────────────────────────────────────
sl_a = Analysis(
    ["packaging/streamlink_launcher.py"],
    pathex=[BRANCH],
    binaries=[],
    datas=[],
    hiddenimports=collect_submodules("streamlink") + ["streamlink_cli"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
sl_pyz = PYZ(sl_a.pure, sl_a.zipped_data, cipher=block_cipher)
sl_exe = EXE(
    sl_pyz,
    sl_a.scripts,
    [],
    exclude_binaries=True,
    name="streamlink",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)

coll = COLLECT(
    gui_exe,
    sl_exe,
    gui_a.binaries,
    gui_a.zipfiles,
    gui_a.datas,
    sl_a.binaries,
    sl_a.zipfiles,
    sl_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ClipWatcher",
)
