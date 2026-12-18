param(
    [ValidateSet("Build", "SetupServer", "SetupWorkstation", "UpdateAll", "Status", "SwitchIp")]
    [string]$Action = "Build",
    [string]$ServerUser = "afs-admin",
    [string]$ServerIp = "192.168.137.10",
    [string]$WorkstationUser = "pc2",
    [string]$WorkstationIp = "192.168.137.20",
    [ValidateSet("WKS-G2-MAIN", "WKS-G5-TECH", "WKS-PASS-SEC", "WKS-G6-WELFARE", "WKS-ADMIN-CMD")]
    [string]$WorkstationCode = "WKS-G2-MAIN",
    [string]$Gateway = "192.168.137.1",
    [string]$Dns = "192.168.137.1,8.8.8.8",
    [string]$Frt1Serial = "",
    [string]$Version = "1.0.0",
    [string]$NewIp = "",
    [string]$KeepIp = "",
    [ValidateSet("server", "workstation")]
    [string]$SwitchTarget = "workstation",
    [switch]$SkipBuild,
    [switch]$KeepCurrentIp
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path ".\dist\station-profiles" | Out-Null

function Build-StationArtifacts {
    if (-not $SkipBuild) {
        & ".\make_master_usb.ps1" -UsbPath ".\dist\usb_stage" -Version $Version
        if ($LASTEXITCODE -ne 0) { throw "Build failed" }
    } elseif (-not (Test-Path ".\dist\usb_stage\afs-bundle.tar.gz")) {
        throw "No existing bundle in .\dist\usb_stage\afs-bundle.tar.gz; omit -SkipBuild"
    }
}

function Copy-StageToRemote([string]$User, [string]$Ip) {
    ssh "$User@$Ip" "mkdir -p /tmp/afs-stage/station-profiles"
    if ($LASTEXITCODE -ne 0) { throw "SSH unreachable: $User@$Ip" }
    scp ".\dist\usb_stage\afs-bundle.tar.gz" ".\dist\usb_stage\release_pubkey.txt" ".\dist\usb_stage\setup_server.sh" ".\dist\usb_stage\setup_workstation.sh" ".\dist\usb_stage\update_software.sh" ".\dist\usb_stage\afs-set-ip.sh" "${User}@${Ip}:/tmp/afs-stage/"
    if ($LASTEXITCODE -ne 0) { throw "SCP stage copy failed to $User@$Ip" }
}

if ($Action -eq "Build") {
    Build-StationArtifacts
    exit 0
}

if ($Action -eq "Status") {
    Write-Host "--- SERVER ($ServerUser@$ServerIp) ---" -ForegroundColor Cyan
    ssh "$ServerUser@$ServerIp" "ip -4 -br addr; echo '---'; systemctl is-active afs-core caddy cockpit.socket chrony docker; echo '---'; curl -sS http://127.0.0.1:8000/api/v1/system/health; echo ''"
    Write-Host "--- WORKSTATION ($WorkstationUser@$WorkstationIp) ---" -ForegroundColor Cyan
    ssh "$WorkstationUser@$WorkstationIp" "ip -4 -br addr; echo '---'; systemctl is-active afs-edge-agent caddy cockpit.socket chrony cups; echo '---'; curl -sS http://127.0.0.1:8085/api/v1/edge/status; echo ''; adb devices -l 2>/dev/null || true; lpstat -p 2>/dev/null || true; scanimage -L 2>/dev/null || true"
    exit 0
}

if ($Action -eq "SwitchIp") {
    if ([string]::IsNullOrWhiteSpace($NewIp)) { throw "Pass -NewIp e.g. '10.43.10.21/24'" }
    $GwArg = if ([string]::IsNullOrWhiteSpace($Gateway)) { "none" } else { $Gateway }
    $DnsArg = if ([string]::IsNullOrWhiteSpace($Dns)) { "none" } else { $Dns }
    if ($SwitchTarget -eq "server") {
        $KeepArg = if ([string]::IsNullOrWhiteSpace($KeepIp)) { "" } else { "--keep-ip $KeepIp" }
        ssh -t "$ServerUser@$ServerIp" "sudo afs-set-ip server --ip $NewIp --gateway $GwArg --dns $DnsArg $KeepArg"
    } else {
        ssh -t "$WorkstationUser@$WorkstationIp" "sudo afs-set-ip workstation --ip $NewIp --server-ip $ServerIp --gateway $GwArg --dns $DnsArg"
    }
    exit 0
}

Build-StationArtifacts

if ($Action -eq "SetupServer") {
    Write-Host "==> Deploying & Provisioning Central Server ($ServerUser@$ServerIp)..." -ForegroundColor Cyan
    Copy-StageToRemote $ServerUser $ServerIp
    $FrtArg = if ([string]::IsNullOrWhiteSpace($Frt1Serial)) { "" } else { "--frt1-serial $Frt1Serial" }
    $Prefix = ($ServerIp -split '\.')[0..2] -join '.'
    $GwArg = if ([string]::IsNullOrWhiteSpace($Gateway)) { "" } else { "--gateway $Gateway" }
    $DnsArg = if ([string]::IsNullOrWhiteSpace($Dns)) { "" } else { "--dns $Dns" }
    ssh -t "$ServerUser@$ServerIp" "chmod +x /tmp/afs-stage/*.sh && sudo bash /tmp/afs-stage/setup_server.sh --server-ip $ServerIp --wks-prefix $Prefix --first-wks-ip $WorkstationIp $GwArg $DnsArg $FrtArg"
    if ($LASTEXITCODE -ne 0) { throw "Server setup failed" }

    Write-Host "==> Pulling generated workstation profiles to .\dist\station-profiles\..." -ForegroundColor Cyan
    scp "${ServerUser}@${ServerIp}:/tmp/afs-stage/station-profiles/*.env" ".\dist\station-profiles\"
    if ($LASTEXITCODE -ne 0) { throw "Failed pulling station-profiles from server" }
    Write-Host "Server ready and profiles cached in .\dist\station-profiles\" -ForegroundColor Green
    exit 0
}

if ($Action -eq "SetupWorkstation") {
    $ProfilePath = ".\dist\station-profiles\${WorkstationCode}.env"
    if (-not (Test-Path $ProfilePath)) {
        Write-Host "==> Profile $ProfilePath not cached locally; fetching from Server ($ServerUser@$ServerIp)..." -ForegroundColor Yellow
        scp "${ServerUser}@${ServerIp}:/tmp/afs-stage/station-profiles/${WorkstationCode}.env" $ProfilePath
        if ($LASTEXITCODE -ne 0) {
            throw "Could not find $ProfilePath locally or on server. Run -Action SetupServer first."
        }
    }
    Write-Host "==> Deploying $WorkstationCode to $WorkstationUser@$WorkstationIp..." -ForegroundColor Cyan
    Copy-StageToRemote $WorkstationUser $WorkstationIp
    scp $ProfilePath "${WorkstationUser}@${WorkstationIp}:/tmp/afs-stage/station-profiles/${WorkstationCode}.env"
    if ($LASTEXITCODE -ne 0) { throw "Failed copying workstation profile" }

    $IpFlags = if ($KeepCurrentIp) { "--keep-current-ip" } else { "--ip ${WorkstationIp}/24" }
    $GwArg = if ([string]::IsNullOrWhiteSpace($Gateway)) { "" } else { "--gateway $Gateway" }
    $DnsArg = if ([string]::IsNullOrWhiteSpace($Dns)) { "" } else { "--dns $Dns" }
    ssh -t "$WorkstationUser@$WorkstationIp" "chmod +x /tmp/afs-stage/*.sh && sudo bash /tmp/afs-stage/setup_workstation.sh --role $WorkstationCode $IpFlags --server-ip $ServerIp $GwArg $DnsArg --user $WorkstationUser --non-interactive"
    if ($LASTEXITCODE -ne 0) { throw "Workstation setup failed on $WorkstationIp" }
    Write-Host "Workstation $WorkstationCode ($WorkstationIp) ready!" -ForegroundColor Green
    exit 0
}

if ($Action -eq "UpdateAll") {
    Write-Host "==> Updating Server ($ServerUser@$ServerIp)..." -ForegroundColor Cyan
    Copy-StageToRemote $ServerUser $ServerIp
    ssh -t "$ServerUser@$ServerIp" "sudo bash /tmp/afs-stage/update_software.sh"
    if ($LASTEXITCODE -ne 0) { throw "Server update failed" }

    Write-Host "==> Updating Workstation ($WorkstationUser@$WorkstationIp)..." -ForegroundColor Cyan
    Copy-StageToRemote $WorkstationUser $WorkstationIp
    ssh -t "$WorkstationUser@$WorkstationIp" "sudo bash /tmp/afs-stage/update_software.sh"
    if ($LASTEXITCODE -ne 0) { throw "Workstation update failed" }
    exit 0
}
