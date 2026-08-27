; Requires Inno Setup 6.  The PyInstaller folder is copied verbatim so native
; model and stream-server dependencies remain available on an offline field PC.

#define ProductName "UAV Insight"
#define ProductVersion "1.0.0"
#define SourceDir "..\build\dist\UAV Insight"

[Setup]
AppId={{96DE912B-D290-4FE0-AE05-9F67AA56AF44}
AppName={#ProductName}
AppVersion={#ProductVersion}
DefaultDirName={autopf}\{#ProductName}
DefaultGroupName={#ProductName}
OutputDir=..\build\release
OutputBaseFilename=UAV-Insight-Setup
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
WizardStyle=modern
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "创建桌面启动图标"; Flags: unchecked
Name: "autostart"; Description: "登录 Windows 后自动启动平台"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; The setup script needs a writable location next to the executable, not under
; PyInstaller's _internal directory.
Source: "..\deployment\init_computer.ps1"; DestDir: "{app}\deployment"; Flags: ignoreversion

[Icons]
Name: "{autodesktop}\{#ProductName}"; Filename: "{app}\UAV Insight.exe"; Tasks: desktopicon
Name: "{group}\{#ProductName}"; Filename: "{app}\UAV Insight.exe"
Name: "{userstartup}\{#ProductName}"; Filename: "{app}\UAV Insight.exe"; Tasks: autostart

[Run]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\deployment\init_computer.ps1"""; StatusMsg: "正在配置防火墙和本地消息服务…"; Flags: runhidden waituntilterminated
Filename: "{app}\UAV Insight.exe"; Description: "立即启动 {#ProductName}"; Flags: nowait postinstall skipifsilent
