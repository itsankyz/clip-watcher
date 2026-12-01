# Downloads the sidecar binaries for the Clip Watcher Windows build.
#
#   packaging/ffmpeg/ffmpeg.exe  + ffprobe.exe  (Gyan.dev essentials build)
#   packaging/yt-dlp.exe         (standalone yt-dlp release binary)
#
# Run from the branch folder:  powershell -ExecutionPolicy Bypass -File fetch-ffmpeg.ps1
# Already-downloaded files are skipped. Versions and SHA-256 hashes are
# printed for the record — pin them in BUILD_WINDOWS.md after the first
# verified download; this script deliberately verifies nothing against
# a hard-coded hash, because no hash was verified for this project yet.
$ErrorActionPreference = "Stop"
$Branch = Split-Path -Parent $MyInvocation.MyCommand.Path
$FfmpegDir = Join-Path $Branch "packaging\ffmpeg"
$TempDir = Join-Path $env:TEMP "clipwatcher-sidecars"
New-Item -ItemType Directory -Force -Path $FfmpegDir, $TempDir | Out-Null

function Show-FileInfo($Path, $Label) {
    $hash = (Get-FileHash -Algorithm SHA256 $Path).Hash
    $ver = ""
    try { $ver = (& $Path -version 2>$null | Select-Object -First 1) } catch {}
    if (-not $ver) { try { $ver = (& $Path --version 2>$null | Select-Object -First 1) } catch {} }
    Write-Host "$Label : $Path"
    if ($ver) { Write-Host "  version: $ver" }
    Write-Host "  SHA-256: $hash"
}

# --- ffmpeg + ffprobe (Gyan.dev essentials) ---
$ffmpegExe = Join-Path $FfmpegDir "ffmpeg.exe"
$ffprobeExe = Join-Path $FfmpegDir "ffprobe.exe"
if (-not (Test-Path $ffmpegExe) -or -not (Test-Path $ffprobeExe)) {
    Write-Host "Downloading ffmpeg essentials (Gyan.dev)..."
    $zip = Join-Path $TempDir "ffmpeg-release-essentials.zip"
    Invoke-WebRequest -Uri "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip
    $extract = Join-Path $TempDir "ffmpeg-essentials"
    if (Test-Path $extract) { Remove-Item -Recurse -Force $extract }
    Expand-Archive -Path $zip -DestinationPath $extract
    $found = Get-ChildItem -Recurse -Filter "ffmpeg.exe" $extract | Select-Object -First 1
    if (-not $found) { throw "ffmpeg.exe not found in the downloaded archive" }
    Copy-Item (Join-Path $found.DirectoryName "ffmpeg.exe") $ffmpegExe -Force
    Copy-Item (Join-Path $found.DirectoryName "ffprobe.exe") $ffprobeExe -Force
    Write-Host "ffmpeg extracted to $FfmpegDir"
} else {
    Write-Host "ffmpeg/ffprobe already present, skipping download."
}
Show-FileInfo $ffmpegExe "ffmpeg"
Show-FileInfo $ffprobeExe "ffprobe"

# --- yt-dlp (standalone release binary) ---
$ytdlpExe = Join-Path $Branch "packaging\yt-dlp.exe"
if (-not (Test-Path $ytdlpExe)) {
    Write-Host "Downloading yt-dlp.exe (latest GitHub release)..."
    $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
    $asset = $rel.assets | Where-Object { $_.name -eq "yt-dlp.exe" } | Select-Object -First 1
    if (-not $asset) { throw "yt-dlp.exe asset not found in the latest release" }
    Write-Host "  release: $($rel.tag_name)"
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $ytdlpExe
} else {
    Write-Host "yt-dlp.exe already present, skipping download."
}
Show-FileInfo $ytdlpExe "yt-dlp"

Write-Host ""
Write-Host "Sidecars ready. Record the versions + SHA-256 values above in BUILD_WINDOWS.md."
