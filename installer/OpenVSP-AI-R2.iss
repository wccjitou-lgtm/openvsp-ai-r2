#define AppName "OpenVSP AI V3.1"
#define AppVersion "V3.1"
#define AppPublisher "wccjitou-lgtm"
#define AppURL "https://github.com/wccjitou-lgtm/openvsp-ai-r2"
#ifndef PayloadDir
  #define PayloadDir "..\dist\OpenVSP-AI-V3.1"
#endif

[Setup]
; Separate installation and uninstall record from R2, R2.1, R2.2, R2.3 and R3.
AppId={{A4D81F32-6B5C-4E9A-8D17-2F3C5E7B9031}
VersionInfoVersion=3.51.3.5
VersionInfoProductVersion=3.51.3.5
VersionInfoProductTextVersion={#AppVersion}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
LicenseFile={#PayloadDir}\LICENSE
OutputDir=..\dist\installer
OutputBaseFilename=OpenVSP-AI-V3.1-Setup
SetupIconFile={#PayloadDir}\vsp.ico
UninstallDisplayIcon={app}\vsp.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
ChangesEnvironment=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: unchecked

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\vsp.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\vsp.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\vsp.exe"; Description: "启动 {#AppName}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_V31_ROOT"; ValueData: "{app}"; Check: ShouldOwnGlobalEnv('OPENVSP_V31_ROOT', ExpandConstant('{app}'))
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_V31_VERSION"; ValueData: "{#AppVersion}"; Check: ShouldOwnGlobalEnv('OPENVSP_V31_VERSION', '{#AppVersion}')
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_R2_ROOT"; ValueData: "{app}"; Check: ShouldOwnGlobalEnv('OPENVSP_R2_ROOT', ExpandConstant('{app}'))
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_ROOT"; ValueData: "{app}"; Check: ShouldOwnGlobalEnv('OPENVSP_ROOT', ExpandConstant('{app}'))
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_PYTHONPATH"; ValueData: "{app}\python"; Check: ShouldOwnGlobalEnv('OPENVSP_PYTHONPATH', ExpandConstant('{app}\python'))
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_MCP_SERVER"; ValueData: "{app}\mcp\openvsp_mcp_server.py"; Check: ShouldOwnGlobalEnv('OPENVSP_MCP_SERVER', ExpandConstant('{app}\mcp\openvsp_mcp_server.py'))
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_MCP_INSTALLER"; ValueData: "{app}\mcp\install_mcp.py"; Check: ShouldOwnGlobalEnv('OPENVSP_MCP_INSTALLER', ExpandConstant('{app}\mcp\install_mcp.py'))
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "OPENVSP_R2_VERSION"; ValueData: "{#AppVersion}"; Check: ShouldOwnGlobalEnv('OPENVSP_R2_VERSION', '{#AppVersion}')

[Code]
function SendMessageTimeout(hWnd: Integer; Msg: Cardinal; wParam: Integer;
  lParam: String; fuFlags: Cardinal; uTimeout: Cardinal;
  var lpdwResult: Cardinal): Integer;
  external 'SendMessageTimeoutW@user32.dll stdcall';

procedure BroadcastEnvironment();
var
  R: Cardinal;
begin
  SendMessageTimeout($FFFF, $001A, 0, 'Environment', 2, 5000, R);
end;

function FindPython(): String;
var
  P: String;
begin
  P := ExpandConstant('{app}\ai\python\python.exe');
  if FileExists(P) then
  begin
    Result := P;
    exit;
  end;
  P := ExpandConstant('{app}\.venv\Scripts\python.exe');
  if FileExists(P) then
  begin
    Result := P;
    exit;
  end;
  P := FileSearch('python.exe', GetEnv('PATH'));
  if (P <> '') and (Pos('\Microsoft\WindowsApps\', Lowercase(P)) = 0) then
    Result := P
  else
    Result := '';
end;

function ShouldOwnGlobalEnv(Name, NewValue: String): Boolean;
var
  V, AppDir: String;
begin
  if not RegQueryStringValue(HKCU, 'Environment', Name, V) or (Trim(V) = '') then
  begin
    Result := True;
    exit;
  end;
  // 仅允许更新已经完全属于当前安装目录或当前版本的环境变量，禁止用子串匹配覆盖旧版/复合值。
  AppDir := ExpandConstant('{app}');
  Result := (CompareText(Trim(V), Trim(NewValue)) = 0) or
            (CompareText(Trim(V), AppDir) = 0) or
            (CompareText(Trim(V), AppDir + '\python') = 0) or
            (CompareText(Trim(V), AppDir + '\mcp\openvsp_mcp_server.py') = 0) or
            (CompareText(Trim(V), AppDir + '\mcp\install_mcp.py') = 0) or
            (CompareText(Trim(V), '{#AppVersion}') = 0);
end;

procedure WriteInstallContext();
var
  P, S: String;
begin
  P := FindPython();
  S := '# Generated by {#AppName} installer' + #13#10 +
       'APP_ROOT=' + ExpandConstant('{app}') + #13#10 +
       'PYTHON=' + P + #13#10 +
       'OPENVSP_ROOT=' + ExpandConstant('{app}') + #13#10 +
       'OPENVSP_PYTHONPATH=' + ExpandConstant('{app}\python') + #13#10 +
       'MCP_SERVER=' + ExpandConstant('{app}\mcp\openvsp_mcp_server.py') + #13#10 +
       'MCP_INSTALLER=' + ExpandConstant('{app}\mcp\install_mcp.py') + #13#10 +
       'VERSION={#AppVersion}' + #13#10;
  SaveStringToFile(ExpandConstant('{app}\mcp\install_context.ini'), UTF8Encode(S), False);
end;

procedure RemoveOwnedEnv(Name, Expected: String);
var
  V: String;
begin
  if RegQueryStringValue(HKCU, 'Environment', Name, V) and (CompareText(V, Expected) = 0) then
    RegDeleteValue(HKCU, 'Environment', Name);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    WriteInstallContext();
    BroadcastEnvironment();
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    RemoveOwnedEnv('OPENVSP_V31_ROOT', ExpandConstant('{app}'));
    RemoveOwnedEnv('OPENVSP_V31_VERSION', '{#AppVersion}');
    RemoveOwnedEnv('OPENVSP_ROOT', ExpandConstant('{app}'));
    RemoveOwnedEnv('OPENVSP_R2_ROOT', ExpandConstant('{app}'));
    RemoveOwnedEnv('OPENVSP_PYTHONPATH', ExpandConstant('{app}\python'));
    RemoveOwnedEnv('OPENVSP_MCP_SERVER', ExpandConstant('{app}\mcp\openvsp_mcp_server.py'));
    RemoveOwnedEnv('OPENVSP_MCP_INSTALLER', ExpandConstant('{app}\mcp\install_mcp.py'));
    RemoveOwnedEnv('OPENVSP_R2_VERSION', '{#AppVersion}');
    BroadcastEnvironment();
  end;
end;
