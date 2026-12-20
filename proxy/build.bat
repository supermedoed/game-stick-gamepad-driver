@echo off
setlocal
cd /d "%~dp0"
set "GCC=gcc"
where gcc >nul 2>nul
if errorlevel 1 (
  if exist "C:\Program Files\CodeBlocks\MinGW\bin\gcc.exe" (
    set "PATH=C:\Program Files\CodeBlocks\MinGW\bin;%PATH%"
    set "GCC=C:\Program Files\CodeBlocks\MinGW\bin\gcc.exe"
  ) else (
    echo gcc not found. Install MinGW-w64 and add it to PATH.
    exit /b 1
  )
)
"%GCC%" -shared -O2 -Wall -Wextra -static-libgcc -o xinput1_3.dll xinput_proxy.c xinput_proxy.def
if errorlevel 1 exit /b 1
copy /y xinput1_3.dll ..\xinput1_3.dll >nul
echo Built: %~dp0xinput1_3.dll
