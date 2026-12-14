@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

echo ============================================================
echo           YouTube Downloader - Windows Build
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python was not found. Install Python and enable Add Python to PATH.
    pause
    exit /b 1
)

echo [1/3] Installing or updating required Python packages...
python -m pip install --upgrade "yt-dlp[default]" "pyinstaller>=6.22.3"
if errorlevel 1 (
    echo [ERROR] Python package installation failed. Check your internet connection.
    pause
    exit /b 1
)

echo.
echo [2/3] Preparing FFmpeg files...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0PrepareFFmpeg.ps1"
if errorlevel 1 (
    echo [ERROR] Could not prepare FFmpeg. Please check the error above.
    pause
    exit /b 1
)

echo.
echo [3/3] Building the EXE and portable ZIP...
python "%~dp0build_windows.py"
if errorlevel 1 (
    echo [ERROR] Build failed. Please send the messages above for troubleshooting.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo BUILD SUCCESSFUL!
echo The portable package is: YouTubeDownloader_Portable.zip
echo The EXE is inside: dist\YouTubeDownloader\YouTubeDownloader.exe
echo ============================================================
pause
