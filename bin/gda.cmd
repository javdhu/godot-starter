@echo off
rem gda: agent tooling for Godot. Windows twin of bin/gda; a copy or shim in ~/.local/bin works.
setlocal
set "here=%~dp0.."
set "py=%here%\tools\gda\.venv\Scripts\python.exe"
if not exist "%py%" set "py=python"
set "PYTHONPATH=%here%\tools\gda;%PYTHONPATH%"
"%py%" -m gda.cli %*
