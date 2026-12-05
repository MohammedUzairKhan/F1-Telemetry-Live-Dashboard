@echo off
rem Builds "dist\F1 Monitor.exe": F1 Monitor as one file you can double-click.
rem Needs Python on this PC; installs PyInstaller (and pywebview, for a native window) first.
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py
%PY% -m pip install --upgrade pyinstaller || goto :failed
rem pywebview is optional: without it the app opens an Edge app window instead.
%PY% -m pip install --upgrade pywebview || echo pywebview did not install; the app will use an Edge window.
%PY% -m PyInstaller --noconfirm --clean --onefile --windowed --name "F1 Monitor" app.py || goto :failed
echo.
echo Built: %~dp0dist\F1 Monitor.exe
echo Sessions are saved in a sessions folder next to the .exe.
pause
exit /b 0
:failed
echo Build failed.
pause
exit /b 1
