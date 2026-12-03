@echo off
setlocal
cd /d "%~dp0"
if exist ".venv-layout\Scripts\python.exe" (
    ".venv-layout\Scripts\python.exe" -m ccsu_pipeline %*
) else (
    python -m ccsu_pipeline %*
)
