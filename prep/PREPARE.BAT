@echo off
setlocal
rem ============================================================================
rem  prep\PREPARE.BAT [1000 ^| 100000]      (default 1000)
rem  Turns a SynPUF OMOP download into the folder the pipeline reads:
rem    data_SIZE\2008-2010                    the download as it came (put it here)
rem    data_SIZE\2023-2025                    1. dates moved forward 15 years
rem    data_SIZE\2023-2025_omop54             2. upgraded to OMOP CDM v5.4
rem    data_SIZE\2023-2025_omop54_remapped    3. current vocabulary  <- SOURCE_DIR
rem  Step 3 needs an Athena vocabulary download (https://athena.ohdsi.org),
rem  unzipped as data_SIZE\vocabulary_download_v5_* or data_1000\vocabulary_download_v5_*.
rem  Inputs are never changed. See prep\README.md.
rem ============================================================================
cd /d "%~dp0.."

set "SIZE=%~1"
if "%SIZE%"=="" set "SIZE=1000"
set "D=data_%SIZE%"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

if not exist "%D%\2008-2010" (
  echo Put the downloaded SynPUF files in %D%\2008-2010 first.
  goto :fail
)
set "VOCAB="
for /d %%V in ("%D%\vocabulary_download_v5_*" "data_1000\vocabulary_download_v5_*") do (
  if not defined VOCAB if exist "%%~V\CONCEPT.csv" set "VOCAB=%%~V"
)
if not defined VOCAB (
  echo No Athena vocabulary found. Download one from https://athena.ohdsi.org and
  echo unzip it into %D% ^(a folder named vocabulary_download_v5_...^).
  goto :fail
)
"%PY%" -c "import duckdb" 2>nul || ( echo Installing duckdb... & "%PY%" -m pip install duckdb || goto :fail )

echo.
echo === 1/3 Move dates forward 15 years: %D%\2023-2025 ===
"%PY%" prep\roll_dates.py "%D%\2008-2010" "%D%\2023-2025" 15 || goto :fail
echo.
echo === 2/3 Upgrade to OMOP CDM v5.4: %D%\2023-2025_omop54 ===
"%PY%" prep\upgrade_to_cdm54.py "%D%\2023-2025" "%D%\2023-2025_omop54" || goto :fail
echo.
echo === 3/3 Remap to the current vocabulary (several minutes): %D%\2023-2025_omop54_remapped ===
"%PY%" prep\remap_vocab.py "%D%\2023-2025_omop54\omop_cdm54.duckdb" "%VOCAB%" "%D%\2023-2025_omop54_remapped" || goto :fail

echo.
if "%SIZE%"=="1000" (
  echo Done. This is the default data folder, so no setting is needed: run Update in the app.
) else (
  echo Done. To use it, add this line to .env, then run Update in the app:
  echo   SOURCE_DIR=%CD%\%D%\2023-2025_omop54_remapped
)
pause
exit /b 0

:fail
echo.
echo Stopped.
pause
exit /b 1
