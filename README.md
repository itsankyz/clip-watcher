<div align="center">

```
 ██████╗██╗     ██╗██████╗       ██╗    ██╗ █████╗ ████████╗ ██████╗██╗  ██╗███████╗██████╗
██╔════╝██║     ██║██╔══██╗      ██║    ██║██╔══██╗╚══██╔══╝██╔════╝██║  ██║██╔════╝██╔══██╗
██║     ██║     ██║██████╔╝      ██║ █╗ ██║███████║   ██║   ██║     ███████║█████╗  ██████╔╝
██║     ██║     ██║██╔═══╝       ██║███╗██║██╔══██║   ██║   ██║     ██╔══██║██╔══╝  ██╔══██╗
╚██████╗███████╗██║██║           ╚███╔███╔╝██║  ██║   ██║   ╚██████╗██║  ██║███████╗██║  ██║
 ╚═════╝╚══════╝╚═╝╚═╝            ╚══╝╚══╝ ╚═╝  ╚═╝   ╚═╝    ╚═════╝╚═╝  ╚═╝╚══════╝╚═╝
```

### 🎬 Auto-clip Twitch & YouTube live streams when chat explodes — or find the best moments in any video you already have
### Vertical 9:16 · Facecam layout · Word-by-word captions · Zero tokens needed

