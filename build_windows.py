from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "youtube_downloader.py"
ASSETS = ROOT / "assets"
DIST = ROOT / "dist"
WORK = ROOT / "build"
APP_NAME = "YouTubeDownloader"
APP_DIR = DIST / APP_NAME
ZIP_PATH = ROOT / "YouTubeDownloader_Portable.zip"


def main() -> int:
    if sys.platform != "win32":
        print("ERROR: This script must be run on Windows. PyInstaller is not a cross-compiler.")
        return 2
    if platform.machine().lower() not in {"amd64", "x86_64", "x64"}:
        print("ERROR: This build kit currently targets Windows x64.")
        return 2

    required = [ASSETS / "ffmpeg.exe", ASSETS / "ffprobe.exe", ASSETS / "deno.exe"]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        print("ERROR: Missing bundled FFmpeg files:")
        for item in missing:
            print("  -", item)
        print("Run PrepareFFmpeg.ps1 first, or double-click the provided build BAT file.")
        return 2

    try:
        import PyInstaller  # noqa: F401
        import yt_dlp  # noqa: F401
    except ImportError as exc:
        print(f"ERROR: A required package is missing: {exc}")
        print('Run: python -m pip install -U "yt-dlp[default]" pyinstaller')
        return 2

    if DIST.exists():
        shutil.rmtree(DIST)
    if WORK.exists():
        shutil.rmtree(WORK)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    from PyInstaller.__main__ import run as pyinstaller_run

    args = [
        str(SCRIPT),
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        f"--name={APP_NAME}",
        f"--distpath={DIST}",
        f"--workpath={WORK}",
        f"--specpath={WORK}",
        "--add-binary",
        f"{required[0]};.",
        "--add-binary",
        f"{required[1]};.",
        "--add-binary",
        f"{required[2]};.",
    ]

    # yt-dlp loads extractors and optional network/crypto packages dynamically.
    # Collect all available default-extra packages to avoid missing modules in the EXE.
    collect_candidates = [
        "yt_dlp",
        "yt_dlp_ejs",
        "certifi",
        "curl_cffi",
        "brotli",
        "websockets",
        "mutagen",
        "Cryptodome",
    ]
    for module_name in collect_candidates:
        try:
            if importlib.util.find_spec(module_name) is not None:
                args.extend(["--collect-all", module_name])
        except (ImportError, ModuleNotFoundError, ValueError):
            continue

    # Preserve package metadata used by yt-dlp-ejs version checks.
    try:
        from importlib.metadata import distribution
        for dist_name in ("yt-dlp", "yt-dlp-ejs"):
            try:
                distribution(dist_name)
                args.extend(["--copy-metadata", dist_name])
            except Exception:
                pass
    except Exception:
        pass

    print("Building YouTubeDownloader.exe. This may take a few minutes...")
    pyinstaller_run(args)

    if not (APP_DIR / f"{APP_NAME}.exe").is_file():
        print("ERROR: PyInstaller finished but the EXE was not found.")
        return 1

    readme = ROOT / "使用说明_便携版.txt"
    if readme.is_file():
        shutil.copy2(readme, APP_DIR / readme.name)

    print("Creating portable ZIP...")
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for file_path in APP_DIR.rglob("*"):
            if file_path.is_file():
                archive.write(file_path, file_path.relative_to(DIST))

    print("\nBUILD COMPLETE")
    print(f"EXE: {APP_DIR / (APP_NAME + '.exe')}")
    print(f"ZIP: {ZIP_PATH}")
    print("The portable ZIP contains the app, yt-dlp, Python runtime, FFmpeg, FFprobe, and Deno.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
