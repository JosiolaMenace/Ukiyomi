; Ukiyomi's installer (Inno Setup 6): from the dist\app\Ukiyomi folder built by PyInstaller.
;
;     ISCC.exe /DAppVersion=1.1.0 packaging\ukiyomi.iss      (packaging\build.ps1 does it)
;
; Installs for the current user only (no administrator rights) in %LOCALAPPDATA%\Programs\Ukiyomi;
; Start menu shortcut carrying Ukiyomi's notification identity; desktop shortcut and start with Windows
; optional. Uninstalling removes Ukiyomi's Yomitan bridge but keeps the settings (AppData\Roaming\Ukiyomi) and
; the imported dictionaries (AppData\Local\Ukiyomi).

#ifndef AppVersion
  #define AppVersion "1.1.0"
#endif
#define Root ".."

[Setup]
AppId={{6F1C2B7E-4E0A-4B8E-9C35-2D7A1E9B5C10}
AppName=Ukiyomi
AppVersion={#AppVersion}
AppVerName=Ukiyomi {#AppVersion}
AppPublisher=JosiolaMenace
AppPublisherURL=https://github.com/JosiolaMenace/Ukiyomi
AppSupportURL=https://github.com/JosiolaMenace/Ukiyomi/issues
AppUpdatesURL=https://github.com/JosiolaMenace/Ukiyomi/releases
AppCopyright=Copyright (C) 2026 JosiolaMenace, GPL-3.0-or-later
DefaultDirName={autopf}\Ukiyomi
DefaultGroupName=Ukiyomi
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#Root}\dist
OutputBaseFilename=Ukiyomi-{#AppVersion}-setup
SetupIconFile={#Root}\assets\ukiyomi.ico
UninstallDisplayIcon={app}\Ukiyomi.exe
UninstallDisplayName=Ukiyomi
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"

[CustomMessages]
en.AutoStart=Start Ukiyomi when signing in to Windows
fr.AutoStart=Lancer Ukiyomi à l'ouverture de session Windows
en.Launch=Start Ukiyomi now
fr.Launch=Lancer Ukiyomi maintenant

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "autostart"; Description: "{cm:AutoStart}"

[Files]
Source: "{#Root}\dist\app\Ukiyomi\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Root}\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "{#Root}\THIRD_PARTY.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; same path and identity as the shortcut Ukiyomi writes itself (notifications in its name)
Name: "{userprograms}\Ukiyomi"; Filename: "{app}\Ukiyomi.exe"; WorkingDir: "{app}"; AppUserModelID: "Ukiyomi"
Name: "{userdesktop}\Ukiyomi"; Filename: "{app}\Ukiyomi.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
; same value as the "Start Ukiyomi when signing in" option of the settings
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Ukiyomi"; \
  ValueData: """{app}\Ukiyomi.exe"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\Ukiyomi.exe"; Description: "{cm:Launch}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\ukiyomi-bridge.exe"; Parameters: "--uninstall"; Flags: runhidden waituntilterminated; \
  RunOnceId: "RemoveYomitanBridge"

[UninstallDelete]
Type: files; Name: "{userprograms}\Ukiyomi.lnk"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  { start with Windows enabled later from Ukiyomi's settings: removed too }
  if CurUninstallStep = usUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Ukiyomi');
end;