[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-purple.svg)](https://creativecommons.org/licenses/by-nc/4.0/)
[![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey.svg)]()
[![Twitch](https://img.shields.io/badge/Twitch-supported-9146FF?logo=twitch&logoColor=white)](https://twitch.tv)
[![YouTube](https://img.shields.io/badge/YouTube-supported-FF0000?logo=youtube&logoColor=white)](https://youtube.com)

🌐 Website: [itsankyz.github.io/clip-watcher](https://itsankyz.github.io/clip-watcher/)

</div>

---

## ⚡ Quick Start

**1. Get it — Windows (recommended)**

Download `ClipWatcher-1.0.0-setup.exe` from
[GitHub Releases](https://github.com/itsankyz/clip-watcher/releases),
install it (per-user, no admin needed), and launch Clip Watcher. On
first launch it downloads ffmpeg, yt-dlp and the face model
automatically (about 100 MB, with progress) — see
[First run](#-first-run--what-installs-after-install).

> The first installer release isn't published yet — until it is, run
> from source (step 2) or build the installer yourself, see
> [BUILD_WINDOWS.md](BUILD_WINDOWS.md).

**2. Or run from source** — needs Python 3.9+ and ffmpeg:

Windows:
```powershell
.\setup.cmd
.\watch-gui.cmd
```

Linux / macOS / WSL:
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
sudo apt install ffmpeg        # macOS: brew install ffmpeg
./watch.sh xqc
```

**3. Make your first clip**

- **Live:** in the GUI, enter a Twitch channel, `@YouTubeHandle`, or
  stream URL and press **Start watching** — or from the terminal:
  `./watch.sh xqc`
- **VOD:** in the GUI's VOD tab, paste a YouTube link or pick a local
  video and press **Find Best Clips** — or from the terminal:
  `python vod_clipper.py https://www.youtube.com/watch?v=VIDEO_ID`

---

## 🖥️ Windows GUI

Double-click **`watch-gui.cmd`** — no terminal needed. The app opens in
a light, clean window with a sidebar: **Live · VOD · Clips · Settings**.

**Live** — enter a Twitch channel name, `@YouTubeHandle`, or full stream
URL; pick your layout, quality, and Whisper model; press **Start
watching** — clips appear in the list as they are made. Select a clip
to preview a frame; double-click it to play. The status indicator
shows recording/chat connection state and flags clip or subtitle
failures; details stay in the log. Press **Stop** to finish the
current clip and exit cleanly.

**VOD** — paste an uploaded video link (YouTube) or pick a local video
file, press **Find Best Clips**, and the app ranks the **Top 10
moments** with a score card for each (loudness, keywords, speech
density, emphasis/laugh) — then press **Cut** to save any of them as a
vertical 9:16 clip. A large preview shows the moment on a spike
timeline. Works on any video type — gaming, tutorial, podcast, music
— not just gaming.

**Clip layouts:**

| Layout | Description |
|--------|-------------|
| 🎭 **Facecam + gameplay** | Enlarged facecam top 40%, full game bottom 60%, subtle divider |
| ✂️ **9:16 center crop** | Plain vertical crop of the middle of the stream |

---

## 📦 Install

**Windows (recommended):** download `ClipWatcher-1.0.0-setup.exe` from
[GitHub Releases](https://github.com/itsankyz/clip-watcher/releases).
The installer is per-user (no admin prompt), adds a Start Menu entry
and an optional Desktop icon, and installs a single file,
`ClipWatcher.exe` — one exe, no Python needed.

> The first installer release isn't published yet — until it is, run
> from source (Quick Start, step 2) or build the installer with
> `build-windows.cmd`.

### 🔧 First run — what installs after install

The setup exe does **not** contain ffmpeg, yt-dlp or the models. On
first launch the app downloads what is missing into
`%LOCALAPPDATA%\ClipWatcher`, with progress and a Retry button if a
download fails:

| Item | Where it lands | Size (approx.) |
|---|---|---|
| ffmpeg + ffprobe | `tools\` (Gyan.dev essentials build) | ~97 MB |
| yt-dlp | `tools\yt-dlp.exe` (latest release) | ~10 MB |
| YuNet face model | `models\face_detection_yunet_2023mar.onnx` | ~1 MB |
| Whisper model | downloads on first clip, not at setup (~150 MB for `base`) | — |

Nothing already present is downloaded again. The app still opens if a
download fails — **Settings → First-run setup** shows exactly what is
missing and lets you retry. `fetch-ffmpeg.ps1` does the same
provisioning by hand if the network blocks the app. Whisper itself is
not downloaded: the app shells out to a `whisper` command if one is on
PATH (`pip install openai-whisper`); without it the app still works,
just without subtitles.

**From source** — requires **Python 3.9+** and **ffmpeg**:

**Windows:**
```powershell
.\setup.cmd
.\watch-gui.cmd
# Or run the CLI:
.\watch.cmd xqc
```

`setup.cmd` creates the local `.venv`, installs Python requirements, and offers
to install Python and FFmpeg with Winget if they are not already available.

**Linux / macOS / WSL:**
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
sudo apt install ffmpeg        # macOS: brew install ffmpeg
chmod +x watch.sh
./watch.sh xqc
```

> The first clip downloads the Whisper model (~150 MB for `base`).
> The YuNet face-detection model is downloaded automatically on first facecam use.

### Building the Windows installer

See [BUILD_WINDOWS.md](BUILD_WINDOWS.md). In short: run
`build-windows.cmd` on Windows (Python 3.12 + Inno Setup 6 or 7) — it builds
the single-file exe with PyInstaller, smoke-tests it, and produces
`installer\Output\ClipWatcher-1.0.0-setup.exe`. The installer source
is [`installer/ClipWatcher.iss`](installer/ClipWatcher.iss) (fixed
AppId, so reinstalls upgrade in place; uninstall keeps your clips and
the downloaded tools/models). There is no auto-updater yet. The
[release workflow](.github/workflows/release-windows.yml) does the same
build automatically when you push a tag like `v1.0.0`.

### Optional settings

Create a local `config.toml` for reusable settings. Do not commit this file if
it contains private values; command-line options override its values.
`requirements.txt` installs `tomli` automatically on Python 3.9 and 3.10.

---

## 🎯 Usage Examples

```bash
./watch.sh sodapoppin                            # Twitch channel
./watch.sh https://www.twitch.tv/sodapoppin      # Twitch URL
./watch.sh @MrBeast                              # YouTube handle
./watch.sh https://www.youtube.com/@xQc/live     # YouTube URL
./watch.sh sodapoppin --min 5                    # lower bar for quiet chats
./watch.sh sodapoppin --max-clips 3              # grab 3 highlights and exit
./watch.sh sodapoppin --layout facecam           # face on top, gameplay below
./watch.sh sodapoppin --layout facecam --cam bl  # camera fixed bottom-left
./watch.sh sodapoppin --quality 720p60 --model small --language en
./watch.sh sodapoppin --crf 20 --preset fast      # higher-quality encoding
```

```bash
# VOD — any uploaded video or local file, any video type:
python vod_clipper.py https://www.youtube.com/watch?v=VIDEO_ID
python vod_clipper.py ~/Videos/my-video.mp4 --top 10 --cut 3
python vod_clipper.py ~/Videos/podcast.mp4 --list-only        # rank only, no cutting
python vod_clipper.py ~/Videos/game.mp4 --layout facecam --transcript notes.srt
python clip_watcher.py --vod <youtube-url-or-local-video>     # same, via the Live CLI (cuts the top moment)
```

`clip_watcher.py --vod` forwards the shared options (layout, model,
quality, ...). For `--top`, `--cut`, `--clip-seconds`, `--transcript`
and the rest, use `vod_clipper.py` directly.

---

## ⚙️ All Flags

### Live (`clip_watcher.py` / `watch.sh`)

| Flag | Default | Description |
|------|---------|-------------|
| `--config PATH` | `config.toml` if present | load reusable settings from a TOML file |
| `--min N` | `10` | messages per bucket needed to call it a spike |
| `--mult X` | `2.5` | spike must be this many × the recent median |
| `--bucket N` | `10` | bucket size in seconds |
| `--window N` | `180` | median window in seconds (3 min) |
| `--warmup N` | `60` | seconds of chat history required before clipping |
| `--cooldown N` | `60` | minimum seconds between two clips |
| `--pre N` | `20` | seconds of video kept before the spike |
| `--post N` | `10` | seconds of video kept after the spike |
| `--latency X` | `4` | extra recorder flush time before cutting; requested clip window stays aligned |
| `--aspect A:B` | `9:16` | output aspect ratio |
| `--layout L` | `crop` | `crop` = plain 9:16, `facecam` = face + game |
| `--cam C` | `auto` | facecam corner: `auto` `tl` `tr` `bl` `br` |
| `--cam-zoom X` | `1.0` | facecam zoom: `0.7` = wider, `1.5` = closer |
| `--height N` | `1920` | output height px, `0` = keep source size |
| `--quality Q` | `best` | streamlink quality: `best` `720p60` `480p` |
| `--model M` | `base` | whisper model: `tiny` `base` `small` `medium` `large` |
| `--language XX` | auto | force whisper language e.g. `en` |
| `--crf N` | `23` | video quality (0–51): lower values give larger, higher-quality files |
| `--preset P` | `veryfast` | x264 speed/size tradeoff: `ultrafast` through `veryslow` |
| `--rec-keep-gb N` | `2` | maximum space for completed recordings; oldest files are removed first |
| `--chat-max-retries N` | `10` | stop after N consecutive chat connection errors; `0` = unlimited |
| `--discord-webhook-url URL` | off | send the clip filename to a Discord webhook |
| `--no-twitch-ads` | off | skip Twitch ads if streamlink supports it |
| `--no-whisper` | off | skip subtitle generation |
| `--max-clips N` | `0` | stop after N clips, `0` = never stop |
| `--verbose` | off | log every chat bucket |
| `--stop-file P` | off | exit gracefully when file P appears |

Directories `--rec-dir` `--clips-dir` `--log-dir` default to `rec/` `clips/` `logs/`.
Binary paths can be overridden with `--ffmpeg` `--ffprobe` `--streamlink` `--whisper`.

### VOD (`vod_clipper.py` / `--vod`)

| Flag | Default | Description |
|------|---------|-------------|
| `--top N` | `10` | how many top moments to rank |
| `--clip-seconds N` | `30` | clip length in seconds |
| `--cut N` | `1` | cut the top N moments (`0` = list only) |
| `--list-only` | off | rank moments, do not cut |
| `--layout L` | `crop` | `crop` = plain 9:16, `facecam` = face + game |
| `--cam C` | `auto` | facecam corner: `auto` `tl` `tr` `bl` `br` |
| `--cam-zoom X` | `1.0` | facecam zoom |
| `--height N` | `720` | output height px |
| `--aspect A:B` | `9:16` | output aspect ratio |
| `--model M` | `base` | whisper model |
| `--language XX` | auto | force whisper language |
| `--crf N` | `23` | video quality (0–51) |
| `--preset P` | `veryfast` | x264 speed/size tradeoff |
| `--transcript PATH` | off | use a transcript file for scoring + captions |
| `--transcribe` | off | transcribe the video with Whisper before scoring |
| `--no-whisper` | off | skip subtitle generation |
| `--no-hook` | off | skip the hook text burned at the top |
| `--out-dir PATH` | `clips` | where finished clips go |
| `--work-dir PATH` | `work` | working files |
| `--log-dir PATH` | `logs` | logs |

A transcript `.srt` sitting next to a local video (`<video>.srt` or
`<video>.mp4.srt`) is picked up automatically. For a YouTube link the
transcript is fetched from the video's captions when available.

---

## 🔧 How It Works

```
Stream ──► streamlink ──► rec/<channel>-<timestamp>.ts
                                    │
Chat IRC / pytchat                  │
     │                              │
     ▼                              ▼
SpikeDetector              ffmpeg cuts clip
(10s buckets,              (--pre s before +
 2.5x median)               --post s after)
     │                              │
     └──── spike? ─────────────────►│
                                    ▼
                           YuNet face detect
                           build_facecam_filter
                           (40% cam / 60% game)
                                    │
                                    ▼
                           whisper → .srt
                           srt_to_ass → word karaoke
                           burn_captions → final .mp4
```

1. **streamlink** records the stream to `rec/` — auto-restarts on drop
2. **Chat** is read anonymously (Twitch IRC / YouTube pytchat) — no token needed
3. A **spike** = bucket has ≥ `--min` messages AND ≥ `2.5×` the 3-min median
4. **ffmpeg** cuts the clip, YuNet detects the face, stacks cam (top 40%) + game (bottom 60%)
5. **Whisper** transcribes → word-by-word captions burned in with purple highlight

VOD mode works the same way, except the moments come from the video
itself instead of live chat: the video is downloaded (YouTube) or read
locally, then scored on loudness, keywords, speech density and
emphasis/laughs, and the top moments are cut with the same facecam,
hook text and captions pipeline.

---

## 📁 Output

```
rec/     raw recordings  (~2–4 GB/hr at 1080p — oldest completed files are cleaned up)
clips/   clip-<channel>-<timestamp>.mp4  +  .srt
logs/    streamlink.log  ffmpeg.log  whisper.log
```

On the installed Windows app, clips default to
`%USERPROFILE%\Videos\Clip Watcher` and working files to
`%LOCALAPPDATA%\ClipWatcher`.

---

## 📝 Notes

- Live mode only works while the channel is **live** — retries every 20 s while offline
- **YouTube** chat uses `pytchat` (installed with `requirements.txt`) — without it the tool still clips but won't detect spikes automatically
- YouTube channel live IDs are resolved with Streamlink, with optional `yt-dlp` fallback when installed
- Twitch ads are skipped automatically via `--twitch-disable-ads` if streamlink supports it
- `--latency` gives the recorder extra flush time; the cutter compensates so the requested pre/post window stays aligned
- Old recordings are pruned every minute and after clips are saved; the active recording is never deleted
- Chat retry limits apply to errors; YouTube offline/not-live checks continue retrying
- Set `CLIP_WATCHER_DISCORD_WEBHOOK` instead of storing a webhook URL in a config file
- Facecam falls back to 9:16 crop if no face is detected — use `--cam tl|tr|bl|br` to fix a corner
- Facecam auto-detection prefers corner faces so it is less likely to crop a character in the gameplay
- Adjust **Face zoom** in the GUI; higher values make the face larger, and the Clips panel previews the resulting output
- Whisper automatically uses CUDA when available, otherwise CPU; word-level timestamps drive caption highlighting
- The single-file Windows exe is slower to cold-start than a folder install (it unpacks on every launch) and trips antivirus heuristics more often — see [BUILD_WINDOWS.md](BUILD_WINDOWS.md)

---

## 📄 License

[CC BY-NC 4.0](LICENSE) © 2026 Ankur Yadav — free to use and modify, **no commercial use**.
