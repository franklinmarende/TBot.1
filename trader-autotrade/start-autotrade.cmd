@echo off
rem Runs the autopilot for one US session (Task Scheduler: weekdays 16:15 Nairobi).
cd /d "%USERPROFILE%\day-trader-skill\trading"
if not exist trader\state mkdir trader\state
python "%USERPROFILE%\day-trader-skill\trader-autotrade\autotrade.py" run --loop >> trader\state\task.out 2>&1
