@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
where py >nul 2>nul
if errorlevel 1 goto python
py -3 -m venv .venv
if not errorlevel 1 goto install
:python
python -m venv .venv
if errorlevel 1 goto fail
:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -c "from engine import tool; print('FFmpeg:',tool('ffmpeg')); print('FFprobe:',tool('ffprobe'))"
if errorlevel 1 (
  echo Install FFmpeg or copy ffmpeg.exe and ffprobe.exe to the bin folder.
  echo Optional install: winget install --id Gyan.FFmpeg -e
  echo Then open a new terminal before running RUN.bat.
  exit /b 1
)
echo Setup complete. Run RUN.bat.
exit /b 0
:fail
echo Setup failed. Install standard Windows Python 3.12 or later and retry.
exit /b 1
