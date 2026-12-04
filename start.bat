@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"

echo ============================================================
echo   Chess Analyser - Setup ^& Launcher
echo ============================================================
echo.

:: ── 1. Find Python 3.10+ ─────────────────────────────────────────────────────
set "PY_CMD="
python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"

if not defined PY_CMD (
    py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=py -3"
)

if defined PY_CMD goto :python_ok

echo Python 3.10+ was not found on this PC.
where winget >nul 2>&1
if errorlevel 1 goto :manual_python

set "INSTALL_PY="
set /p "INSTALL_PY=Install Python 3.12 automatically via winget? [Y/n]: "
if /i "%INSTALL_PY%"=="n" goto :manual_python
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
echo.
echo Python installation finished.
echo Please close this window and double-click start.bat again.
pause
exit /b 0

:manual_python
echo Please install Python 3.12 from https://www.python.org/downloads/
echo IMPORTANT: Tick "Add python.exe to PATH" during installation, then re-run start.bat.
pause
exit /b 1

:python_ok

:: ── 2. Create virtual environment & install dependencies ─────────────────────
if not exist ".venv\Scripts\python.exe" (
    echo [Setup] Creating Python virtual environment...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo Error: Failed to create virtual environment.
        pause
        exit /b 1
    )
)

set "VENV_PY=.venv\Scripts\python.exe"

"%VENV_PY%" -c "import chess, requests, duckdb, pandas, plotly, streamlit" >nul 2>&1
if errorlevel 1 (
    echo [Setup] Installing required Python packages...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Error: Failed to install packages. Check your internet connection.
        pause
        exit /b 1
    )
)

:: ── 3. Download Stockfish for Windows if missing ─────────────────────────────
call :find_stockfish
if defined SF_EXE goto :check_config

echo [Setup] Downloading Stockfish for Windows...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; " ^
  "$rel = Invoke-RestMethod -Uri 'https://api.github.com/repos/official-stockfish/Stockfish/releases/latest' -Headers @{'User-Agent'='chess-analyser'}; " ^
  "$asset = $rel.assets | Where-Object { $_.name -match 'windows.*universal.*\.zip$' } | Select-Object -First 1; " ^
  "if (-not $asset) { $asset = $rel.assets | Where-Object { $_.name -match 'windows.*avx2.*\.zip$' } | Select-Object -First 1 }; " ^
  "if (-not $asset) { $asset = $rel.assets | Where-Object { $_.name -match 'windows.*\.zip$' } | Select-Object -First 1 }; " ^
  "if (-not $asset) { throw 'No Windows Stockfish archive found in latest release.' }; " ^
  "Write-Host ('Downloading ' + $asset.name + ' ...'); " ^
  "Invoke-WebRequest -Uri $asset.browser_download_url -OutFile 'stockfish.zip'; " ^
  "Expand-Archive -Path 'stockfish.zip' -DestinationPath 'stockfish' -Force; " ^
  "Remove-Item 'stockfish.zip' -Force"

if errorlevel 1 (
    echo.
    echo Error: Could not download Stockfish automatically.
    echo You can download it manually from https://stockfishchess.org/download/
    echo and extract it into the "stockfish" folder inside this directory.
    pause
    exit /b 1
)

call :find_stockfish
if not defined SF_EXE (
    echo Error: Stockfish archive extracted, but no stockfish*.exe was found inside "stockfish\".
    pause
    exit /b 1
)
echo [Setup] Stockfish ready: %SF_EXE%

:: ── 4. Create config.py on first run ─────────────────────────────────────────
:check_config
if not exist "config.py" (
    call :prompt_username
    if errorlevel 1 exit /b 1
)

:: ── 5. Main Menu ─────────────────────────────────────────────────────────────
:menu
echo.
echo ============================================================
echo   Ready! What would you like to do?
echo ============================================================
echo   [1] Download ^& analyse new games, then open Dashboard (default)
echo   [2] Download ^& analyse this month only, then open Dashboard
echo   [3] Open Dashboard only
echo   [4] Change Chess.com username
echo   [5] Exit
echo.
set "CHOICE="
set /p "CHOICE=Choose an option [1-5] (Enter = 1): "
if not defined CHOICE set "CHOICE=1"

if "%CHOICE%"=="1" goto :run_full
if "%CHOICE%"=="2" goto :run_month
if "%CHOICE%"=="3" goto :run_dashboard
if "%CHOICE%"=="4" goto :change_user
if "%CHOICE%"=="5" exit /b 0

echo Invalid choice "%CHOICE%". Please enter 1-5.
goto :menu

:run_full
echo.
"%VENV_PY%" run.py
if errorlevel 1 (
    echo.
    echo Analysis failed. See the error message above.
    pause
    goto :menu
)
goto :run_dashboard

:run_month
for /f "delims=" %%M in ('"%VENV_PY%" -c "from datetime import datetime; print(datetime.now().strftime('%%Y-%%m'))"') do set "CUR_MONTH=%%M"
echo.
echo Running analysis for %CUR_MONTH%...
"%VENV_PY%" run.py --month "%CUR_MONTH%"
if errorlevel 1 (
    echo.
    echo Analysis failed. See the error message above.
    pause
    goto :menu
)
goto :run_dashboard

:run_dashboard
if not exist "chess_pipeline.db" (
    echo.
    echo No analysed database found yet ^(chess_pipeline.db^).
    echo Please run option [1] or [2] first to download and analyse games.
    pause
    goto :menu
)
echo.
echo Opening dashboard in your browser...
echo ^(Close this window or press Ctrl+C in it when you are done.^)
"%VENV_PY%" -m streamlit run dashboard.py
goto :menu

:change_user
call :prompt_username
goto :menu

:: ── Subroutines ──────────────────────────────────────────────────────────────
:find_stockfish
set "SF_EXE="
for /f "delims=" %%F in ('"%VENV_PY%" -c "from pathlib import Path; p=sorted(Path('stockfish').rglob('stockfish*.exe')); print(p[0].as_posix() if p else '')" 2^>nul') do set "SF_EXE=%%F"
exit /b 0

:prompt_username
set "CHESS_USER="
:ask_user_loop
set "CHESS_USER="
set /p "CHESS_USER=Enter your Chess.com username: "
if not defined CHESS_USER (
    echo Username cannot be empty.
    goto :ask_user_loop
)
"%VENV_PY%" -c "import os, sys; u = os.environ['CHESS_USER'].strip(); sys.exit(2) if not u else None; sf = os.environ['SF_EXE']; content = f'# Auto-generated by start.bat\n\nCHESS_COM_USERNAME = {u!r}\nSTOCKFISH_PATH = {sf!r}\nSTOCKFISH_DEPTH = 12\nDATA_DIR = \"data\"\nOUTPUT_DIR = \"output\"\nINCREMENTAL = True\nGAME_PAUSE_SECONDS = 0\n'; open('config.py', 'w', encoding='utf-8').write(content)"
if errorlevel 2 (
    echo Username cannot be empty.
    goto :ask_user_loop
)
if errorlevel 1 (
    echo Failed to write config.py.
    pause
    exit /b 1
)
echo Saved config.py for user "%CHESS_USER%".
exit /b 0
