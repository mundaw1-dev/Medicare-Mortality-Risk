::BUILD.BAT
:: Builds the SynPUF data layers (sample data, Bronze, Silver, Gold, reports).
:: MAIN.BAT calls this first, then trains and scores the model.
:: Usage:  BUILD.BAT [--sample] [--unattended] [--nopause]
::   --sample      (re)generate the sample dataset before running
::   --unattended  for Task Scheduler: no pause, all output goes to
::                 data\logs\run_YYYYMMDD_HHMMSS.log, and a Slack/email alert
::                 is sent if any step fails
::   --nopause     interactive output, but don't wait for a key at the end
::                 (used when MAIN.BAT calls this script)
:: Every run is recorded in data\pipeline_runs.db; see: python run_history.py report
@echo off
setlocal
cd /d "%~dp0"

set "GEN_SAMPLE="
set "UNATTENDED="
set "NOPAUSE="
for %%A in (%*) do (
    if /i "%%~A"=="--sample" set "GEN_SAMPLE=1"
    if /i "%%~A"=="--unattended" set "UNATTENDED=1"
    if /i "%%~A"=="--nopause" set "NOPAUSE=1"
)

if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat

:: Unbuffered UTF-8 output keeps the log in order and avoids encoding crashes
:: when output is redirected to a file.
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"

:: Run start time (YYYYMMDD_HHMMSS), used for the log name and run history.
set "TS="
for /f "usebackq delims=" %%T in (`python -c "import datetime as d; print(d.datetime.now().strftime('%%Y%%m%%d_%%H%%M%%S'))"`) do set "TS=%%T"
if not defined TS set "TS=unknown_time"
set "STEP=0/6 Starting"
set "LOG_ARG="

if defined UNATTENDED goto :unattended

:: ---- Interactive run -------------------------------------------------------
call :pipeline
set "RC=%ERRORLEVEL%"
call :record_run
call :cleanup
if not defined NOPAUSE pause
exit /b %RC%

:: ---- Unattended run (Task Scheduler) ----------------------------------------
:unattended
if not exist data\logs mkdir data\logs
set "LOG=data\logs\run_%TS%.log"
set "LOG_ARG=--log %LOG%"

call :pipeline > "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
call :record_run >> "%LOG%" 2>&1
if not "%RC%"=="0" (
    python notify_failure.py "%LOG%" > "data\logs\run_%TS%_notify.log" 2>&1
)
call :cleanup >> "%LOG%" 2>&1
exit /b %RC%

:: ---- Pipeline steps ---------------------------------------------------------
:pipeline
echo ========================================================
echo Running Complete Medallion Data Engineering Pipeline
echo Started: %date% %time%
echo ========================================================

:: Sample data: only when asked, or when data\ has no source files yet,
:: so a real dataset in data\ is never mixed with generated sample rows.
echo.
python -c "import sys, ingest_bronze; sys.exit(0 if ingest_bronze.find_all_sources() else 1)" >nul 2>&1 || set "GEN_SAMPLE=1"
if defined GEN_SAMPLE (
    set "STEP=1/6 Generating sample dataset"
    echo [1/6] Generating sample dataset...
    python generate_sample_data.py || goto :pipeline_failed
) else (
    echo [1/6] Source files found in data\ or its subfolders - skipping sample generation.
)

echo.
set "STEP=2/6 Building Bronze Layer"
echo [2/6] Building Bronze Layer...
python ingest_bronze.py || goto :pipeline_failed

echo.
set "STEP=3/6 Building Silver Layer"
echo [3/6] Building Silver Layer...
python build_silver.py || goto :pipeline_failed

echo.
set "STEP=4/6 Exporting Quarantine Metrics"
echo [4/6] Exporting Quarantine Metrics...
python export_quarantine_metrics.py || goto :pipeline_failed

echo.
set "STEP=5/6 Building Gold Layer"
echo [5/6] Building Gold Layer...
python build_gold.py || goto :pipeline_failed

echo.
set "STEP=6/6 Generating Pipeline Audit Report"
echo [6/6] Generating Pipeline Audit Report...
python report_audit.py || goto :pipeline_failed

echo.
echo ========================================================
echo Pipeline completed successfully. Finished: %date% %time%
echo ========================================================
exit /b 0

:pipeline_failed
echo.
echo ========================================================
echo PIPELINE FAILED - see the error above. Later steps were skipped.
echo Finished: %date% %time%
echo ========================================================
exit /b 1

:: ---- Run history: one row per run in data\pipeline_runs.db (never fails the run)
:record_run
python run_history.py record --started %TS% --exit-code %RC% --step "%STEP%" %LOG_ARG% || echo [WARNING] Could not record run history.
exit /b 0

:: ---- Housekeeping: delete logs older than 30 days (never fails the run) ------
:cleanup
python cleanup_logs.py || echo [WARNING] Log cleanup failed.
exit /b 0
