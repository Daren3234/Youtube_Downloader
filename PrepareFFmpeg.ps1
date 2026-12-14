$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$AssetDir = Join-Path $Root 'assets'
New-Item -ItemType Directory -Force -Path $AssetDir | Out-Null

$ffmpegCommand = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
$ffprobeCommand = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
$ffmpegPath = if ($ffmpegCommand) { $ffmpegCommand.Source } else { $null }
$ffprobePath = if ($ffprobeCommand) { $ffprobeCommand.Source } else { $null }

# If ffprobe is not separately on PATH, look beside ffmpeg.exe.
if (-not $ffprobePath -and $ffmpegPath) {
    $sibling = Join-Path (Split-Path -Parent $ffmpegPath) 'ffprobe.exe'
    if (Test-Path $sibling) { $ffprobePath = $sibling }
}

# If FFmpeg is not installed or is incomplete, fetch the official Windows essentials build.
if (-not $ffmpegPath -or -not $ffprobePath) {
    Write-Host 'FFmpeg was not found completely on PATH. Downloading the Windows essentials package from Gyan.dev...'
    $zipPath = Join-Path $env:TEMP 'ffmpeg-release-essentials.zip'
    $extractPath = Join-Path $env:TEMP 'YouTubeDownloader-FFmpeg'
    $downloadUrl = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'
    Invoke-WebRequest -Uri $downloadUrl -OutFile $zipPath
    if (Test-Path $extractPath) { Remove-Item $extractPath -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $extractPath | Out-Null
    Expand-Archive -Path $zipPath -DestinationPath $extractPath -Force
    $foundFfmpeg = Get-ChildItem -Path $extractPath -Filter 'ffmpeg.exe' -File -Recurse | Select-Object -First 1
    $foundFfprobe = Get-ChildItem -Path $extractPath -Filter 'ffprobe.exe' -File -Recurse | Select-Object -First 1
    if (-not $foundFfmpeg -or -not $foundFfprobe) {
        throw 'The downloaded FFmpeg package did not contain ffmpeg.exe and ffprobe.exe.'
    }
    $ffmpegPath = $foundFfmpeg.FullName
    $ffprobePath = $foundFfprobe.FullName
}

Copy-Item -LiteralPath $ffmpegPath -Destination (Join-Path $AssetDir 'ffmpeg.exe') -Force
Copy-Item -LiteralPath $ffprobePath -Destination (Join-Path $AssetDir 'ffprobe.exe') -Force
Write-Host 'FFmpeg tools are ready in the assets folder.' -ForegroundColor Green


# Prepare Deno: yt-dlp uses it to solve current YouTube JavaScript challenges.
$denoCommand = Get-Command deno.exe -ErrorAction SilentlyContinue
$denoPath = if ($denoCommand) { $denoCommand.Source } else { $null }
if (-not $denoPath) {
    Write-Host 'Deno was not found. Downloading the latest official Windows x64 release...'
    $denoZip = Join-Path $env:TEMP 'deno-windows-x64.zip'
    $denoExtract = Join-Path $env:TEMP 'YouTubeDownloader-Deno'
    $denoUrl = 'https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip'
    Invoke-WebRequest -Uri $denoUrl -OutFile $denoZip
    if (Test-Path $denoExtract) { Remove-Item $denoExtract -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $denoExtract | Out-Null
    Expand-Archive -Path $denoZip -DestinationPath $denoExtract -Force
    $foundDeno = Get-ChildItem -Path $denoExtract -Filter 'deno.exe' -File -Recurse | Select-Object -First 1
    if (-not $foundDeno) { throw 'The downloaded Deno package did not contain deno.exe.' }
    $denoPath = $foundDeno.FullName
}
Copy-Item -LiteralPath $denoPath -Destination (Join-Path $AssetDir 'deno.exe') -Force
Write-Host 'Deno is ready in the assets folder.' -ForegroundColor Green
