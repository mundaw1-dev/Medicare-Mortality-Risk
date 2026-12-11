::DEMO.BAT
:: Demo helper: shows the pipeline catching and fixing bad data.
:: Your real data files are never changed. See demo_tool.py for details.
@echo off
setlocal
cd /d "%~dp0"
title Medicare Patient Mortality Risk - demo helper

if not exist .venv\Scripts\python.exe (
    echo Run START.BAT once first, to set things up.
    pause
    exit /b 1
)
set "PY=.venv\Scripts\python.exe"

:menu
echo.
echo ===== Demo: catching and fixing bad data =====
%PY% demo_tool.py status
echo.
echo   1  Add the demo feed - 5 new visits, 3 with bad patient IDs
echo   2  Fix the bad rows - fills in the corrections a data steward would make
echo   3  Remove the demo feed and its corrections - back to normal
echo   Q  Quit
echo.
echo After 1, 2 or 3, press Update risk scores in the app.
echo.
choice /c 123Q /n /m "Choose 1, 2, 3 or Q: "
if errorlevel 4 exit /b 0
if errorlevel 3 (
    %PY% demo_tool.py clean
    goto :menu
)
if errorlevel 2 (
    %PY% demo_tool.py fix
    if exist "data\corrections\demo_new_visits.csv" start "" notepad "data\corrections\demo_new_visits.csv"
    goto :menu
)
%PY% demo_tool.py add
goto :menu
