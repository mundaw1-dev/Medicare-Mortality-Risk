
::PYTESTS.BAT
:: Runs the test suite with coverage (settings in pyproject.toml).
:: Output is shown and also saved to tests.txt. Extra arguments go to pytest,
:: e.g.  PYTESTS.BAT test_silver.py
@echo off
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\activate.bat (
    echo [ERROR] .venv not found. Create it with: python -m venv .venv
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat

python -m pip install -q -r requirements.txt pytest-cov
if errorlevel 1 (
    echo [ERROR] Dependency install failed.
    pause
    exit /b 1
)

echo Running pytest suite with coverage...
python -m pytest -v %* > tests.txt 2>&1
set "RC=%ERRORLEVEL%"
type tests.txt

echo.
if "%RC%"=="0" (echo TESTS PASSED) else (echo TESTS FAILED - exit code %RC%)
pause
exit /b %RC%


