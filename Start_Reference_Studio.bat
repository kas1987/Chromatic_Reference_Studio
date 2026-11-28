@echo off
setlocal
title Chromatic Reference Studio - :8199
set "STUDIO_ROOT=%~dp0"
if "%STUDIO_ROOT:~-1%"=="\" set "STUDIO_ROOT=%STUDIO_ROOT:~0,-1%"

if not exist "%STUDIO_ROOT%\.venv\Scripts\ref-studio.exe" (
  echo ref-studio.exe was not found at "%STUDIO_ROOT%\.venv\Scripts\ref-studio.exe".
  exit /b 1
)

cd /d "%STUDIO_ROOT%"
echo Starting Chromatic Reference Studio (:8199).
echo The service binds only to 127.0.0.1:8199 and does not change ComfyUI.
echo Keep this window open while reviewing. Press Ctrl+C to stop.
"%STUDIO_ROOT%\.venv\Scripts\ref-studio.exe" serve --port 8199 %*
endlocal
