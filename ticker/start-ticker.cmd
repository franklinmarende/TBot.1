@echo off
rem Opens the read-only Ticker dashboard at http://127.0.0.1:8766 (Ctrl+C in this window stops it).
start "" http://127.0.0.1:8766
python -X utf8 "%~dp0ticker_web.py" --port 8766
