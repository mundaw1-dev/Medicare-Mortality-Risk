::app.bat
:: Opens the graphical front end in your browser.
:: First run: sets up the Python environment (same as MAIN.BAT stage 1).
:: Close this window to stop the front end.
@echo off
setlocal
cd /d "%~dp0"

call MAIN.BAT --setup
if errorlevel 1 (
    echo [ERROR] Setup failed - see the messages above.
    pause
    exit /b 1
)

.venv\Scripts\python -m streamlit run app.py
