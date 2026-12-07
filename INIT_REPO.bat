@echo off
setlocal
cd /d "%~dp0"
if exist .git (
  echo Repository already initialized.
  exit /b 0
)
git init -b main
if errorlevel 1 exit /b 1
git add -A
if errorlevel 1 exit /b 1
git commit -m "Initial Discord Cut editor"
exit /b %ERRORLEVEL%
