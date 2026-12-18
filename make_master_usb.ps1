param(
    [Parameter(Mandatory=$true)]
    [string]$UsbPath,          # Example: "E:\AFS_USB" or ".\dist\usb_preview"
    [string]$Version = "1.0.0",
    [string]$ReleaseNotes = "AFS Sulur v1.0.0 field deployment bundle",
    [switch]$SkipUiBuild
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path $UsbPath | Out-Null
New-Item -ItemType Directory -Force -Path ".\dist" | Out-Null

function Write-LinuxFileFromSource([string]$SourcePath, [string]$DestPath) {
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $Content = [System.IO.File]::ReadAllText($SourcePath, $Utf8NoBom)
    [System.IO.File]::WriteAllText($DestPath, $Content.Replace("`r`n", "`n"), $Utf8NoBom)
}

function Write-LinuxText([string]$DestPath, [string]$Content) {
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($DestPath, $Content.Replace("`r`n", "`n"), $Utf8NoBom)
}

if (-not $SkipUiBuild) {
    Write-Host "==> [1/5] Typechecking & building offline React UI (ui_dist)..." -ForegroundColor Cyan
    npm.cmd --prefix apps/web_console run typecheck
    if ($LASTEXITCODE -ne 0) { throw "Frontend typecheck failed" }
    npm.cmd --prefix apps/web_console run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
} else {
    Write-Host "==> [1/5] Skipping UI rebuild (-SkipUiBuild)..." -ForegroundColor Yellow
}

Write-Host "==> [2/5] Packaging software bundle (afs-bundle.tar.gz) & Ed25519 signing keys..." -ForegroundColor Cyan
$TarPath = Join-Path $UsbPath "afs-bundle.tar.gz"
if (Test-Path $TarPath) { Remove-Item $TarPath -Force }
tar.exe -czf $TarPath `
    --exclude=".venv" --exclude="node_modules" --exclude=".git" `
    --exclude="__pycache__" --exclude="*.db" --exclude="*.db-wal" --exclude="*.db-shm" --exclude="*.log" --exclude="dist" `
    --exclude=".pytest_cache" --exclude=".mypy_cache" --exclude=".ruff_cache" `
    --exclude="infra/android/afs_breathcapsule/build" `
    --exclude="apps/anpr/keys" --exclude="apps/anpr/data" --exclude="apps/anpr/dev-data" `
    --exclude="apps/anpr/models_cache" --exclude="apps/anpr/samples" --exclude="apps/anpr/logs" `
    --exclude="apps/anpr/coverage" --exclude="apps/anpr/ui/dist" --exclude="apps/anpr/.github" `
    apps packages alembic alembic.ini pyproject.toml infra simulators
if ($LASTEXITCODE -ne 0) { throw "tar bundle creation failed" }

$KeyFile = ".\dist\release_ed25519_keypair.DO_NOT_SHARE.json"
if (-not (Test-Path $KeyFile)) {
    .\.venv\Scripts\python.exe -c "import json; from core_server.security.release_signer import generate_ed25519_keypair; priv, pub = generate_ed25519_keypair(); open(r'$KeyFile','w',encoding='utf-8').write(json.dumps({'private_key_b64': priv, 'public_key_b64': pub}, indent=2))"
    if ($LASTEXITCODE -ne 0) { throw "Ed25519 key generation failed" }
}
$KeyObj = Get-Content $KeyFile -Raw | ConvertFrom-Json
Write-LinuxText (Join-Path $UsbPath "release_pubkey.txt") ($KeyObj.public_key_b64.Trim() + "`n")

Write-Host "==> [3/5] Building Ed25519-signed .afspkg release bundle..." -ForegroundColor Cyan
$StageDir = ".\dist\afspkg_stage"
$TempPrivKey = ".\dist\tmp_ed25519_priv.b64"
if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
try {
    tar.exe -xzf $TarPath -C $StageDir
    if ($LASTEXITCODE -ne 0) { throw "Failed extracting tar stage for .afspkg" }
    Write-LinuxText $TempPrivKey $KeyObj.private_key_b64.Trim()

    $AlembicHead = (.\.venv\Scripts\python.exe -c "from alembic.config import Config; from alembic.script import ScriptDirectory; print(ScriptDirectory.from_config(Config('alembic.ini')).get_current_head())").Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($AlembicHead)) {
        throw "Failed to detect Alembic head revision"
    }

    .\.venv\Scripts\python.exe -m infra.usb_updater.build_afspkg_cli build `
        --source-dir $StageDir `
        --output (Join-Path $UsbPath "afs-sulur-$Version.afspkg") `
        --version $Version `
        --private-key-file $TempPrivKey `
        --alembic-head $AlembicHead `
        --notes $ReleaseNotes
    if ($LASTEXITCODE -ne 0) { throw "build_afspkg_cli failed" }
} finally {
    if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
    if (Test-Path $TempPrivKey) { Remove-Item $TempPrivKey -Force }
}

Write-Host "==> [4/5] Building standalone Gate CPU ANPR transfer bundle (anpr-gate-cpu-bundle.tar.gz)..." -ForegroundColor Cyan
$ResolvedUsbPath = [System.IO.Path]::GetFullPath($UsbPath)
& ".\apps\anpr\build_gate_bundle.ps1" -OutDir $ResolvedUsbPath
if ($LASTEXITCODE -ne 0) { throw "ANPR Gate CPU bundle creation failed" }

Write-Host "==> [5/5] Writing LF-formatted setup_server.sh, setup_workstation.sh, update_software.sh & afs-set-ip.sh..." -ForegroundColor Cyan
Write-LinuxFileFromSource ".\infra\deploy\setup_server.sh" (Join-Path $UsbPath "setup_server.sh")
Write-LinuxFileFromSource ".\infra\deploy\setup_workstation.sh" (Join-Path $UsbPath "setup_workstation.sh")
Write-LinuxFileFromSource ".\infra\deploy\update_software.sh" (Join-Path $UsbPath "update_software.sh")
Write-LinuxFileFromSource ".\infra\deploy\afs-set-ip.sh" (Join-Path $UsbPath "afs-set-ip.sh")

if (Test-Path ".\dist\station-profiles") {
    $UsbProfiles = Join-Path $UsbPath "station-profiles"
    New-Item -ItemType Directory -Force -Path $UsbProfiles | Out-Null
    Get-ChildItem ".\dist\station-profiles\*.env" | ForEach-Object {
        Write-LinuxFileFromSource $_.FullName (Join-Path $UsbProfiles $_.Name)
    }
}

Write-Host ""
Write-Host "====================================================================" -ForegroundColor Green
Write-Host " MASTER SETUP USB READY AT: $UsbPath" -ForegroundColor Green
Get-ChildItem $UsbPath | Select-Object Name, Length | Format-Table -AutoSize
Write-Host "====================================================================" -ForegroundColor Green
