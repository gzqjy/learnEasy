; LearnEasy v2 Windows 安装包脚本（供 GitHub Actions windows-latest Inno Setup 编译）
#ifndef AppVersion
  #define AppVersion "2.0.0"
#endif

[Setup]
AppId={{7E8B64C5-5F31-42B1-A53E-9C4E12C1D902}
AppName=LearnEasy
AppVersion={#AppVersion}
AppPublisher=LearnEasy
DefaultDirName={autopf}\LearnEasy
DefaultGroupName=LearnEasy
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist-release
OutputBaseFilename=LearnEasy-Windows-x64-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=assets\icon.ico

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "..\dist\LearnEasy\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\LearnEasy"; Filename: "{app}\LearnEasy.exe"
Name: "{autodesktop}\LearnEasy"; Filename: "{app}\LearnEasy.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\LearnEasy.exe"; Description: "Launch LearnEasy"; Flags: nowait postinstall skipifsilent
