@echo off
REM ======================================================================
REM  run_server.bat -- double-click to start the chat server on Windows.
REM  Finds Python in this order:
REM    1. "python"  (python.org install with "Add to PATH")
REM    2. "py"      (python.org launcher)
REM    3. Anaconda / Miniconda (the Python that usually comes with Spyder)
REM ======================================================================
cd /d "%~dp0"

REM "python --version" (not "where python"): Windows has a fake python.exe
REM that only opens the Microsoft Store, and it fails this test.
python --version >NUL 2>NUL
if not errorlevel 1 goto run_python
py -3 --version >NUL 2>NUL
if not errorlevel 1 goto run_py

set "CONDA="
if exist "%USERPROFILE%\anaconda3\Scripts\activate.bat" set "CONDA=%USERPROFILE%\anaconda3"
if not defined CONDA if exist "%USERPROFILE%\miniconda3\Scripts\activate.bat" set "CONDA=%USERPROFILE%\miniconda3"
if not defined CONDA if exist "%ProgramData%\anaconda3\Scripts\activate.bat" set "CONDA=%ProgramData%\anaconda3"
if not defined CONDA if exist "%ProgramData%\miniconda3\Scripts\activate.bat" set "CONDA=%ProgramData%\miniconda3"
if not defined CONDA if exist "%LOCALAPPDATA%\anaconda3\Scripts\activate.bat" set "CONDA=%LOCALAPPDATA%\anaconda3"
if defined CONDA goto run_conda

echo.
echo  Python was not found on this computer.
echo   - Install it from https://www.python.org/downloads/
echo     (tick "Add python.exe to PATH" on the first installer screen), or
echo   - if you use Anaconda / Spyder: open "Anaconda Prompt" from the Start
echo     menu, go to this folder and type:   python -m server.main
echo.
goto end

:run_python
python -m server.main
goto end

:run_py
py -3 -m server.main
goto end

:run_conda
echo Using Anaconda Python from "%CONDA%"
REM Activating sets PATH so Anaconda's DLLs (e.g. for sqlite3) are found.
call "%CONDA%\Scripts\activate.bat" "%CONDA%"
python -m server.main
goto end

:end
pause
