@echo off
setlocal
set "CCSU_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%CCSU_PYTHON%" set "CCSU_PYTHON=%~dp0..\inext-extractor\.venv\Scripts\python.exe"
if not exist "%CCSU_PYTHON%" (
  set "CCSU_PYTHON=python"
)
pushd "%~dp0"
"%CCSU_PYTHON%" -m ccsu_pipeline %*
set "CCSU_RESULT=%errorlevel%"
popd
exit /b %CCSU_RESULT%
