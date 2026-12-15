@echo off
cd /d "%~dp0"
set PYTHONUTF8=1
set WHISPER_DEVICE=cpu
set WHISPER_COMPUTE_TYPE=int8
set WHISPER_MODEL=data/fa
set TRANSCRIBE_ENGINE=whisper
set TRANSCRIPT_CLEANUP=true
set CLEANUP_PROVIDER=gemini
set DIARIZATION_ENABLED=true
set DIARIZATION_MODEL=sherpa
set MATTERMOST_AUTO_POST=false
set LLM_MODEL=
set HF_HUB_OFFLINE=1
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8765
if errorlevel 1 pause
