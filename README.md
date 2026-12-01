# Clip Watcher — feat/vod-mode (Phases 0–4, prepared, NOT yet pushed)

Status (1 Dec 2026): Phase 0–4 work is complete and verified locally, but
**nothing has been pushed to GitHub**. Branch creation failed — see Blocker.

Light UI + Windows packaging (1 Dec 2026, local only, NOT pushed):
`clipwatcher_gui.py` was rebuilt to the new light professional design
(sidebar, large 9:16 preview, ranked Top-10 score cards) and the full
Windows launcher was prepared (`ClipWatcher.spec`, `installer/`,
`build-windows.cmd`, `fetch-ffmpeg.ps1`, `BUILD_WINDOWS.md`). The
Windows `.exe` itself must be built on Windows (PyInstaller does not
cross-build from Linux) — see BUILD_WINDOWS.md. No merge, no push.

## Blocker — GitHub App cannot write to this repo (yet)

`create_branch` for `feat/vod-mode` from main
`5042341e911e7cbe9f966b71dacaa7fc2b783243` was approved by the user but
GitHub returned:

`403 Resource not accessible by integration` on
`POST /repos/itsankyz/clip-watcher/git/refs`

Read access works (branches listed, files read). Write access does not.
Fix: the user (repo owner) must open
https://github.com/apps/meta-muse-ai/installations/new
and select repository `itsankyz/clip-watcher` for the Muse GitHub App
(with Contents write). Then re-run branch creation + push. Main is
unchanged (head still 5042341e911e7cbe9f966b71dacaa7fc2b783243).

Name decision: keep **Clip Watcher**. No rename to Clipper anywhere.

## VOD works on ANY video type (updated 1 Dec 2026)

VOD is NOT gaming-only. Scoring is loudness + speech density +
generic emphasis words (wow, amazing, important, here's how, look at
this, etc.). Gaming words are only a small subset. Facecam default:
VOD inherits the Live layout (Facecam + gameplay), falling back to a
plain 9:16 crop when no face is found (user decision, 1 Dec 2026).
Tested locally: tutorial Top 1 score 41, podcast Top 1 score 51, gaming Top 1
still 67 (unchanged), loudness-only music Top 1 still 37. Live mode
untouched.

## UI — Live | VOD tabs (Phases 3–4, 1 Dec 2026)

Only `clipwatcher_gui.py` changed. Same CustomTkinter app, same orange
`#f97316` accent, palette and Segoe UI fonts, same name **Clip Watcher**
(no rename). Window is now 860x780 (was 860x720) so the tabs fit.

- **Header (unchanged):** "clip-watcher", status dot + status text,
  About button.
- **Live tab (unchanged behaviour):** every original control is still
  there with the same defaults — Channel / URL entry, Min msgs / 10 s
  (5), Spike multiplier (2.0), Quality (best), Whisper model (small),
  Subtitles on, Clip layout (Facecam + gameplay), Camera corner (auto),
  Face zoom (1.0x), Clips folder + Browse / Open folder, orange
  "Start watching" + "Stop" (disabled until running). New: one hint
  line under the buttons.
- **VOD tab (new):** "Video link or file" entry + Browse file button
  (YouTube / Twitch VOD / Kick URL, or a local video — any kind, not
  just gaming), Top moments (10), Clip length in seconds (30),
  Transcribe with Whisper checkbox (off; slow, only if no captions
  found), orange "Find Best Clips" button, "Cut Selected Clip" button
  (disabled until a moment is selected), Top moments results list
  (time + score + text). Layout, Quality, Whisper model and Subtitles
  are NOT duplicated — VOD reuses the Live tab's settings (same
  variables). Note: Live's default layout is Facecam + gameplay, so
  VOD cuts also default to facecam and fall back to a plain 9:16 crop
  when no face is found.
- **Shared bottom pane (both tabs):** Clips panel (preview + list,
  double-click to play) and Log panel (coloured tags) — unchanged.
- **Status text:** VOD steps report as Analysing → Top N ready →
  Cutting → Clip saved, or a clear error in the log (e.g. yt-dlp /
  ffmpeg missing, no moments found). The GUI never crashes on a VOD
  error. Closing the window also kills a running VOD job.
- Previews: `ui-preview-live.png` and `ui-preview-vod.png` in this
  folder are screenshots of the new UI (local-only previews, not part
  of the app).

## UI — Light professional rebuild (1 Dec 2026, replaces the tabs UI above)

User direction: NOT dark, NOT generic AI slop — light, clean,
professional, like designed by a top 1% designer. Tokens (audit page
`clip-watcher-ui-audit`): warm-white canvas `#FAFAF8`, white surfaces,
hairline borders `#E7E5E0`, text `#111111` / `#6B7280`, orange
`#EA580C` (audit-page refinement of brand `#F97316`, same hue, darker
for contrast on warm white) for the ONE primary action per screen only;
success `#15803D`, warning `#92400E`, error `#B91C1C`. Cards 12px
radius, buttons/inputs 8px (token section governs; the Fluent 2
citation on the audit page says 8px/4px — recorded inconsistency,
resolved for the token section). Segoe UI, title 22 bold, body 14,
captions 12, sentence case, no emoji icons, no gradients/glass/blur.

