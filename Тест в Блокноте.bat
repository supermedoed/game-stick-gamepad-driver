@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 goto tryexe
echo ============================================================================
echo  TEST MODE: keys are sent to the ACTIVE window. Open Notepad first, then
echo  press buttons on the gamepad. Ctrl+Alt+Q in the driver console = exit.
echo ============================================================================
echo.
python -u "%~dp0driver.py" --test-emit %*
goto done
:tryexe
for %%F in ("%~dp0*.exe") do "%%~fF" --test-emit %*
:done
if errorlevel 1 pause
