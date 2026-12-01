# Building Clip Watcher for Windows

Build **on Windows** — PyInstaller does not cross-build from Linux. This
page is the exact procedure; there is no shortcut past it.

## What the user installs

One setup exe, `ClipWatcher-1.0.0-setup.exe` (built below). It installs
**one file**, `ClipWatcher.exe` (PyInstaller `--onefile --windowed`).
Nothing else is in the installer.

## What installs after install (first launch)

On first launch the app checks, then downloads whatever is missing into
`%LOCALAPPDATA%\ClipWatcher` (`first_run_setup.py`; same code is
re-runnable from **Settings → First-run setup**, and `fetch-ffmpeg.ps1`
does the same thing by hand if the network blocks the app):

| Item | Where it lands | Size (approx.) |
| --- | --- | --- |
| ffmpeg + ffprobe | `tools\ffmpeg.exe`, `tools\ffprobe.exe` (one Gyan.dev essentials zip) | ~97 MB |
| yt-dlp | `tools\yt-dlp.exe` (latest GitHub release) | ~10 MB |
| YuNet face model | `models\face_detection_yunet_2023mar.onnx` (opencv_zoo) | ~1 MB |
| Whisper | **not downloaded by setup** — there is no standalone whisper binary. The app shells out to a `whisper` command if one is on PATH (`pip install openai-whisper`); the model then downloads on first use (~150 MB for `base`). Without it the app still works, just without subtitles. | — |

Rules: nothing already present and verified is re-downloaded;
downloads go to a `.part` file and are renamed only on success; a
failed item never crashes the app — the Settings card says exactly
what is missing and offers Retry.

Streamlink is **not** provisioned: it is a Python library bundled
inside the single-file exe and runs in-process via
`ClipWatcher.exe --worker streamlink` (the same self re-run design the
GUI already used for `--worker live` / `--worker vod`). That is why
there is no `streamlink.exe` sidecar any more — in a `--onefile` build
there is no stable install folder for a sidecar to live beside the
exe; the exe unpacks to a throwaway temp folder on every launch.

## Build steps

1. On a Windows machine, install **Python 3.12** (with the `py`
   launcher), **Inno Setup 6 or 7** (`jrsoftware.org/isinfo.php`), and a
   working internet connection.
2. From this folder, run:
   ```cmd
   build-windows.cmd
   ```
   It does four things:
   - **venv + pip** — creates `.venv`, installs `requirements.txt`
     (note: this pulls `openai-whisper` → `torch`, roughly a few GB,
     into the *build venv only*, for the `whisper` CLI; torch is never
     bundled into the exe) **and PyInstaller** (the build tool — it is
     deliberately not in `requirements.txt`, so the script installs it
     here; without it the next step fails in a fresh venv).
   - **PyInstaller** — `ClipWatcher.spec` (`--onefile --windowed`,
     UPX off) → `dist\ClipWatcher.exe`.
   - **Smoke tests** — runs the frozen exe three ways:
     `dist\ClipWatcher.exe --worker streamlink --version`,
     `--worker vod --help`, `--worker live --help`. If any fails the
     build stops there.
   - **Inno Setup** — `installer\ClipWatcher.iss` → 
     `installer\Output\ClipWatcher-1.0.0-setup.exe`.
3. Publish the setup exe on the repo's
   [Releases page](https://github.com/itsankyz/clip-watcher/releases)
   (create a release, attach the file). There is no auto-updater yet.

## Tradeoff, stated honestly

`--onefile` was chosen over `--onedir` at the user's request, and it
costs two things:

1. **Slower cold start.** The exe unpacks its whole payload to a temp
   `_MEI` folder on every launch, then cleans it up on exit. With
   PyQt/CustomTkinter + OpenCV + streamlink inside, expect a few extra
   seconds per start versus `--onedir`, and every `--worker streamlink`
   re-run (including the recorder's 20-second offline retry loop) does
   the same unpack again.
2. **Higher antivirus false-positive rate.** Single-file PyInstaller
   exes trip heuristics more often than a plain folder of files. An
   unsigned exe will also be flagged by SmartScreen until it has built
   reputation (expect 2–4 weeks after first release). If that becomes a
   real blocker, options are: sign with a code-signing certificate
   (Azure Trusted Signing, ~$10/month, per the UI audit) or switch back
   to `--onedir`.

## What is NOT in the installer

- No Python runtime (the exe is self-contained).
- No ffmpeg, ffprobe, yt-dlp or models (provisioned after install, above).
- No icon yet — `ClipWatcher.spec` and `ClipWatcher.iss` both carry a
  `TODO` for a multi-resolution `.ico` (16/32/48/64/256 px).

## User data on the installed machine

- Clips: `%USERPROFILE%\Videos\Clip Watcher`
- Recordings / work / logs: `%LOCALAPPDATA%\ClipWatcher\rec|work|logs`
- Tools + models: `%LOCALAPPDATA%\ClipWatcher\tools|models`

Uninstall keeps the clips **and** the tools + models, so a reinstall
does not re-download ~100 MB.

## What is still NOT tested

- The PyInstaller onefile build itself, the Inno Setup build, a clean
  VM install, cold start time, SmartScreen/Defender behaviour, and
  real downloads on Windows (all need Windows).
- Real YouTube download/captions — the sandbox network returns HTTP
  429 from youtube.com, so yt-dlp + captions could only be tested
  locally on generated videos.
- Whisper transcription and a real live stream (needs a live channel
  and a normal network).
- True face detection — tested only with the no-face fallback
  (plain 9:16 crop).
