; AllHarness Inno Setup 6 installer script.
; Build script overrides these preprocessor symbols:
;   /DMyAppVersion=... /DSourceDir=... /DOutputDir=... /DBuildDir=...

#ifndef MyAppVersion
#define MyAppVersion "0.2.0"
#endif
#ifndef SourceDir
#define SourceDir "stage"
#endif
#ifndef OutputDir
#define OutputDir "."
#endif
#ifndef BuildDir
#define BuildDir "build"
#endif

[Setup]
AppId={{7B254F39-00A5-4D2F-96F7-EE2C86C8C210}
AppName=AllHarness
AppVersion={#MyAppVersion}
AppVerName=AllHarness {#MyAppVersion}
AppPublisher=AllHarness Open Source Project
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
DefaultDirName={autopf}\AllHarness
DefaultGroupName=AllHarness
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
OutputDir={#OutputDir}
OutputBaseFilename=AllHarness-Setup-{#MyAppVersion}-x64
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#BuildDir}\app.ico
UninstallDisplayIcon={app}\allharness-client.exe
AppMutex=Local\AllHarnessGatewayTray
CloseApplications=yes
ChangesEnvironment=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "addtopath"; Description: "Add AllHarness to the current user's PATH"; GroupDescription: "System integration:"
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "autostart"; Description: "Start AllHarness when I sign in to Windows"; GroupDescription: "System integration:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[UninstallDelete]
Type: filesandordirs; Name: "{app}\app\agent_board\__pycache__"

[Icons]
Name: "{autoprograms}\AllHarness"; Filename: "{app}\allharness-client.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\AllHarness"; Filename: "{app}\allharness-client.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AllHarness"; ValueData: """{app}\allharnessw.exe"" --autostart"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\allharness-client.exe"; Description: "Launch AllHarness client now"; Flags: postinstall nowait skipifsilent runasoriginaluser; WorkingDir: "{app}"

[Code]
#ifdef UNICODE
  #define AW "W"
#else
  #define AW "A"
#endif

const
  SMTO_ABORTIFHUNG = 2;
  WM_SETTINGCHANGE = $001A;
  WM_CLOSE = $0010;
  ALLHARNESS_HWND_BROADCAST = $FFFF;
  SYNCHRONIZE = $00100000;

type
  LONG_PTR = LongInt;
  LRESULT = LONG_PTR;
  WPARAM = LongWord;
  LPARAM = LONG_PTR;

function SendTextMessageTimeout(hWnd: HWND; Msg: UINT;
  wParam: WPARAM; lParam: string; fuFlags: UINT;
  uTimeout: UINT; var lpdwResult: DWORD_PTR): LONG_PTR;
  external 'SendMessageTimeout{#AW}@user32.dll stdcall';

function GetWindowThreadProcessId(hWnd: HWND; var lpdwProcessId: DWORD): DWORD;
  external 'GetWindowThreadProcessId@user32.dll stdcall';
function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(hHandle: THandle; dwMilliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

procedure BroadcastEnvironmentChange;
var
  MsgResult: DWORD_PTR;
begin
  SendTextMessageTimeout(ALLHARNESS_HWND_BROADCAST, WM_SETTINGCHANGE, 0,
    'Environment', SMTO_ABORTIFHUNG, 5000, MsgResult);
end;

function NormalizePathEntry(Value: string): string;
begin
  Result := Trim(Value);
  if (Length(Result) >= 2) and (Result[1] = '"') and (Result[Length(Result)] = '"') then
    Result := Copy(Result, 2, Length(Result) - 2);
  while (Length(Result) > 3) and (Copy(Result, Length(Result), 1) = '\') do
    SetLength(Result, Length(Result) - 1);
  Result := Lowercase(Result);
end;

procedure SplitPathEntries(Value: string; List: TStringList);
var
  P: Integer;
  Rest: string;
begin
  { Inno's sandboxed TStrings does not expose Delimiter/DelimitedText, so
    split manually. Empty entries are preserved: they are meaningful in PATH. }
  List.Clear;
  Rest := Value;
  repeat
    P := Pos(';', Rest);
    if P = 0 then
    begin
      List.Add(Rest);
      Rest := '';
    end
    else
    begin
      List.Add(Copy(Rest, 1, P - 1));
      Delete(Rest, 1, P);
    end;
  until P = 0;
end;

function JoinPathEntries(List: TStringList): string;
var
  I: Integer;
begin
  Result := '';
  for I := 0 to List.Count - 1 do
  begin
    if I > 0 then
      Result := Result + ';';
    Result := Result + List[I];
  end;
end;

function PathEntryExists(PathValue, Dir: string): Boolean;
var
  Entries: TStringList;
  Needle: string;
  I: Integer;
begin
  Result := False;
  Needle := NormalizePathEntry(Dir);
  Entries := TStringList.Create;
  try
    SplitPathEntries(PathValue, Entries);
    for I := 0 to Entries.Count - 1 do
    begin
      if (not Result) and (NormalizePathEntry(Entries[I]) = Needle) then
        Result := True;
    end;
  finally
    Entries.Free;
  end;
end;

procedure WriteUserPathAndBroadcast(NewPath: string);
begin
  if RegWriteExpandStringValue(HKCU, 'Environment', 'Path', NewPath) then
    BroadcastEnvironmentChange
  else
    Log('AllHarness: failed to write HKCU\Environment\Path');
end;

procedure WaitForWindowProcess(WindowHwnd: HWND; TimeoutMs: DWORD);
var
  Pid: DWORD;
  ProcessHandle: THandle;
begin
  if WindowHwnd = 0 then
    Exit;
  Pid := 0;
  GetWindowThreadProcessId(WindowHwnd, Pid);
  if Pid = 0 then
    Exit;
  ProcessHandle := OpenProcess(SYNCHRONIZE, False, Pid);
  if ProcessHandle <> 0 then
  begin
    WaitForSingleObject(ProcessHandle, TimeoutMs);
    CloseHandle(ProcessHandle);
  end;
end;

procedure ShutdownAllHarnessWindows;
var
  ClientHwnd: HWND;
  TrayHwnd: HWND;
  Attempts: Integer;
begin
  ClientHwnd := FindWindowByClassName('AllHarnessClientWindow');
  TrayHwnd := FindWindowByWindowName('AllHarness Tray');
  if ClientHwnd <> 0 then
    PostMessage(ClientHwnd, WM_CLOSE, 0, 0);
  if TrayHwnd <> 0 then
    PostMessage(TrayHwnd, WM_CLOSE, 0, 0);
  WaitForWindowProcess(ClientHwnd, 8000);
  WaitForWindowProcess(TrayHwnd, 12000);

  Attempts := 0;
  while Attempts < 24 do
  begin
    ClientHwnd := FindWindowByClassName('AllHarnessClientWindow');
    TrayHwnd := FindWindowByWindowName('AllHarness Tray');
    if ClientHwnd <> 0 then
      PostMessage(ClientHwnd, WM_CLOSE, 0, 0);
    if TrayHwnd <> 0 then
      PostMessage(TrayHwnd, WM_CLOSE, 0, 0);
    if (ClientHwnd = 0) and (TrayHwnd = 0) and
      (not CheckForMutexes('Local\AllHarnessGatewayTray,Local\AllHarnessClientWindow')) then
      break;
    Sleep(250);
    Inc(Attempts);
  end;
end;

function InitializeSetup: Boolean;
begin
  ShutdownAllHarnessWindows;
  Result := True;
end;

procedure AddUserPath(AppDir: string);
var
  CurrentPath: string;
  NewPath: string;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', CurrentPath) then
    CurrentPath := '';

  if PathEntryExists(CurrentPath, AppDir) then
  begin
    Log('AllHarness: install directory is already present in user PATH');
    Exit;
  end;

  if CurrentPath = '' then
    NewPath := AppDir
  else if Copy(CurrentPath, Length(CurrentPath), 1) = ';' then
    NewPath := CurrentPath + AppDir
  else
    NewPath := CurrentPath + ';' + AppDir;

  WriteUserPathAndBroadcast(NewPath);
  Log('AllHarness: added install directory to HKCU user PATH');
end;

procedure RemoveUserPath(AppDir: string);
var
  CurrentPath: string;
  NewPath: string;
  Needle: string;
  Entries: TStringList;
  Kept: TStringList;
  I: Integer;
begin
  if not RegQueryStringValue(HKCU, 'Environment', 'Path', CurrentPath) then
    Exit;

  Needle := NormalizePathEntry(AppDir);
  Entries := TStringList.Create;
  Kept := TStringList.Create;
  try
    SplitPathEntries(CurrentPath, Entries);
    for I := 0 to Entries.Count - 1 do
    begin
      if NormalizePathEntry(Entries[I]) <> Needle then
        Kept.Add(Entries[I]);
    end;
    NewPath := JoinPathEntries(Kept);
  finally
    Kept.Free;
    Entries.Free;
  end;

  if NewPath <> CurrentPath then
  begin
    WriteUserPathAndBroadcast(NewPath);
    Log('AllHarness: removed install directory from HKCU user PATH');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if WizardIsTaskSelected('addtopath') then
      AddUserPath(ExpandConstant('{app}'));
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usAppMutexCheck then
    ShutdownAllHarnessWindows;
  if CurUninstallStep = usPostUninstall then
    RemoveUserPath(ExpandConstant('{app}'));
end;
