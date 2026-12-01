; Clip Watcher — Inno Setup 7 installer script.
; Per-user install (no admin prompt). Build with:  build-windows.cmd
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
; SetupIconFile=..\packaging\clipwatcher.ico
; (uncomment once packaging\clipwatcher.ico exists: 16/32/48/64/256px)

[Files]
; The whole PyInstaller --onedir bundle. Settings are not a file yet
; (the GUI keeps them in memory), so there is no onlyifdoesntexist entry.
Source: "..\dist\ClipWatcher\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Clip Watcher"; Filename: "{app}\ClipWatcher.exe"
Name: "{autodesktop}\Clip Watcher"; Filename: "{app}\ClipWatcher.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; Flags: unchecked

[Run]
Filename: "{app}\ClipWatcher.exe"; Description: "Launch Clip Watcher"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Working files only (recordings, logs, preview cache). The user's clips
; live in %USERPROFILE%\Videos\Clip Watcher and are NEVER deleted here.
Type: filesandordirs; Name: "{localappdata}\ClipWatcher"
