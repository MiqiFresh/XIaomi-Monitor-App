@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw app.py & exit /b)
where pyw >nul 2>nul && (start "" pyw app.py & exit /b)
for %%P in ("%USERPROFILE%\anaconda3" "%USERPROFILE%\miniconda3" "%LOCALAPPDATA%\anaconda3" "%LOCALAPPDATA%\miniconda3" "%ProgramData%\anaconda3" "%ProgramData%\miniconda3") do if exist "%%~P\pythonw.exe" (start "" "%%~P\pythonw.exe" app.py & exit /b)
echo Python was not found. Install it from python.org and tick "Add to PATH".
pause
