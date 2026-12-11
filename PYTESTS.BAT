::PYTESTS.BAT
:: Runs the test suite with coverage (settings in pyproject.toml).
:: Results appear as each test finishes and are also saved to tests.txt.
:: Extra arguments go to pytest, e.g.  PYTESTS.BAT tests\test_silver.py
:: Packages are reinstalled only when requirements.txt has changed since the
:: last run. To force a reinstall, delete .venv\requirements.installed
@echo off
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\activate.bat (
    echo [ERROR] .venv not found. Create it with: python -m venv .venv
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat

fc /b requirements.txt .venv\requirements.installed >nul 2>&1
if errorlevel 1 (
    echo requirements.txt has changed - installing packages...
    python -m pip install -q -r requirements.txt pytest-cov
    if errorlevel 1 (
        echo [ERROR] Dependency install failed.
        pause
        exit /b 1
    )
    copy /y requirements.txt .venv\requirements.installed >nul
)

echo Running pytest suite with coverage...
python run_tests.py %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (echo TESTS PASSED) else (echo TESTS FAILED - exit code %RC%)
pause
exit /b %RC%
