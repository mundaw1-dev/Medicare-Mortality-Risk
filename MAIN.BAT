::MAIN.BAT
:: One command for everything:
::   Stage 1  Setup     creates .venv if missing, and installs requirements.txt
::                      when it has changed since the last install (otherwise
::                      pip is skipped, so normal runs stay fast and offline)
::   Stage 2  Data      BUILD.BAT: sample data, Bronze, Silver, Gold, audit
::   Stage 3  Model     trains the model (Optuna + MLflow), scores all patients
::                      into Gold table patient_risk_scores
::   Stage 4  Results   prints the 10 highest-risk patients
::
:: Usage:  MAIN.BAT [--sample] [--unattended] [--reinstall] [--dashboard] [--setup]
::   --sample      regenerate the 3-row sample dataset first (testing only)
::   --unattended  for Task Scheduler: no pause; output goes to
::                 data\logs\main_*.log and data\logs\run_*.log (data build);
::                 a Slack/email alert is sent if any stage fails
::   --reinstall   run pip even if requirements.txt hasn't changed
::   --dashboard   open the Streamlit risk dashboard at the end
::   --setup       stage 1 only: create .venv and install packages (used by app.bat)
::
:: For a graphical front end, run app.bat instead.
::
:: Any failing stage stops the run, so a model is never trained or scored on
:: stale or half-built data.
@echo off
setlocal
cd /d "%~dp0"

set "GEN_SAMPLE="
set "UNATTENDED="
set "REINSTALL="
set "DASHBOARD="
set "SETUP_ONLY="
for %%A in (%*) do (
    if /i "%%~A"=="--sample" set "GEN_SAMPLE=1"
    if /i "%%~A"=="--unattended" set "UNATTENDED=1"
    if /i "%%~A"=="--reinstall" set "REINSTALL=1"
    if /i "%%~A"=="--dashboard" set "DASHBOARD=1"
    if /i "%%~A"=="--setup" set "SETUP_ONLY=1"
)
if defined UNATTENDED set "DASHBOARD="

set "BUILD_ARGS=--nopause"
if defined GEN_SAMPLE set "BUILD_ARGS=%BUILD_ARGS% --sample"
if defined UNATTENDED set "BUILD_ARGS=%BUILD_ARGS% --unattended"

set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"
set "STAMP=.venv\requirements.sha256"

:: Run timestamp without needing Python (it may not be set up yet).
set "TS="
for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"`) do set "TS=%%T"
if not defined TS set "TS=unknown_time"

if not exist data\logs mkdir data\logs
set "LOG=data\logs\main_%TS%.log"

:: ---- Stage 1: Setup -----------------------------------------------------------
echo.
echo ===== STAGE 1 of 4: Setup =====
if defined UNATTENDED (
    call :setup > "%LOG%" 2>&1
) else (
    call :setup
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto :failed
if defined SETUP_ONLY goto :setup_done

:: ---- Stage 2: Data build ------------------------------------------------------
:: BUILD.BAT does its own logging, run history and failure alerts.
echo.
echo ===== STAGE 2 of 4: Data build =====
call BUILD.BAT %BUILD_ARGS%
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo [ERROR] Data build failed - model training and scoring skipped.
    goto :finish
)

:: ---- Stage 3: Model -----------------------------------------------------------
echo.
echo ===== STAGE 3 of 4: Model training and scoring =====
if defined UNATTENDED (
    call :ml >> "%LOG%" 2>&1
) else (
    call :ml
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto :failed

:: ---- Stage 4: Results (never fails the run) ------------------------------------
echo.
echo ===== STAGE 4 of 4: Results =====
if defined UNATTENDED (
    python query_scores.py >> "%LOG%" 2>&1
) else (
    python query_scores.py
)
echo.
echo ALL STAGES COMPLETED SUCCESSFULLY.
if defined DASHBOARD (
    echo Opening the dashboard - press Ctrl+C in this window to stop it.
    streamlit run app_dashboard.py
)
goto :finish

:failed
echo [ERROR] MAIN.BAT failed - see the error above.
if defined UNATTENDED (
    python notify_failure.py "%LOG%" > "data\logs\main_%TS%_notify.log" 2>&1
)

:finish
if defined UNATTENDED exit /b %RC%
if not defined DASHBOARD pause
exit /b %RC%

:setup_done
echo Setup complete.
exit /b 0

:: ---- Setup: venv + requirements -------------------------------------------------
:: Not wrapped in setlocal, so the venv activation carries on to later stages.
:setup
echo [1/1] Setting up Python environment...
if exist ".venv\Scripts\python.exe" goto :venv_ok
echo Creating virtual environment in .venv...
python -m venv .venv
if errorlevel 1 goto :setup_no_python
:venv_ok
call .venv\Scripts\activate.bat

set "REQ_HASH="
for /f "usebackq delims=" %%H in (`python -c "import hashlib; print(hashlib.sha256(open('requirements.txt','rb').read()).hexdigest())"`) do set "REQ_HASH=%%H"
if not defined REQ_HASH goto :setup_no_requirements

set "OLD_HASH="
if exist "%STAMP%" set /p OLD_HASH=<"%STAMP%"
if defined REINSTALL set "OLD_HASH="
if "%REQ_HASH%"=="%OLD_HASH%" (
    echo Requirements unchanged since last install - skipping pip.
    exit /b 0
)

echo Installing requirements.txt - this can take a few minutes the first time...
python -m pip install --upgrade pip --quiet
python -m pip install -r requirements.txt
if errorlevel 1 goto :setup_pip_failed
> "%STAMP%" echo %REQ_HASH%
echo Requirements installed.
exit /b 0

:setup_no_python
echo [ERROR] Could not create .venv. Install Python 3.10 or newer and make sure
echo         "python" works in a Command Prompt, then run MAIN.BAT again.
exit /b 1

:setup_no_requirements
echo [ERROR] Could not read requirements.txt in %CD%.
exit /b 1

:setup_pip_failed
echo [ERROR] pip install failed - see the messages above. Nothing else was run.
echo         Check your internet connection, then run MAIN.BAT again.
exit /b 1

:: ---- Model steps ------------------------------------------------------------------
:ml
echo ========================================================
echo Model Training and Scoring
echo Started: %date% %time%
echo ========================================================

echo.
echo [1/2] Training model with Optuna and MLflow...
python train_optuna_mlflow.py || goto :ml_failed

echo.
echo [2/2] Scoring patients into Gold table patient_risk_scores...
python predict_to_db.py || goto :ml_failed

echo.
echo ========================================================
echo Training and scoring completed. Finished: %date% %time%
echo ========================================================
exit /b 0

:ml_failed
echo.
echo ========================================================
echo ML STEPS FAILED - see the error above. Later steps were skipped.
echo Finished: %date% %time%
echo ========================================================
exit /b 1
