@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 goto tryexe
echo ============================================================================
echo  TEST MODE (keyboard emulation): keys are sent to the ACTIVE window.
echo  Open Notepad first, then press buttons on the gamepad. Ctrl+Alt+Q = exit.
echo ============================================================================
echo.
python -u "%~dp0driver.py" --keyboard --test-emit %*
goto done
:tryexe
for %%F in ("%~dp0*.exe") do "%%~fF" --keyboard --test-emit %*
:done
if errorlevel 1 pause
