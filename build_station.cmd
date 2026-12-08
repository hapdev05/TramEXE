@echo off
rem Build ClaudeStation.exe (Tram kiem Claude) - PyInstaller onefile, console.
rem Ra: dist\ClaudeStation.exe (canh file nay).
rem Python dung de build (co pyinstaller), tim theo thu tu:
rem   1) bien moi truong STATION_PYTHON
rem   2) .venv\Scripts\python.exe canh file nay (repo rieng TramEXE: python -m venv .venv + pip install -r requirements.txt)
rem   3) backend\.venv\Scripts\python.exe o thu muc cha gan nhat (repo chinh / worktree)
rem   4) python tren PATH
rem File nay CHI ky tu ASCII + CRLF (cmd.exe hong voi chu co dau / LF).
setlocal EnableExtensions
cd /d "%~dp0"

set "PY="
if defined STATION_PYTHON set "PY=%STATION_PYTHON%"
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if defined PY goto have_py

set "DIR=%~dp0.."
for /l %%i in (1,1,6) do call :probe
if defined PY goto have_py

where python >nul 2>nul
if errorlevel 1 (
  echo [build] Khong tim thay Python. Dat STATION_PYTHON=duong\dan\python.exe hoac tao .venv canh file nay.
  exit /b 1
)
set "PY=python"

:have_py
for %%f in ("%PY%") do if not "%PY%"=="python" if not exist "%%~f" (
  echo [build] Khong thay Python: %PY%
  exit /b 1
)
echo [build] Python: %PY%
"%PY%" -m PyInstaller --version >nul 2>nul
if errorlevel 1 (
  echo [build] Python nay chua co PyInstaller. Chay: "%PY%" -m pip install -r requirements.txt
  exit /b 1
)

"%PY%" -m PyInstaller claude_station.spec --clean --noconfirm --distpath dist --workpath build
if errorlevel 1 (
  echo [build] PyInstaller loi.
  exit /b 1
)
if not exist "dist\ClaudeStation.exe" (
  echo [build] Khong thay dist\ClaudeStation.exe sau khi build.
  exit /b 1
)
"dist\ClaudeStation.exe" --version
if errorlevel 1 (
  echo [build] Exe vua build khong chay duoc --version.
  exit /b 1
)
for %%f in ("dist\ClaudeStation.exe") do echo [build] OK: %%~ff (%%~zf bytes)
exit /b 0

:probe
if defined PY goto :eof
for %%d in ("%DIR%") do set "DIR=%%~fd"
if exist "%DIR%\backend\.venv\Scripts\python.exe" set "PY=%DIR%\backend\.venv\Scripts\python.exe"
set "DIR=%DIR%\.."
goto :eof
