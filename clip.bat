@echo off
rem Usage:  clip.bat "https://youtube.com/watch?v=..." --num 3
rem (activates the venv for you, then forwards all arguments to clip.py)
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (
    echo [error] venv not found. Follow the README setup first:
    echo   python -m venv .venv
    echo   .venv\Scripts\activate
    echo   pip install -r requirements.txt
    exit /b 1
)
call .venv\Scripts\activate.bat
python clip.py %*
