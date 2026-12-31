@echo off
set "PYW=%~dp0..\华利弗的小黑屋\runtime\python\pythonw.exe"
if not exist "%PYW%" set "PYW=G:\华利弗的小黑屋\runtime\python\pythonw.exe"
start "" "%PYW%" "%~dp0run_garden.py"