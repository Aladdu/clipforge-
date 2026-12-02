@echo off
rem Double-click this to run the ClipForge web app on your own PC.
rem (Run setup.bat once first.)
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (
    echo [error] No .venv found. Double-click setup.bat first, then run web.bat again.
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat
pip install -q -r requirements-web.txt
echo.
echo ============================================================
echo   ClipForge web is starting at  http://localhost:8000
echo   KEEP THIS WINDOW OPEN while you use it. Close it to stop.
echo ============================================================
start "" /min cmd /c "timeout /t 4 >nul && start http://localhost:8000"
python -m uvicorn webapp:app --host 127.0.0.1 --port 8000
pause
