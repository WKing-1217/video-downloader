@echo off
setlocal
cd /d "%~dp0"
set "LOCALAPPDATA=%~dp0build\v26\preview-profile"
set "VIDEO_DOWNLOADER_OUTPUT=%LOCALAPPDATA%\video"
if not exist "%VIDEO_DOWNLOADER_OUTPUT%" mkdir "%VIDEO_DOWNLOADER_OUTPUT%"
if exist "dist\v26\VideoDownloader\VideoDownloader.exe" (
  start "" "dist\v26\VideoDownloader\VideoDownloader.exe" --preview-2.6
) else (
  ".venv\Scripts\pythonw.exe" -B "app.py" --preview-2.6
)
endlocal
