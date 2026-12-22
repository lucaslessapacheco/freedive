; FreeDive-Setup.exe: one click, no administrator, no git, Rust or terminal.
;
; Built by .github/workflows/windows-installer.yml from a payload folder:
;   app\      the window, bar and companion (Python files), freedive.ico
;   bin\      freedive-windows.exe (the native client, built in CI)
;   setup\    uv.exe, the brain's wheel and setup.ps1
;   uninstall.ps1, README.md, LICENSE.txt
; At the end, setup.ps1 fetches a Python for FreeDive into {app}\python and
; installs the brain in {app}\runtime (internet needed once). Nothing goes
; outside {app} but the shortcuts and the Windows "Apps" entry.
;
; iscc /DAppVersion=0.3.0 /DPayload=..\..\..\payload FreeDive.iss

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef NumericVersion
  #define NumericVersion "0.0.0"
#endif
#ifndef Payload
  #define Payload "payload"
#endif

[Setup]
AppId={{6E0B5C1D-7A2F-4F3B-9D6E-F12E0D9C4A71}
AppName=FreeDive
AppVersion={#AppVersion}
AppVerName=FreeDive {#AppVersion}
VersionInfoVersion={#NumericVersion}
VersionInfoProductName=FreeDive
VersionInfoProductVersion={#NumericVersion}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription=FreeDive Setup
AppPublisher=FreeDive
AppPublisherURL=https://freedive.run
AppSupportURL=https://github.com/lucaslessapacheco/freedive/issues
AppUpdatesURL=https://github.com/lucaslessapacheco/freedive/releases
DefaultDirName={%USERPROFILE}\FreeDive
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=FreeDive-Setup
SetupIconFile={#Payload}\app\freedive.ico
UninstallDisplayIcon={app}\app\freedive.ico
UninstallDisplayName=FreeDive
LicenseFile={#Payload}\LICENSE.txt
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no
ShowLanguageDialog=auto

[Languages]
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[CustomMessages]
pt.VoiceTask=Baixar agora a voz que roda no seu PC (cerca de 670 MB)
en.VoiceTask=Download the on-device voice now (about 670 MB)
es.VoiceTask=Descargar ahora la voz que funciona en tu PC (unos 670 MB)
pt.Preparing=Preparando o FreeDive: baixando o Python e as bibliotecas (alguns minutos)...
en.Preparing=Getting FreeDive ready: downloading Python and its libraries (a few minutes)...
es.Preparing=Preparando FreeDive: descargando Python y sus bibliotecas (unos minutos)...
pt.SetupFailed=O FreeDive foi copiado, mas o último passo não terminou (precisa de internet). Rode o instalador de novo. Detalhes em:
en.SetupFailed=FreeDive was copied, but the last step did not finish (it needs the internet). Run the installer again. Details in:
es.SetupFailed=FreeDive se copió, pero el último paso no terminó (necesita internet). Ejecuta el instalador de nuevo. Detalles en:
pt.Launch=Abrir o FreeDive
en.Launch=Open FreeDive
es.Launch=Abrir FreeDive

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "voicemodel"; Description: "{cm:VoiceTask}"

[Files]
Source: "stop.ps1"; Flags: dontcopy
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\FreeDive"; Filename: "{app}\runtime\Scripts\pythonw.exe"; Parameters: """{app}\app\freedive_app.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\app\freedive.ico"; Comment: "FreeDive"
Name: "{userdesktop}\FreeDive"; Filename: "{app}\runtime\Scripts\pythonw.exe"; Parameters: """{app}\app\freedive_app.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\app\freedive.ico"; Comment: "FreeDive"; Tasks: desktopicon

[Run]
; Through Explorer: started by Setup itself, FreeDive would inherit its
; RedirectionGuard and could not run a Claude or Codex kept behind a folder link (nvm).
Filename: "{win}\explorer.exe"; Parameters: """{userprograms}\FreeDive.lnk"""; Description: "{cm:Launch}"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\uninstall.ps1"" -Dest ""{app}"""; Flags: runhidden waituntilterminated; RunOnceId: "FreeDiveUninstall"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\setup"
Type: filesandordirs; Name: "{app}\cache"

[Code]
function Ps(const Args: String): Integer;
var
  Code: Integer;
begin
  if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
              '-NoProfile -ExecutionPolicy Bypass ' + Args, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Result := Code;
end;

// A FreeDive that is running from this folder closes before its files are replaced.
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  ExtractTemporaryFile('stop.ps1');
  Ps('-File "' + ExpandConstant('{tmp}\stop.ps1') + '" -Dest "' + ExpandConstant('{app}') + '"');
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Args: String;
begin
  if CurStep = ssPostInstall then
  begin
    WizardForm.StatusLabel.Caption := ExpandConstant('{cm:Preparing}');
    Args := '-File "' + ExpandConstant('{app}\setup\setup.ps1') + '" -Dest "' + ExpandConstant('{app}') + '"';
    if WizardIsTaskSelected('voicemodel') then
      Args := Args + ' -VoiceModel';
    if Ps(Args) <> 0 then
      SuppressibleMsgBox(ExpandConstant('{cm:SetupFailed}') + #13#10 + ExpandConstant('{app}\data\logs\setup.log'),
                         mbError, MB_OK, IDOK);
  end;
end;
