@echo off
rem Double-click this file to set up and start NEXUS AI.
cd /d "%~dp0"

findstr /c:"def create_app" app\__init__.py >nul 2>&1 || goto badcopy
if not exist .venv\Scripts\python.exe python -m venv .venv
if not exist .venv\Scripts\python.exe goto nopython

echo Installing packages (the first time takes a few minutes)...
.venv\Scripts\python.exe -m pip install -q -r requirements.txt || goto failed

if exist .env goto database
if exist ..\NEXUS_AI\.env copy ..\NEXUS_AI\.env .env >nul
if exist .env goto database
copy .env.example .env >nul
echo Fill in .env (SECRET_KEY, SUPABASE, GEMINI_API_KEY), save it, and close Notepad.
notepad .env

:database
echo Checking the database...
.venv\Scripts\python.exe -m flask --app main init-db || goto failed

echo.
echo Starting. Open http://127.0.0.1:5000 in your browser. Press Ctrl+C to stop.
.venv\Scripts\python.exe main.py
goto done

:badcopy
echo app\__init__.py is wrong. Extract the whole ZIP again into a new, empty folder.
goto done
:nopython
echo Python was not found. Install Python 3.12 from python.org and tick "Add to PATH".
goto done
:failed
echo.
echo Something failed. Copy the messages above and send them.
:done
pause
