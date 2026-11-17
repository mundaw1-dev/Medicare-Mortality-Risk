::app_api.bat
:: Starts the scoring API and its browser page.
::   Page: http://127.0.0.1:8000/     Docs: http://127.0.0.1:8000/docs
:: Needs a trained model (run an update once) and API_KEY set in .env.
:: Any older copy of the API still running is stopped first.
:: Close this window to stop the API.
@echo off
setlocal
cd /d "%~dp0"
title Medicare Patient Mortality Risk - API

:: 1. Is this the current version of the API?
findstr /c:"/features" app_api.py >nul 2>&1
if errorlevel 1 goto :old_files

:: 2. Is an API key set?
findstr /b /c:"API_KEY=" .env >nul 2>&1
if errorlevel 1 goto :no_key

:: 3. Stop any API already running on port 8000, so the new one can start.
for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do call :stop_pid %%P

:: 4. Python environment and packages.
call MAIN.BAT --setup
if errorlevel 1 (
    echo [ERROR] Setup failed - see the messages above.
    pause
    exit /b 1
)

echo.
echo Starting the API. Your browser will open the scoring page.
echo API key: the API_KEY value in .env
echo Keep this window open while you use it. Close it to stop.
echo.
.venv\Scripts\python app_api.py --open
pause
exit /b 0

:stop_pid
for /f "tokens=1" %%N in ('tasklist /fi "PID eq %1" /nh') do (
    if /i "%%N"=="python.exe" (
        echo Stopping an older API that was still running - process %1
        taskkill /PID %1 /F >nul
        timeout /t 2 /nobreak >nul
    ) else (
        echo [ERROR] Port 8000 is in use by %%N - process %1 - not by this API.
        echo         Close that program, then start app_api.bat again.
        pause
        exit
    )
)
exit /b 0

:old_files
echo [ERROR] app_api.py in this folder is an old version.
echo         Extract the latest synpuf-update zip into %CD%, replacing files,
echo         then start app_api.bat again.
pause
exit /b 1

:no_key
echo [ERROR] No API key set. Open .env in this folder with Notepad and add a line:
echo.
echo     API_KEY=choose-a-password
echo.
echo         Save it, then start app_api.bat again.
pause
exit /b 1
