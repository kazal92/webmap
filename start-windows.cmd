@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys; sys.exit(sys.version_info < (3,12))" >nul 2>&1
if not errorlevel 1 goto use_py
python -c "import sys; sys.exit(sys.version_info < (3,12))" >nul 2>&1
if not errorlevel 1 goto use_python
echo Python 3.12 or newer is required. Install it and run this file again.
pause
exit /b 1

:use_py
py -3 -B -m backend.app.windows_launcher %*
goto done

:use_python
python -B -m backend.app.windows_launcher %*

:done
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
