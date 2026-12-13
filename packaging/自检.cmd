@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "ERR1=缺少程序文件，请完整解压到新目录。"
set "ERR2=离线自检失败，请检查文件和字体。"
set "ERR3=窗口采集或推荐显示失败。"
set "ERR4=无法创建报告目录，请检查临时目录权限。"
set "STEP1=文件、数据、中文识别和配装"
set "STEP2=窗口采集、候选框和商店"
set "REPORT=报告目录"
set "SUCCESS=自检通过，可运行 Haikesi.exe。"
echo 海克斯助手 · 本机自检
set "OUT=%TEMP%\Haikesi-Check-%RANDOM%-%RANDOM%"
set "APP=%~dp0Haikesi.exe"
for %%f in ("%APP%" "%~dp0_internal\python313.dll" "%~dp0_internal\FILES.sha256") do if not exist "%%~f" (
 echo [FAIL] %ERR1%
 if /i not "%~1"=="--quiet" pause
 exit /b 1
)
mkdir "%OUT%" 2>nul
if errorlevel 1 (
 echo [FAIL] %ERR4%
 if /i not "%~1"=="--quiet" pause
 exit /b 1
)
echo %REPORT% "%OUT%"
set "RC=1"
echo [1/2] %STEP1%
start "" /wait "%APP%" --self-test "%OUT%\offline.json" --verify-files
if not errorlevel 1 if exist "%OUT%\offline.json" set "RC=0"
if "%RC%"=="1" (
 echo [FAIL] %ERR2%
 if /i not "%~1"=="--quiet" pause
 exit /b 1
)
echo [2/2] %STEP2%
start "" /wait "%APP%" --capture-test "%OUT%\capture.json"
if errorlevel 1 set "RC=1"
if not exist "%OUT%\capture.json" set "RC=1"
if "%RC%"=="1" echo [FAIL] %ERR3%
if "%RC%"=="0" echo [PASS] %SUCCESS%
if /i not "%~1"=="--quiet" pause
exit /b %RC%
