@echo off
:: data_100000.bat
:: Prepares the 100,000-patient extract (dates moved to 2023-2025, OMOP CDM v5.4,
:: current vocabulary). Put the download in data_100000\2008-2010 first.
:: See prep\README.md.
call "%~dp0prep\PREPARE.BAT" 100000
