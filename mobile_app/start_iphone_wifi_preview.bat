@echo off
chcp 65001 >nul
set "JAVA_HOME=%USERPROFILE%\develop\jdk-17"
set "ANDROID_HOME=%USERPROFILE%\develop\android-sdk"
set "PATH=%USERPROFILE%\develop\git\cmd;%USERPROFILE%\develop\flutter\bin;%USERPROFILE%\develop\jdk-17\bin;%USERPROFILE%\develop\android-sdk\platform-tools;%PATH%"
cd /d "%~dp0"
echo ============================================================
echo 『聲』臨其『靜』—— iPhone 17 區域網 Wi-Fi 預覽伺服器
echo 請確保 iPhone 17 與本筆電連上同一個 Wi-Fi，並在 Safari 輸入下方 IPv4 位址加 :8080
echo 例如：http://192.168.x.x:8080  (開啟後可點選「分享 -> 加入主畫面」體驗全螢幕 App)
echo ============================================================
ipconfig | findstr /i "IPv4"
echo ============================================================
call "%USERPROFILE%\develop\flutter\bin\flutter.bat" run -d web-server --web-hostname 0.0.0.0 --web-port 8080
pause
