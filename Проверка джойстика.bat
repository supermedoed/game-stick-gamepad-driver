@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 goto tryexe
python -u "%~dp0driver.py" --check %*
goto done
:tryexe
for %%F in ("%~dp0*.exe") do "%%~fF" --check %*
:done
if errorlevel 1 pause
