; Inno Setup script - builds IG8PreRelease-Setup.exe (a classic installer wizard)
#define AppName "IG8[PRE RELEASE]"
#define AppVersion "1.0.0"
#define AppExe "IG8PreRelease.exe"

[Setup]
AppId={{8F3C2A41-5B7D-4E19-9A62-0C1D7E5B3A90}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\IG8PreRelease
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\installer-out
OutputBaseFilename=IG8PreRelease-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Start the bot automatically when I sign in to Windows"; GroupDescription: "Options:"

[Files]
Source: "..\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Description: "Start the bot now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "KillBot"

[UninstallDelete]
Type: files; Name: "{app}\config.json"
Type: files; Name: "{app}\bot.log"
Type: dirifempty; Name: "{app}"

[Code]
var
  ConfigPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  ConfigPage := CreateInputQueryPage(wpSelectTasks,
    'IG8[PRE RELEASE] bot settings',
    'Enter the details of your bot',
    'Get the bot token from @BotFather and your numeric IG8[PRE RELEASE] ID from @userinfobot. ' +
    'Only the account with this ID will be able to control this PC.');
  ConfigPage.Add('Bot token:', False);
  ConfigPage.Add('Your IG8[PRE RELEASE] ID (digits only):', False);
end;

function IsDigits(const S: String): Boolean;
var
  I: Integer;
begin
  Result := Length(S) > 0;
  for I := 1 to Length(S) do
    if (S[I] < '0') or (S[I] > '9') then
    begin
      Result := False;
      Exit;
    end;
end;

{ 1 = token accepted by IG8[PRE RELEASE], 0 = rejected, -1 = could not check (no internet) }
function CheckToken(const Token: String): Integer;
var
  Req: Variant;
begin
  Result := -1;
  try
    Req := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    Req.Open('GET', 'https://api.telegram.org/bot' + Token + '/getMe', False);
    Req.SetTimeouts(5000, 5000, 10000, 10000);
    Req.Send('');
    if Req.Status = 200 then
      Result := 1
    else
      Result := 0;
  except
    Result := -1;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Token, OwnerId: String;
  R: Integer;
begin
  Result := True;
  if CurPageID = ConfigPage.ID then
  begin
    Token := Trim(ConfigPage.Values[0]);
    OwnerId := Trim(ConfigPage.Values[1]);

    if (Length(Token) < 30) or (Pos(':', Token) < 2) then
    begin
      MsgBox('That does not look like a bot token. It should look like 123456789:ABC... (get it from @BotFather).', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if (not IsDigits(OwnerId)) or (Length(OwnerId) < 5) then
    begin
      MsgBox('Your IG8[PRE RELEASE] ID must be a number (get it from @userinfobot).', mbError, MB_OK);
      Result := False;
      Exit;
    end;

    WizardForm.NextButton.Enabled := False;
    R := CheckToken(Token);
    WizardForm.NextButton.Enabled := True;

    if R = 0 then
    begin
      MsgBox('IG8[PRE RELEASE] rejected this token. Please check it and try again.', mbError, MB_OK);
      Result := False;
    end
    else if R = -1 then
    begin
      if MsgBox('Could not verify the token (no internet connection?). Continue anyway?', mbConfirmation, MB_YESNO) = IDNO then
        Result := False;
    end;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { stop a running copy so the .exe can be replaced }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#AppExe}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    SaveStringToFile(ExpandConstant('{app}\config.json'),
      '{"bot_token": "' + Trim(ConfigPage.Values[0]) + '", "owner_id": ' + Trim(ConfigPage.Values[1]) + '}',
      False);
end;
