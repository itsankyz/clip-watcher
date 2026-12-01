@echo off
REM Clip Watcher — one-step Windows build: venv -> sidecars -> PyInstaller -> Inno Setup.
REM Run on Windows from this folder:  build-windows.cmd
REM Needs: Python 3.12 (py launcher), Inno Setup 7 (ISCC.exe), internet for the first run.
setlocal
cd /d "%~dp0"

echo [1/5] Python venv...
py -3.12 -m venv .venv 2>nul
if not exist .venv\Scripts\python.exe (
  echo Python 3.12 not found via the py launcher. Install Python 3.12 from python.org
  echo and make sure the "py" launcher is on PATH, then run this again.
  exit /b 1
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

echo [2/5] Sidecar binaries (ffmpeg, ffprobe, yt-dlp)...
powershell -NoProfile -ExecutionPolicy Bypass -File fetch-ffmpeg.ps1
if errorlevel 1 exit /b 1
if not exist packaging\ffmpeg\ffmpeg.exe (
  echo MISSING packaging\ffmpeg\ffmpeg.exe - see fetch-ffmpeg.ps1 output above.
  exit /b 1
)
if not exist packaging\ffmpeg\ffprobe.exe (
  echo MISSING packaging\ffmpeg\ffprobe.exe - see fetch-ffmpeg.ps1 output above.
  exit /b 1
)
if not exist packaging\yt-dlp.exe (
  echo MISSING packaging\yt-dlp.exe - see fetch-ffmpeg.ps1 output above.
  exit /b 1
)

echo [3/5] PyInstaller (ClipWatcher.spec --onedir --windowed)...
.venv\Scripts\pyinstaller.exe --noconfirm --clean ClipWatcher.spec
if errorlevel 1 exit /b 1

echo [4/5] Bundle smoke tests...
dist\ClipWatcher\streamlink.exe --version
if errorlevel 1 (
  echo SMOKE TEST FAILED: streamlink sidecar did not run. See BUILD_WINDOWS.md.
  exit /b 1
)
dist\ClipWatcher\ffmpeg.exe -version >nul
if errorlevel 1 (
  echo SMOKE TEST FAILED: bundled ffmpeg.exe did not run.
  exit /b 1
)
dist\ClipWatcher\ClipWatcher.exe --worker vod --help >nul
if errorlevel 1 (
  echo SMOKE TEST FAILED: frozen --worker dispatch did not work.
  exit /b 1
)
echo Smoke tests passed.

echo [5/5] Inno Setup installer...
set "ISCC=%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 7\ISCC.exe"
if not exist "%ISCC%" (
  echo ISCC.exe not found. Install Inno Setup 7 from jrsoftware.org/isinfo.php
  echo then run this again. The PyInstaller bundle is already built in dist\ClipWatcher\.
  exit /b 1
)
"%ISCC%" installer\ClipWatcher.iss
if errorlevel 1 exit /b 1

echo.
echo DONE. Installer: installer\Output\ClipWatcher-1.0.0-setup.exe
echo Bundle (for debugging): dist\ClipWatcher\ClipWatcher.exe
endlocal
