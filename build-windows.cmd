@echo off
REM Clip Watcher — one-step Windows build: venv -> PyInstaller (onefile) -> Inno Setup.
REM Run on Windows from this folder:  build-windows.cmd
REM Needs: Python 3.12 (py launcher), Inno Setup 7 (ISCC.exe), internet for pip.
REM
REM The exe is ONE file (dist\ClipWatcher.exe). ffmpeg/ffprobe/yt-dlp and the
REM Whisper + YuNet models are NOT bundled — the app downloads them on first
REM launch into %LOCALAPPDATA%\ClipWatcher (see first_run_setup.py). That is
REM why this script no longer runs fetch-ffmpeg.ps1 for the build; that script
REM is now the manual fallback for provisioning a machine by hand.
setlocal
cd /d "%~dp0"

echo [1/4] Python venv...
py -3.12 -m venv .venv 2>nul
if not exist .venv\Scripts\python.exe (
  echo Python 3.12 not found via the py launcher. Install Python 3.12 from python.org
  echo and make sure the "py" launcher is on PATH, then run this again.
  exit /b 1
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
REM PyInstaller is the build tool, not a runtime dependency, so it is
REM not in requirements.txt -- install it here or the next step fails
REM with "pyinstaller.exe not found" in a fresh venv.
.venv\Scripts\python.exe -m pip install pyinstaller
if errorlevel 1 exit /b 1

echo [2/4] PyInstaller (ClipWatcher.spec --onefile --windowed)...
.venv\Scripts\pyinstaller.exe --noconfirm --clean ClipWatcher.spec
if errorlevel 1 exit /b 1
if not exist dist\ClipWatcher.exe (
  echo MISSING dist\ClipWatcher.exe - PyInstaller did not produce the onefile exe.
  exit /b 1
)

echo [3/4] Bundle smoke tests...
dist\ClipWatcher.exe --worker streamlink --version
if errorlevel 1 (
  echo SMOKE TEST FAILED: --worker streamlink did not run. The streamlink
  echo library is missing from the exe - see BUILD_WINDOWS.md.
  exit /b 1
)
dist\ClipWatcher.exe --worker vod --help >nul
if errorlevel 1 (
  echo SMOKE TEST FAILED: frozen --worker vod dispatch did not work.
  exit /b 1
)
dist\ClipWatcher.exe --worker live --help >nul
if errorlevel 1 (
  echo SMOKE TEST FAILED: frozen --worker live dispatch did not work.
  exit /b 1
)
echo Smoke tests passed.

echo [4/4] Inno Setup installer...
set "ISCC=%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 7\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  echo ISCC.exe not found. Install Inno Setup 6 or 7 from jrsoftware.org/isinfo.php
  echo then run this again. The single-file exe is already built in dist\.
  exit /b 1
)
"%ISCC%" installer\ClipWatcher.iss
if errorlevel 1 exit /b 1

echo.
echo DONE. Installer: installer\Output\ClipWatcher-1.0.0-setup.exe
echo Single exe (for debugging): dist\ClipWatcher.exe
echo First run on the user's PC downloads ffmpeg/ffprobe/yt-dlp + models
echo into %%LOCALAPPDATA%%\ClipWatcher - see BUILD_WINDOWS.md.
endlocal