- **Window 1280x860** (min 1100x720), resizable. **Left sidebar
  (216px):** Live / VOD / Clips / Settings + footer (Theme: Light,
  version, Check for updates, About). No top tabs.
- **Header:** view title + subtitle, status pill (Idle / LIVE /
  Analysing / saved / error, coloured dot + text), elapsed timer, ONE
  primary button that follows the state: Start watching / Stop (Live),
  Find Best Clips (VOD), Open folder (Clips), Check for updates
  (Settings). Live running always wins, so Stop is reachable from any view.
- **Live view:** every original control and default kept (Min msgs 5,
  Spike 2.0, Quality best, Whisper small, Subtitles on, Facecam +
  gameplay, Camera auto, Face zoom 1.0x, Clips folder) in a 3-column
  form grid; right side is a large 9:16 Latest-clip preview + a
  chat-spike timeline (marks from real `[clip] SPIKE` events, click a
  mark for its time) + Spikes/Clips counters.
- **VOD view:** same source/options as before (link/file + Browse,
  Top moments 10, clip length 30 s, Whisper transcribe off, shared
  Layout/Quality/Model/Subtitles from Live, facecam default). Top 10
  is now **ranked score cards** (rank, Clip score 0–100 with bar, hook
  quote, time + length chips, reason, Preview / Cut / Remove), sort by
  Score or Newest, Remove with Undo. Preview shows a frame thumbnail
  for local files. Honest progress: indeterminate bar + real stage
  text (Reading video… / Scoring moments… / Cutting clip…), never a
  fake %. Cut stays disabled until a moment is selected.
- **Clips view (new):** library of clip rows (name, size, time, Open)
  + large 9:16 preview; sidebar shows the clip count.
- **Settings view (new):** Output folder, shared Clip defaults
  (length 30/45/60, layout, model, quality, subtitles), Appearance
  (Light is the product theme), Diagnostics (ffmpeg/ffprobe/yt-dlp/
  streamlink/Python/CustomTkinter versions + Copy diagnostics),
  Updates & About (GitHub Releases check, no PyUpdater).
- **Log is a collapsible drawer** (default collapsed) with a last-line
  summary, All/Info/Warning/Error filter, Copy + Clear.
- **Empty states** per view (what belongs here + one direct action).

What did NOT change: `clip_watcher.py`, `clip_engine.py`,
`vod_clipper.py`, `requirements.txt` — live logic, scoring and
dependencies are untouched. `clipwatcher_gui.py` is the only code
file changed (1,139 → ~2,000 lines), plus two small additive,
frozen-only behaviours in the GUI: (1) `--worker` mode — the frozen
exe re-runs itself for Live/VOD work because there is no `.py` file
or system Python in the bundle (dev command unchanged); (2) frozen
user-data paths — clips default to `%USERPROFILE%\Videos\Clip
Watcher`, work/logs/recordings/stop-file to
`%LOCALAPPDATA%\ClipWatcher`, so the install folder stays clean.
One bug found and fixed in the GUI: the cut subprocess re-prints the
Top 10, which used to double the list (3 → 6 moments); those lines
are now ignored during a cut.

## Windows exe / launcher (prepared, NOT built — needs Windows)

- `ClipWatcher.spec` — PyInstaller `--onedir --windowed`, UPX off,
  two executables (`ClipWatcher.exe` GUI + `streamlink.exe` console
  sidecar from `packaging/streamlink_launcher.py`), bundled
  ffmpeg.exe/ffprobe.exe + yt-dlp.exe from `packaging/`, hidden
  imports incl. `PIL._tkinter_finder`, `clip_watcher`,
  `vod_clipper`, `clip_engine`, `pytchat`, `cv2`. No `--add-data`
  needed (no theme/assets files yet; no `.ico` yet — `icon=None`
  with a TODO in the spec).
- `installer/ClipWatcher.iss` — Inno Setup 7, per-user
  (`PrivilegesRequired=lowest`), fixed AppId
  `{CB5B398E-7DB6-4A53-AC8E-1E1A379633C1}` (never change),
  Start Menu + optional Desktop icon (unchecked), launch-on-finish,
  uninstaller removes working files only — clips are kept.
- `fetch-ffmpeg.ps1` — downloads ffmpeg essentials (Gyan.dev) +
  yt-dlp.exe (latest GitHub release), prints versions + SHA-256.
- `build-windows.cmd` — one-step build: venv → pip install →
  sidecars → PyInstaller → bundle smoke tests → Inno Setup.
- `BUILD_WINDOWS.md` — exact commands, clean-VM test checklist,
  signing/update notes, and the verified / not-verified lists.
- Previews: `ui-preview-light-live.png` and
  `ui-preview-light-vod.png` are screenshots of the new light UI.

