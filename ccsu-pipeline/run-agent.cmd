@echo off
rem Starts the review run for the date in CCSU_DATE (set by bot.js): multi-pass run by agent_run.py.
rem Provider: Claude by default (claude CLI, CLAUDE_CODE_OAUTH_TOKEN in .env). AGENT_PROVIDER=gemini (dashboard switch) or Claude out of tokens: Gemini (GEMINI_API_KEY in .env).
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if exist ".venv\Scripts\python.exe" set "PATH=%CD%\.venv\Scripts;%PATH%"
if "%CCSU_DATE%"=="" (
  echo CCSU_DATE is not set.
  exit /b 2
)
if /i "%AGENT_PROVIDER%"=="gemini" goto run
where claude >nul 2>nul
if errorlevel 1 goto noclaude
:run
python agent_run.py --date %CCSU_DATE%
exit /b %errorlevel%

:noclaude
echo The "claude" CLI is not installed on PATH. agent_run.py will use Gemini if GEMINI_API_KEY is set in .env.
python agent_run.py --date %CCSU_DATE%
exit /b %errorlevel%
