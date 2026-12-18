param(
    [string]$OutDir = "..\..\dist",
    [switch]$IncludeModels
)

$ErrorActionPreference = "Stop"
$AnprRoot = $PSScriptRoot
Push-Location $AnprRoot
$ResolvedOut = if ([System.IO.Path]::IsPathRooted($OutDir)) {
    [System.IO.Path]::GetFullPath($OutDir)
} else {
    [System.IO.Path]::GetFullPath((Join-Path $AnprRoot $OutDir))
}
New-Item -ItemType Directory -Force -Path $ResolvedOut | Out-Null

$StageDir = Join-Path $ResolvedOut "_anpr_gate_stage"
if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

try {
    foreach ($item in @("anpr.py", "anpr_ctl.py", "requirements.txt", "branding.yaml", "assets.lock.json", "config.yaml", "config.main_gate.yaml")) {
        Copy-Item -Path (Join-Path $AnprRoot $item) -Destination (Join-Path $StageDir $item) -Force
    }
    foreach ($dir in @("anpr_core", "branding", "theme", "deploy")) {
        robocopy (Join-Path $AnprRoot $dir) (Join-Path $StageDir $dir) /E /XD __pycache__ .pytest_cache node_modules /NFL /NDL /NJH /NJS | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy failed for $dir" }
    }
    if ($IncludeModels -and (Test-Path (Join-Path $AnprRoot "models_cache"))) {
        robocopy (Join-Path $AnprRoot "models_cache") (Join-Path $StageDir "models_cache") /E /NFL /NDL /NJH /NJS | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy failed for models_cache" }
    }
    Copy-Item -Path (Join-Path $AnprRoot "deploy\install_gate_anpr.sh") -Destination (Join-Path $StageDir "install_gate_anpr.sh") -Force

    # Normalize LF on all shipped Linux scripts and systemd units
    Get-ChildItem -Path $StageDir -Recurse -Include *.sh, *.service, *.rules | ForEach-Object {
        $txt = [System.IO.File]::ReadAllText($_.FullName).Replace("`r`n", "`n")
        [System.IO.File]::WriteAllText($_.FullName, $txt, (New-Object System.Text.UTF8Encoding($false)))
    }

    $Guide = @"
AF-STATION SULUR — STANDALONE GATE CPU ANPR INSTALLER
====================================================
1. Extract on Gate CPU (Ubuntu 24.04 / Linux Mint 22 LTS):
   mkdir -p ~/anpr-gate-setup && tar -xzf anpr-gate-cpu-bundle.tar.gz -C ~/anpr-gate-setup && cd ~/anpr-gate-setup

2. Install as continuous background service + HDMI TV (:8790/display):
   sudo bash install_gate_anpr.sh \
     --server-ip 192.168.137.10 \
     --gate-id G2_MAIN \
     --token "<PASTE_EDGE_NODE_TOKEN_FROM_edge.env>" \
     --entry-rtsp "rtsp://admin:pass@192.168.1.101:554/Streaming/Channels/101" \
     --exit-rtsp  "rtsp://admin:pass@192.168.1.102:554/Streaming/Channels/101" \
     --hold-sec 90

   (Add --download-models on first setup if the machine has online PyPI/Hub access,
    or pre-populate models_cache/ from the server/USB bundle.)

3. HDMI / LAN TV URL:
   Local TV HDMI : http://127.0.0.1:8790/display
   Gate LAN URL  : http://<GATE_PC_IP>:8790/display
"@
    [System.IO.File]::WriteAllText((Join-Path $StageDir "README_GATE_INSTALL.txt"), $Guide.Replace("`r`n", "`n"), (New-Object System.Text.UTF8Encoding($false)))

    $OutTar = Join-Path $ResolvedOut "anpr-gate-cpu-bundle.tar.gz"
    if (Test-Path $OutTar) { Remove-Item $OutTar -Force }
    tar.exe -czf $OutTar -C $StageDir .
    if ($LASTEXITCODE -ne 0) { throw "Failed creating $OutTar" }
    Write-Host "Standalone Gate CPU ANPR bundle created: $OutTar" -ForegroundColor Green
} finally {
    if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
    Pop-Location
}
