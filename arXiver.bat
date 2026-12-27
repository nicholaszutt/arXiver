@echo off
rem Windows launcher for arXiver: double-click it.  With no arguments it
rem shows the menu; any arguments are passed on.
setlocal
cd /d "%~dp0"

set "UV=uv"
where uv >nul 2>nul
if not errorlevel 1 goto run
set "UV=%USERPROFILE%\.local\bin\uv.exe"
if exist "%UV%" goto run

echo.
echo arXiver needs a small free tool called uv, which is not installed yet.
echo.
echo   1. Press the Windows key, type  cmd  and press Enter.
echo   2. Type this line and press Enter:
echo.
echo          winget install --id=astral-sh.uv -e
echo.
echo   3. Close that window, then double-click arXiver.bat again.
echo.
echo If step 2 is refused, README.md gives a second way to install uv.
echo.
pause
exit /b 1

:run
"%UV%" run --script "%~dp0arxiver.py" %*
if "%~1"=="" pause