Verification (Linux, 1 Dec 2026): `py_compile` passes on all 4
Python files; 69/69 headless checks pass under Xvfb (views, all
Live/VOD defaults, score cards, sort, remove/undo, cut-doubling fix,
log drawer + filter, progress, header states, diagnostics, frozen
worker dispatch, frozen user-data paths); measured layout fits the
1280 window (Live left column 553/566px, moment card 276/384px);
VOD end-to-end through the real new GUI on a generated 150 s local
video — Find parsed 3 moments (Top 1 at 00:01:00, score 39,
loudness-only), Cut saved a 404x720, 30.000 s clip.
NOT tested: the Windows build itself, Inno installer, clean-VM
install, cold start, installed size, SmartScreen/Defender, the
streamlink sidecar, real YouTube/Twitch/Kick download, Whisper, live
stream. The synthetic `.srt` beside the test video was not picked up
by `vod_clipper`, so E2E scoring was loudness-only (pre-existing
`vod_clipper` behaviour, not a GUI issue).

Verification: `py_compile` passes; all 42 headless checks pass under
Xvfb (tabs exist, all Live controls + defaults present, VOD Find/Cut
wiring, Cut disabled until a moment is selected, VOD command reuses
Live's model/layout); end-to-end VOD through the real GUI on a
generated 150 s local video — Find parsed 3 moments (Top 1 at
00:01:00, score 44), Cut saved a 404x720, 30.000 s clip and the status
read "Clip saved — see the Clips panel".

- `clip_engine.py` (NEW) — shared clip engine, extracted verbatim from
  clip_watcher.py: no_window, log, build_vf, srt_to_ass, burn_captions,
  probe_duration, build_facecam_filter, probe_size, manual_cam_rect,
  face helpers, _ensure_cam_model, detect_cam, ffmpeg_cut,
  _detect_device, _cleanup_rec, transcribe, notify_clip + CAM_* constants.
  All 19 functions verified byte-identical to the original.
- `clip_watcher.py` (MODIFIED) — same live code, minus the moved code,
  plus `from clip_engine import ...`. Live flags/defaults/thresholds
  unchanged. Additive only: `--vod URL` flag, `channel` positional made
  optional, and a `main()` dispatch to vod_clipper when `--vod` is given.
  Without `--vod`, the live path is byte-identical in behaviour.
- `vod_clipper.py` (NEW) — VOD mode only. `python vod_clipper.py <URL-or-file>`
  (YouTube / Twitch VOD / Kick URL or local file): yt-dlp audio-only,
  ffmpeg loudness + transcript keywords → Top 10 (30 s windows), cuts the
  chosen moment to 9:16 via clip_engine, captions re-timed (0:00 = clip
  start), hook text burned top for first 3 s. Also reachable as
  `python clip_watcher.py --vod <url>`.
- `requirements.txt` (MODIFIED) — only addition: `yt-dlp` (needed for VOD).
  All existing lines unchanged.
- `clipwatcher_gui.py` (MODIFIED, Phases 3–4) — Live | VOD tabs,
  VOD Find/Cut wired to `vod_clipper.py` as a subprocess, shared
  Layout/Quality/Model/Subtitles from the Live tab, shared Clips + Log
  pane, status updates and disabled states. Live controls and
  behaviour unchanged. See the UI section above.

NOT touched: `clip_watcher.py` live logic, `clip_engine.py`,
`vod_clipper.py` scoring, `requirements.txt`, `installer/`.
Branding: name stays Clip Watcher (no rename); polish only — same
orange accent, palette and fonts.

## Verification done locally (Python 3.12, ffmpeg 8.1.2)

- `py_compile` passes on all 4 Python files.
- Phase 1 `--help` (before --vod): byte-identical to main baseline.
- Phase 2 `--help`: differs only by the new `--vod` flag and `[channel]`.
- Live dry-run `clip_watcher.py xqc`: exit 1, `error: streamlink not
  found -- pip install streamlink` — identical to the original file
  (streamlink is not installed in this sandbox).
- parse_channel / SpikeDetector / build_vf outputs unchanged.
- VOD test on a generated 150 s 640x360 video (loud 60–90 s, synthetic
  SRT with "oh my god" at 65 s): Top 1 = 00:01:00 score 67 (loudness
  0.62 + 4 keyword hits). Cut produced 404x720, 30.000 s. Clip SRT
  re-timed (65 s line → 00:00:05,000). Loudness-only run (no transcript):
  Top 1 still 00:01:00. `--vod` dispatch via clip_watcher.py produced
  the same 404x720 / 30 s clip.
- NOT tested: real GTA 6 VOD, real YouTube/Twitch/Kick URL download
  (yt-dlp not installed here, no network video test), Whisper
  transcription path, facecam layout in VOD, Windows GUI.

## To push once access is fixed

Follow `/opt/hatch/connectors/github/references/snapshot-push.md`:
create branch `feat/vod-mode` from `main`, then push these files with
`github push-files` (source-dir = this folder). Do NOT merge to main.
