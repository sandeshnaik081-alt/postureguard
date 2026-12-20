@echo off
setlocal
cd /d "%~dp0"

echo Creating Desktop shortcut for PostureGuard...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$dir = (Get-Location).Path; " ^
  "$lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\PostureGuard.lnk'); " ^
  "$lnk.TargetPath = 'wscript.exe'; " ^
  "$lnk.Arguments = '\"' + $dir + '\PostureGuard.vbs\"'; " ^
  "$lnk.WorkingDirectory = $dir; " ^
  "$lnk.Description = 'PostureGuard — Edge-CV Desk Posture & Screen-Time Tracker'; " ^
  "$lnk.Save(); " ^
  "Write-Host 'Desktop shortcut created: ' $lnk.FullName"

echo.
choice /C YN /M "Also start PostureGuard automatically when Windows logs in"
if errorlevel 2 goto done

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$dir = (Get-Location).Path; " ^
  "$lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Startup') + '\PostureGuard.lnk'); " ^
  "$lnk.TargetPath = 'wscript.exe'; " ^
  "$lnk.Arguments = '\"' + $dir + '\PostureGuard.vbs\"'; " ^
  "$lnk.WorkingDirectory = $dir; " ^
  "$lnk.Description = 'PostureGuard auto-start'; " ^
  "$lnk.Save(); " ^
  "Write-Host 'Startup shortcut created: ' $lnk.FullName"

:done
echo.
pause
