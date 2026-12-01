; Clip Watcher — Inno Setup 7 installer script.
; Installs ONE file: ClipWatcher.exe (PyInstaller --onefile).
; ffmpeg/ffprobe/yt-dlp and the Whisper + YuNet models are NOT in the
; installer — the app downloads them on first launch into
; %LOCALAPPDATA%\ClipWatcher (see first_run_setup.py).
; Build with:  build-windows.cmd
; or directly:  ISCC.exe installer\ClipWatcher.iss
;
; AppId is a fixed GUID generated once (2026-12-01) and must NEVER change:
; the same AppId upgrades in place, a new AppId installs a second copy.
#define AppName "Clip Watcher"
#define AppVersion "1.0.0"

[Setup]
AppId={{CB5B398E-7DB6-4A53-AC8E-1E1A379633C1}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Ankur Yadav
AppPublisherURL=https://github.com/itsankyz/clip-watcher
DefaultDirName={autopf}\Clip Watcher
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=ClipWatcher-{#AppVersion}-setup
UninstallDisplayIcon={app}\ClipWatcher.exe
; SetupIconFile=..\clipwatcher.ico
; (uncomment once a multi-resolution .ico exists: 16/32/48/64/256px)

[Files]
; The single-file exe. Nothing else is installed — tools and models
; arrive on first launch (see the header comment above).
Source: "..\dist\ClipWatcher.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Clip Watcher"; Filename: "{app}\ClipWatcher.exe"
Name: "{autodesktop}\Clip Watcher"; Filename: "{app}\ClipWatcher.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; Flags: unchecked

[Run]
Filename: "{app}\ClipWatcher.exe"; Description: "Launch Clip Watcher"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Working files only (recordings, work files, logs). The user's clips
; (%USERPROFILE%\Videos\Clip Watcher) are NEVER deleted, and neither are
; the tools + models downloaded after install
; (%LOCALAPPDATA%\ClipWatcher\tools and ...\models) — keeping them means
; a reinstall does not re-download ~100 MB of ffmpeg/yt-dlp and the
; models, and an uninstall does not throw away a slow first-run setup.
Type: filesandordirs; Name: "{localappdata}\ClipWatcher\rec"
Type: filesandordirs; Name: "{localappdata}\ClipWatcher\work"
Type: filesandordirs; Name: "{localappdata}\ClipWatcher\logs"
