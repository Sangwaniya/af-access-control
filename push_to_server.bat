@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "NO_PAUSE=0"
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"

echo ======================================================================
echo  AFS SULUR - BUILD LATEST CHANGES AND PUSH TO SERVER
echo ======================================================================
echo Repo: %CD%
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$ServerIp = if ($env:AFS_SERVER_IP) { $env:AFS_SERVER_IP } else { '192.168.137.10' };" ^
  "$WksIp = if ($env:AFS_WORKSTATION_IP) { $env:AFS_WORKSTATION_IP } else { '192.168.137.20' };" ^
  "Write-Host ('==> Checking SSH reachability to Server (' + $ServerIp + ')...') -ForegroundColor Cyan;" ^
  "$srvUp = Test-NetConnection -ComputerName $ServerIp -Port 22 -InformationLevel Quiet -WarningAction SilentlyContinue;" ^
  "if (-not $srvUp) { throw ('Cannot reach server ' + $ServerIp + ' on SSH port 22. Connect LAN cable / check IP and retry.') };" ^
  "$wksUp = Test-NetConnection -ComputerName $WksIp -Port 22 -InformationLevel Quiet -WarningAction SilentlyContinue;" ^
  "$action = if ($wksUp) { 'UpdateSoftware' } else { 'UpdateServer' };" ^
  "if (-not $wksUp) { Write-Host ('[INFO] Workstation ' + $WksIp + ' not reachable; updating Server only.') -ForegroundColor Yellow };" ^
  "& '.\laptop_control.ps1' -Action $action -ServerIp $ServerIp -WorkstationIp $WksIp;" ^
  "if ($LASTEXITCODE -ne 0) { throw ('Deploy failed with exit code ' + $LASTEXITCODE) };" ^
  "Write-Host '==> Verifying Server health & Login UI...' -ForegroundColor Cyan;" ^
  "$h = Invoke-RestMethod -Uri ('http://' + $ServerIp + ':8000/api/v1/system/health') -TimeoutSec 5;" ^
  "Write-Host ('    Health OK: station=' + $h.station_code + ' postgres=' + $h.postgres_connected + ' valkey=' + $h.valkey_connected) -ForegroundColor Green"

set "EXIT_CODE=%ERRORLEVEL%"
echo.
if not "%EXIT_CODE%"=="0" (
    echo [FAILED] Build/Push aborted with exit code %EXIT_CODE%. Fix the error above and try again.
) else (
    echo [SUCCESS] Latest build pushed and verified on server!
)

if "%NO_PAUSE%"=="0" pause
exit /b %EXIT_CODE%
