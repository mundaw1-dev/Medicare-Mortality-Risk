
@echo off
:: Bundles the project's source and config files into combined.txt for review.
setlocal
cd /d "%~dp0"

set "OUTPUT=combined.txt"
if exist "%OUTPUT%" del "%OUTPUT%"

for %%F in (*.py *.md *.bat *.toml *.cfg .flake8 requirements.txt *.yml *.yaml *.xml .gitignore .env.example) do (
    if exist "%%F" (
        echo ###### %%F ######>> "%OUTPUT%"
        echo.>> "%OUTPUT%"
        type "%%F">> "%OUTPUT%"
        echo.>> "%OUTPUT%"
        echo.>> "%OUTPUT%"
    )
)

echo Combined project files into "%OUTPUT%"
pause


