@echo off
setlocal
cd /d "%~dp0"
set "PAIR_ARGS="
if exist "tailcat\retrohub_tailcat.dll" set "PAIR_ARGS=--pair"
if exist ".venv\Scripts\python.exe" goto venv
set "QWEN_PYTHON=%USERPROFILE%\miniconda3\envs\qwen3tts\python.exe"
if exist "%QWEN_PYTHON%" goto qwen
python app.py %PAIR_ARGS% --open %*
exit /b %errorlevel%
:qwen
"%QWEN_PYTHON%" app.py %PAIR_ARGS% --open %*
exit /b %errorlevel%
:venv
".venv\Scripts\python.exe" app.py %PAIR_ARGS% --open %*
exit /b %errorlevel%
