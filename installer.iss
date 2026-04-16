; Inno Setup script for Commercial Detector
; Build the PyInstaller bundle first, then compile this with Inno Setup

#define AppName "Commercial Detector"
#define AppVersion "0.1.0"
#define AppExeName "Commercial Detector.exe"

[Setup]
AppId={{A1B2C3D4-E5F6-7890-ABCD-EF1234567890}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Ian
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
OutputBaseFilename=CommercialDetectorSetup
OutputDir=installer_output
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Run as current user (no admin required)
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "startup"; Description: "Start automatically with Windows"; GroupDescription: "Additional options:"

[Files]
; PyInstaller output folder
Source: "dist\Commercial Detector\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
; System tray auto-start
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
