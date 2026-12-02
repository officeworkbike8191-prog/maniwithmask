@echo off
setlocal
cd /d "%~dp0"
set "tripPython="
for /d %%D in ("%ProgramFiles%\WindowsApps\OpenAI.CodexPrimaryRuntime.*") do if exist "%%~fD\dependencies\python\python.exe" set "tripPython=%%~fD\dependencies\python\python.exe"
if not defined tripPython for /f "delims=" %%P in ('where python 2^>nul') do if not defined tripPython set "tripPython=%%P"
if not defined tripPython (
  echo Install Python 3.12 and reopen this launcher.
  pause
  exit /b 1
)
set "PYTHONPATH=%TEMP%\swamy-streamlit-runtime"
if not exist "%PYTHONPATH%\streamlit\__init__.py" (
  "%tripPython%" -m pip --isolated install --index-url https://pypi.org/simple --target "%PYTHONPATH%" -r requirements.txt
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
"%tripPython%" -m streamlit run app.py --server.address 127.0.0.1 --server.port 8513 --browser.serverAddress localhost --browser.gatherUsageStats false --server.fileWatcherType none
if errorlevel 1 pause
