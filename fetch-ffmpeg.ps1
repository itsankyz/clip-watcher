# Clip Watcher — manual provisioning fallback.
#
# What this is now: the manual version of the app's first-run setup
# (first_run_setup.py). It installs the SAME tools and models into the
# SAME place the app does — %LOCALAPPDATA%\ClipWatcher\tools and
# %LOCALAPPDATA%\ClipWatcher\models — so the app picks them up
# immediately on next launch. It is NOT a build step any more: the
# single-file exe (build-windows.cmd) does not bundle these.
#
# Use it when the in-app download fails (offline machine, blocked
# network, or a download that keeps erroring in Settings -> First-run
# setup). Run it from a PowerShell window; no admin rights needed.
#
# Downloads: Gyan.dev ffmpeg-release-essentials.zip (ffmpeg + ffprobe),
# the latest yt-dlp.exe release, and the YuNet face model from
# opencv_zoo. Existing, valid files are kept, not re-downloaded.
# Whisper is NOT downloaded here: there is no standalone whisper binary.
# If you want subtitles, install Python, then: pip install openai-whisper
# The Whisper model then downloads itself the first time a clip is made.
#
# Usage:  powershell -ExecutionPolicy Bypass -File fetch-ffmpeg.ps1

$ErrorActionPreference = 'Stop'
$base    = Join-Path $env:LOCALAPPDATA 'ClipWatcher'
$tools   = Join-Path $base 'tools'
$models  = Join-Path $base 'models'
New-Item -ItemType Directory -Force -Path $tools, $models | Out-Null

function Get-File-Safe {
    param([string]$Url, [string]$Out)
    if (Test-Path $Out) { Write-Host "  keeping existing $Out"; return $true }
    Write-Host "  downloading $Url"
    try {
        Invoke-WebRequest -Uri $Url -OutFile $Out -UseBasicParsing -TimeoutSec 300
        return $true
    } catch {
        Write-Warning "  FAILED: $($_.Exception.Message)"
        if (Test-Path $Out) { Remove-Item $Out -Force }
        return $false
    }
}

# --- ffmpeg + ffprobe (Gyan.dev essentials build, same source the app uses) ---
$ffmpeg = Join-Path $tools 'ffmpeg.exe'
$ffprobe = Join-Path $tools 'ffprobe.exe'
if ((Test-Path $ffmpeg) -and (Test-Path $ffprobe)) {
    Write-Host "ffmpeg + ffprobe already present, skipping."
} else {
    Write-Host "Installing ffmpeg + ffprobe..."
    $zip = Join-Path $env:TEMP 'ffmpeg-release-essentials.zip'
    if (Get-File-Safe 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' $zip) {
        $extract = Join-Path $env:TEMP 'clipwatcher-ffmpeg'
        if (Test-Path $extract) { Remove-Item $extract -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $extract -Force
        $bin = Get-ChildItem -Path $extract -Filter 'ffmpeg.exe' -Recurse | Select-Object -First 1
        if ($bin) {
            Copy-Item $bin.FullName $ffmpeg -Force
            $probe = Get-ChildItem -Path $extract -Filter 'ffprobe.exe' -Recurse | Select-Object -First 1
            if ($probe) { Copy-Item $probe.FullName $ffprobe -Force }
        }
        Remove-Item $extract -Recurse -Force
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
        if ((Test-Path $ffmpeg) -and (Test-Path $ffprobe)) {
            Write-Host "ffmpeg + ffprobe OK."
        } else {
            Write-Warning "ffmpeg/ffprobe not found in the downloaded archive."
        }
    } else {
        Write-Warning "ffmpeg download failed — the app will offer Retry in Settings."
    }
}

# --- yt-dlp (latest release binary from GitHub) ---
$ytdlp = Join-Path $tools 'yt-dlp.exe'
if (Test-Path $ytdlp) {
    Write-Host "yt-dlp already present, skipping."
} else {
    Write-Host "Installing yt-dlp..."
    try {
        $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest' -TimeoutSec 60
        $asset = $release.assets | Where-Object { $_.name -eq 'yt-dlp.exe' } | Select-Object -First 1
        if ($asset -and (Get-File-Safe $asset.browser_download_url $ytdlp)) {
            Write-Host "yt-dlp OK."
        } else {
            Write-Warning "yt-dlp.exe not found in the latest release."
        }
    } catch {
        Write-Warning "yt-dlp lookup failed: $($_.Exception.Message)"
    }
}

# --- YuNet face model (same URL as assets/download_model.py) ---
$yunet = Join-Path $models 'face_detection_yunet_2023mar.onnx'
if ((Test-Path $yunet) -and ((Get-Item $yunet).Length -gt 100KB)) {
    Write-Host "YuNet face model already present, skipping."
} else {
    Write-Host "Installing YuNet face model..."
    if (Get-File-Safe 'https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx' $yunet) {
        Write-Host "YuNet face model OK."
    } else {
        Write-Warning "YuNet download failed — facecam falls back to a plain 9:16 crop."
    }
}

Write-Host ""
Write-Host "Provisioned into: $base"
Write-Host "Launch Clip Watcher and check Settings -> Diagnostics to confirm."
