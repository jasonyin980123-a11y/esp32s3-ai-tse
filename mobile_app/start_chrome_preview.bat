@echo off
chcp 65001 >nul
set "JAVA_HOME=%USERPROFILE%\develop\jdk-17"
set "ANDROID_HOME=%USERPROFILE%\develop\android-sdk"
set "PATH=%USERPROFILE%\develop\git\cmd;%USERPROFILE%\develop\flutter\bin;%USERPROFILE%\develop\jdk-17\bin;%USERPROFILE%\develop\android-sdk\platform-tools;%PATH%"
cd /d "%~dp0"
echo 正在啟動『聲』臨其『靜』Chrome 即時預覽...
call "%USERPROFILE%\develop\flutter\bin\flutter.bat" run -d chrome
pause
