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
VersionInfoVersion={#WindowsVersion}
VersionInfoProductVersion={#WindowsVersion}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription={#AppTitle} 安装程序
VersionInfoProductName={#AppTitle}
VersionInfoCompany=SCP24317628
DefaultDirName={localappdata}\Programs\Haikesi\App
UsePreviousAppDir=yes
UsePreviousTasks=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=no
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
WelcomeLabel2=海克斯大乱斗纯净版 {#AppVersion}%n%n选人时，英雄胜率自动显示，仅自己可见。%n按 F6 发送战绩简报到己方队聊，全队可见。仅在选人按过 F6 且确认发送失败时，开局才会尝试补发一次。%n%n升级前请先退出助手，选择原安装目录。设置和战绩会保留。%n%n含 AramHex 专项统计，仅供非商业使用。
WizardSelectTasks=快捷方式
SelectTasksDesc=需要桌面快捷方式吗？
SelectTasksLabel2=安装后可从开始菜单打开海克斯助手。想从桌面启动，请勾选下方选项，再点“安装”。
FinishedHeadingLabel=安装完成
FinishedLabel=按住 Tab 看记分板，右侧同时显示英雄优选、下一轮品质概率和强化联动。松开 Tab 即收起。%n%n按 P 打开商店，上方看常规出装。拿到「命运之武器」后，左侧另列首件装备。五杀摇滚的胜率直接显示在技能候选卡上。%n%n局内发简报时，先关闭聊天框再按 F6，发送期间请勿操作键盘或剪贴板。按 Esc 可取消。
ConfirmUninstall=确定要卸载 %1 吗？%n%n将移除程序和快捷方式，保留你的设置、缓存和本机战绩。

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
      StrToVersion('{#WindowsVersion}', NewVersion) and
      (ComparePackedVersion(PreviousVersion, NewVersion) > 0) then
    Result := '此目录中已有更高版本。请使用最新正式版安装程序，避免覆盖新版本。';
end;
