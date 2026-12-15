; Per-user installation. Keep AppId stable so newer releases reuse the same uninstaller.
#ifndef AppSource
  #error Supply AppSource from scripts/make_installer.ps1
#endif
#define AppTitle "海克斯助手 · 纯净版"
#define ShortcutName "海克斯助手·纯净版"
#define Home "https://github.com/SCP24317628/haikesi"

[Setup]
AppId=HaikesiPure
AppName={#AppTitle}
AppVersion={#AppVersion}
AppVerName={#AppTitle} {#AppVersion}
AppPublisher=SCP24317628
AppPublisherURL={#Home}
AppSupportURL={#Home}/issues
AppUpdatesURL={#Home}/releases/latest
VersionInfoVersion={#AppVersion}.0
VersionInfoProductVersion={#AppVersion}.0
VersionInfoDescription={#AppTitle} 安装程序
VersionInfoProductName={#AppTitle}
VersionInfoCompany=SCP24317628
DefaultDirName={localappdata}\Programs\Haikesi\App
UsePreviousAppDir=yes
UsePreviousTasks=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=auto
DisableReadyPage=yes
DisableStartupPrompt=yes
PrivilegesRequired=lowest
AllowUNCPath=no
AllowNetworkDrive=no
AllowRootDirectory=no
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
MinVersion=10.0.19041
UninstallDisplayIcon={app}\Haikesi.exe
UninstallDisplayName={#AppTitle}
UninstallFilesDir={app}\_uninstall
SetupIconFile=..\resources\haikesi.ico
WizardStyle=modern
WizardImageFile=welcome.bmp
WizardSmallImageFile=mark.bmp
WizardImageStretch=yes
OutputBaseFilename=Haikesi-Setup
Compression=lzma2/normal
SolidCompression=yes
AppMutex=HaikesiPure.Running.37EB199D
SetupMutex=HaikesiPure.Setup.37EB199D
CloseApplications=no
RestartApplications=no
ChangesAssociations=no

[Languages]
Name: "zhcn"; MessagesFile: "ChineseSimplified.isl"

[Messages]
WelcomeLabel1=安装海克斯助手
WelcomeLabel2=为国服海克斯大乱斗提供强化推荐和商店出装参考。%n%n仅为当前用户安装，包含中文识别模型和离线数据。请选择本机用户目录，无需管理员权限。%n%n升级前请退出助手。升级后会保留你的设置和缓存。
WizardSelectTasks=快捷方式
SelectTasksDesc=选择打开助手的方式
SelectTasksLabel2=安装后可在开始菜单中找到海克斯助手。你还可以选择在桌面创建快捷方式，点击“安装”开始。
FinishedHeadingLabel=安装完成
FinishedLabel=建议在选人前打开海克斯助手。按 P 打开商店查看出装，按 F7 查看英雄优选、五杀摇滚强化建议和常规加点。
ConfirmUninstall=确定要卸载 %1 吗？%n%n将移除已安装的程序和快捷方式，保留个人设置和数据缓存。

[Tasks]
Name: "desktopicon"; Description: "在桌面创建快捷方式"

[Files]
Source: "{#AppSource}\Haikesi.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#AppSource}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{userprograms}\{#ShortcutName}"; Filename: "{app}\Haikesi.exe"; WorkingDir: "{app}"
Name: "{userdesktop}\{#ShortcutName}"; Filename: "{app}\Haikesi.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\Haikesi.exe"; WorkingDir: "{app}"; Description: "启动海克斯助手"; Flags: nowait postinstall skipifsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Target: String;
  PreviousVersion, NewVersion: Int64;
begin
  Result := '';
  Target := AddBackslash(ExpandConstant('{app}'));
  if (FileExists(Target + 'Haikesi.exe') or DirExists(Target + '_internal')) and
     not FileExists(Target + '_uninstall\unins000.dat') then
    Result := '此目录已包含其他程序或绿色版。请选择新的安装目录，避免覆盖原文件。'
  else if GetPackedVersion(Target + 'Haikesi.exe', PreviousVersion) and
      StrToVersion('{#AppVersion}.0', NewVersion) and
      (ComparePackedVersion(PreviousVersion, NewVersion) > 0) then
    Result := '此目录中已有更高版本。请使用最新正式版安装程序，避免覆盖新版本。';
end;
