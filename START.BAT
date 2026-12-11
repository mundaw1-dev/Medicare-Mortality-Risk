::START.BAT
:: Double-click this. It sets everything up the first time, then opens
:: Medicare Patient Mortality Risk in your browser.
:: Keep this window open while you use the app; close it to stop.
@echo off
setlocal
cd /d "%~dp0"
title Medicare Patient Mortality Risk

:: Python environment and packages (fast after the first time).
call MAIN.BAT --setup
if errorlevel 1 (
    echo.
    echo [ERROR] Setup failed - see the messages above.
    pause
    exit /b 1
)

echo.
echo Opening Medicare Patient Mortality Risk in your browser...
echo Keep this window open while you use it. Close it to stop.
echo.
.venv\Scripts\python -m streamlit run app.py ^
    --theme.base dark ^
    --theme.primaryColor "#6366f1" ^
    --theme.backgroundColor "#020617" ^
    --theme.secondaryBackgroundColor "#0f172a" ^
    --theme.textColor "#f1f5f9" ^
    --browser.gatherUsageStats false ^
    --client.toolbarMode minimal
pause
