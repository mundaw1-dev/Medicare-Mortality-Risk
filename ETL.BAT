::ETL.BAT
:: Makes up a hospital EHR export (if there isn't one yet) and converts it to
:: OMOP files the pipeline can load. See etl\README.md.
::   ETL.BAT            use data_ehr_source\, make it up first if missing
::   ETL.BAT --new      make up a fresh export, then convert it
@echo off
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\activate.bat (
    echo [ERROR] .venv not found. Run START.BAT once first to set it up.
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat

if /i "%~1"=="--new" if exist data_ehr_source rmdir /s /q data_ehr_source
if not exist data_ehr_source\patients.csv (
    echo Making up a hospital EHR export in data_ehr_source\ ...
    python -m etl.generate_ehr --out data_ehr_source || goto :failed
)

echo.
echo Converting it to OMOP in data_ehr_omop\ ...
python -m etl.ehr_to_omop --source data_ehr_source --out data_ehr_omop || goto :failed

echo.
echo Done. Report: data_ehr_omop\etl_report.md   Rejected rows: data_ehr_omop\rejects.csv
echo To score these patients, add this line to .env and run an Update:
echo     SOURCE_DIR=%CD%\data_ehr_omop
echo That replaces the SynPUF data and model in data\ - see etl\README.md first.
pause
exit /b 0

:failed
echo.
echo [ERROR] The ETL stopped - see the message above. Nothing was written.
pause
exit /b 1
