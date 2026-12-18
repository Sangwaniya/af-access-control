; Inno Setup Script for ANPR Universal (Windows 10/11 x64, signing-ready)
#define MyAppName "ANPR Gate Monitor"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "ANPR"

[Setup]
AppId={{8F6E2A3C-9B4D-4F18-9B6A-0C91D8A12345}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\ANPR
DefaultGroupName=ANPR
OutputDir=..\..\dist
OutputBaseFilename=anpr-setup-{#MyAppVersion}-win64
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
; Uncomment SignTool when a Windows Authenticode certificate is configured:
; SignTool=signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $f

[Dirs]
Name: "{commonappdata}\ANPR\config"
Name: "{commonappdata}\ANPR\data"
Name: "{commonappdata}\ANPR\logs"

[Files]
Source: "..\..\anpr.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\anpr_ctl.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\branding.yaml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\assets.lock.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\anpr_core\*"; DestDir: "{app}\anpr_core"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\models_cache\*"; DestDir: "{app}\models_cache"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\branding\*"; DestDir: "{app}\branding"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\theme\*"; DestDir: "{app}\theme"; Flags: ignoreversion recursesubdirs createallsubdirs
; Preserve existing config.yaml on upgrade:
Source: "..\..\config.yaml"; DestDir: "{commonappdata}\ANPR\config"; Flags: onlyifdoesntexist

[Run]
Filename: "{app}\.venv\Scripts\python.exe"; Parameters: "{app}\anpr_ctl.py service install"; Flags: runhidden waituntilterminated
Filename: "http://127.0.0.1:8790/wizard"; Flags: shellexec postinstall skipifsilent; Description: "Open ANPR First-Run Setup Wizard"

[UninstallRun]
Filename: "{app}\.venv\Scripts\python.exe"; Parameters: "{app}\anpr_ctl.py service uninstall"; Flags: runhidden waituntilterminated
