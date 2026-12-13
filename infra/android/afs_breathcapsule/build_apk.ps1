$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $Root "..\..\..")
$SdkDir = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } else { Join-Path $env:LOCALAPPDATA "Android\Sdk" }
$PlatformJar = Join-Path $SdkDir "platforms\android-25\android.jar"
$BuildTools = Join-Path $SdkDir "build-tools\35.0.0"
$Aapt2 = Join-Path $BuildTools "aapt2.exe"
$D8 = Join-Path $BuildTools "d8.bat"
$ZipAlign = Join-Path $BuildTools "zipalign.exe"
$ApkSigner = Join-Path $BuildTools "apksigner.bat"

$OutBuild = Join-Path $Root "build"
$ResDir = Join-Path $Root "res"
$ResOutDir = Join-Path $OutBuild "res"
$ResZip = Join-Path $OutBuild "res.zip"
$ClsDir = Join-Path $OutBuild "classes"
$DexDir = Join-Path $OutBuild "dex"
$Keystore = Join-Path $OutBuild "debug.keystore"
$UnalignedApk = Join-Path $OutBuild "unaligned.apk"
$AlignedApk = Join-Path $OutBuild "aligned.apk"
$FinalApk = Join-Path $RepoRoot "apps\edge_agent\assets\afs_breathcapsule.apk"

Remove-Item -Recurse -Force $ResOutDir, $ResZip, $ClsDir, $DexDir, $UnalignedApk, $AlignedApk -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $OutBuild, $ResOutDir, $ClsDir, $DexDir, (Split-Path -Parent $FinalApk) | Out-Null

if (-not (Test-Path $Keystore)) {
    & keytool -genkeypair -v -keystore $Keystore -storepass android -alias androiddebugkey -keypass android -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=AFS Sulur,O=IAF,C=IN" | Out-Null
}

$AaptArgs = @(
    "link",
    "-o", $UnalignedApk,
    "-I", $PlatformJar,
    "--manifest", (Join-Path $Root "AndroidManifest.xml"),
    "--min-sdk-version", "24",
    "--target-sdk-version", "25"
)
if (Test-Path $ResDir) {
    & $Aapt2 compile --dir $ResDir -o $ResZip
    if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed" }
    $AaptArgs += @("-R", $ResZip)
}

& $Aapt2 @AaptArgs
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed" }

$JavaFiles = Get-ChildItem -Path (Join-Path $Root "src") -Recurse -Filter "*.java" | ForEach-Object { $_.FullName }
& javac -Xlint:-options -source 8 -target 8 -bootclasspath $PlatformJar -d $ClsDir $JavaFiles
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

$ClassesJar = Join-Path $OutBuild "classes.jar"
Remove-Item -Force $ClassesJar -ErrorAction SilentlyContinue
& jar cf $ClassesJar -C $ClsDir .
if ($LASTEXITCODE -ne 0) { throw "jar packaging failed" }
& cmd /c "`"$D8`" --min-api 24 --lib `"$PlatformJar`" --output `"$DexDir`" `"$ClassesJar`""
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open($UnalignedApk, [System.IO.Compression.ZipArchiveMode]::Update)
$dexEntry = $zip.GetEntry("classes.dex")
if ($dexEntry) { $dexEntry.Delete() }
[System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, (Join-Path $DexDir "classes.dex"), "classes.dex") | Out-Null
$zip.Dispose()

& $ZipAlign -f 4 $UnalignedApk $AlignedApk
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }

& cmd /c "`"$ApkSigner`" sign --ks `"$Keystore`" --ks-pass pass:android --key-pass pass:android --out `"$FinalApk`" `"$AlignedApk`""
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }

& cmd /c "`"$ApkSigner`" verify --print-certs `"$FinalApk`""
if ($LASTEXITCODE -ne 0) { throw "apksigner verify failed" }

Write-Host "Built APK cleanly: $FinalApk"
Get-Item $FinalApk | Select-Object FullName, Length
