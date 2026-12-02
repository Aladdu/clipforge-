@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo   ClipForge setup  (Python 3.12 + FFmpeg + dependencies)
echo ============================================================
echo.

rem ---- FFmpeg ----
where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo [1/3] Installing FFmpeg with winget...
    winget install --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
) else (
    echo [1/3] FFmpeg already installed - OK
)

rem ---- Python 3.12 (3.14/3.15 are too new for onnxruntime) ----
py -3.12 --version >nul 2>nul
if errorlevel 1 (
    echo [2/3] Python 3.12 not found - installing with winget...
    winget install --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
)
py -3.12 --version >nul 2>nul
if errorlevel 1 (
    echo.
    echo [error] Python 3.12 is still not visible to the 'py' launcher.
    echo Close this window, open a NEW Command Prompt, and run setup.bat again.
    pause
    exit /b 1
)
echo [2/3] Python 3.12 - OK

rem ---- venv + packages ----
echo [3/3] Creating .venv and installing packages...
if exist .venv (
    echo       removing old .venv ...
    rmdir /s /q .venv
)
py -3.12 -m venv .venv
if errorlevel 1 (
    echo [error] could not create the venv.
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt -r requirements-web.txt
if errorlevel 1 (
    echo.
    echo [error] pip install failed - scroll up to see the reason.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   Setup complete!
echo   IMPORTANT: close this window, then double-click  web.bat
echo   (opens the web app in your browser at http://localhost:8000)
echo   Or use the terminal:  clip.bat "https://youtube.com/watch?v=REAL_ID"
echo ============================================================
pause
