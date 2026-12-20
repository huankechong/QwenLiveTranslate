@echo off
setlocal
rem ==== Qwen LiveTranslate Caption Launcher (ASCII-only for codepage safety) ====
set PY=python
set DIR=%~dp0

rem R21: key can also be pasted in the console UI (or per-engine keys for
rem separated mode). Missing env var is a hint, not a blocker.
if "%DASHSCOPE_API_KEY%"=="" (
  echo [HINT] DASHSCOPE_API_KEY not set. You can paste the key in the console,
  echo        or configure it once via system environment variables.
)

cd /d "%DIR%"
"%PY%" main.py
