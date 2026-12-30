@echo off
setlocal
cd /d "%~dp0"
title mini-crm
if not exist requirements.txt goto notunpacked

set "PY=py -3"
py -3 --version >nul 2>&1 || set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1 || goto nopython

if exist .venv\ready goto run
echo First start: installing packages, about a minute...
%PY% -m venv .venv || goto failed
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt || goto failed
echo ok> .venv\ready

:run
echo.
echo   Open: http://127.0.0.1:8010
echo   Close this window to stop.
echo.
start "" /min cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:8010"
.venv\Scripts\python.exe -m uvicorn app.main:app --port 8010
goto failed

:notunpacked
echo Unpack the whole zip first, then run start.bat from the unpacked folder.
goto end
:nopython
echo Python 3.10+ not found. Install it from python.org with "Add python.exe to PATH" checked.
goto end
:failed
echo.
echo Stopped. If there is an error above, copy it to Claude.
:end
pause
