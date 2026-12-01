# Build Clip Watcher for Windows

> PyInstaller does NOT cross-build: this must run on Windows. Nothing in
> this repo produces a Windows `.exe` from Linux. Everything below was
> prepared on Linux and verified as far as Linux allows (see "Verified
> here" at the bottom); the Windows build itself has NOT run yet.

## What you get

One download: `installer\Output\ClipWatcher-1.0.0-setup.exe`
(double-click → Start Menu entry → app opens, no console window,
no Python to install). Inside it is a PyInstaller `--onedir` bundle:

| File in the bundle | What it is |
|---|---|
| `ClipWatcher.exe` | The GUI (windowed). Re-runs itself with `--worker` for Live/VOD work. |
| `streamlink.exe` | Console sidecar built from `packaging/streamlink_launcher.py` (Live recording needs a `streamlink` binary on PATH). |
| `ffmpeg.exe`, `ffprobe.exe` | Gyan.dev essentials build, downloaded by `fetch-ffmpeg.ps1`. |
| `yt-dlp.exe` | Standalone yt-dlp release binary, downloaded by `fetch-ffmpeg.ps1`. |

The GUI prepends the bundle folder to `PATH` when frozen, so the
workers find these sidecars. User data never goes in the install
folder: clips default to `%USERPROFILE%\Videos\Clip Watcher`, working
files/logs/recordings to `%LOCALAPPDATA%\ClipWatcher\`. Uninstall
removes the app + working files only — clips are kept.

## Build (one step)

Requirements: Windows 10/11 64-bit, Python 3.12 (`py` launcher),
Inno Setup 7, internet (first run only, for the sidecar downloads).

```cmd
build-windows.cmd
```

That runs, in order:

1. Creates `.venv`, installs `requirements.txt`.
2. `fetch-ffmpeg.ps1` — downloads ffmpeg/ffprobe + yt-dlp.exe into
   `packaging/` (skips files already present, prints versions +
   SHA-256 for the record).
3. `pyinstaller --noconfirm --clean ClipWatcher.spec` — builds
   `dist\ClipWatcher\` (`--onedir --windowed`, UPX off).
4. Bundle smoke tests (fails the build if any fails):
   - `dist\ClipWatcher\streamlink.exe --version`
   - `dist\ClipWatcher\ffmpeg.exe -version`
   - `dist\ClipWatcher\ClipWatcher.exe --worker vod --help`
5. `ISCC.exe installer\ClipWatcher.iss` — produces
   `installer\Output\ClipWatcher-1.0.0-setup.exe`.

Manual equivalent (same steps, if the script is not wanted):

```cmd
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File fetch-ffmpeg.ps1
.venv\Scripts\pyinstaller.exe --noconfirm --clean ClipWatcher.spec
"%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe" installer\ClipWatcher.iss
```

## After the build — clean-VM test checklist

Do this on a clean Windows 10/11 VM (or a second PC) with no Python:

- [ ] Install `ClipWatcher-1.0.0-setup.exe` — no admin prompt appears.
- [ ] Start Menu has Clip Watcher; Desktop icon only if ticked.
- [ ] App opens, no console window, no missing-DLL/theme error.
- [ ] Settings → Diagnostics shows ffmpeg, ffprobe, yt-dlp, streamlink.
- [ ] VOD: paste a YouTube link, Find Best Clips lists Top 10, Cut saves
      a 9:16 clip to `%USERPROFILE%\Videos\Clip Watcher`.
- [ ] Live: start watching a live Twitch/YouTube stream, a chat spike
      saves a clip (needs a live stream; streamlink sidecar is exercised).
- [ ] Run the new installer again — it upgrades in place, settings kept.
- [ ] Uninstall from Installed Apps — app + shortcuts gone, clips kept.
- [ ] Record cold-start time + installed size here.

## Signing (not configured yet)

The exe + installer are unsigned in v1, so Windows SmartScreen will
warn on first runs ("More info → Run anyway") until the file builds
reputation (expect 2–4 weeks of downloads; EV no longer buys instant
trust since Aug 2024). When ready: sign both files with SHA-256 + an
RFC 3161 timestamp, same identity every release; Azure Trusted Signing
(~$10/mo) is the documented small-tool route. Do not pay for EV
expecting an instant bypass.

## Updates

v1 checks GitHub Releases on demand (sidebar / Settings → Check for
updates) and links to the release page; the new installer upgrades in
place via the fixed AppId. No background auto-update yet — Velopack
is the documented later step (it replaces Inno, it does not run
alongside it). Never start anything on PyUpdater (archived 2021).

## Versions / hashes (fill in after the first verified build)

ffmpeg/ffprobe version + SHA-256 and yt-dlp version + SHA-256 are
printed by `fetch-ffmpeg.ps1` on every run. Record them here:

- ffmpeg: _not built yet_
- ffprobe: _not built yet_
- yt-dlp: _not built yet_

## Verified here (Linux, 1 Dec 2026) — and what was NOT verified

Verified:

- `py_compile` passes on all Python files (GUI, CLI, engine, VOD).
- Frozen worker mode: dev commands unchanged (`[python, -u,
  clip_watcher.py, ...]`); frozen command is `[ClipWatcher.exe,
  --worker, live|vod, ...]`; `--worker vod --help` dispatches to
  `vod_clipper.main` and exits 0.
- Frozen user-data paths: clips → `%USERPROFILE%\Videos\Clip Watcher`,
  work/logs/recordings/stop-file → `%LOCALAPPDATA%\ClipWatcher`.
- Headless GUI: 69/69 checks pass under Xvfb (views, defaults,
  score cards, sort, remove/undo, log drawer + filter, progress,
  header states, diagnostics).
- VOD end-to-end through the real new GUI on a generated 150 s local
  video: Find parsed 3 moments (Top 1 at 00:01:00, score 39,
  loudness-only — see note below), Cut saved a 404×720, 30.000 s clip.
- Measured layout: every view's requested width fits inside the
  1280 window (Live left 553/566, moment card 276/384) — no clipping.

NOT verified (needs Windows):

- The PyInstaller build itself, the Inno installer build, installing
  on a clean VM, cold-start time, installed size, SmartScreen/Defender
  behaviour, the streamlink sidecar (`streamlink --version` in the
  bundle), real YouTube/Twitch/Kick download, Whisper, a live stream.
- The synthetic `.srt` beside the test video was not picked up by
  `vod_clipper` in the E2E run, so scoring was loudness-only
  (Top 1 still correct at 00:01:00). Transcript pickup for local
  files is pre-existing `vod_clipper` behaviour, not a GUI issue —
  verify with a real YouTube link on Windows.
