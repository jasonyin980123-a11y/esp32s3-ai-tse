@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [提示] 尚未建置虛擬環境，正在自動執行一鍵安裝 setup_backend.ps1 ...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_backend.ps1"
    if errorlevel 1 (
        echo [錯誤] 環境安裝失敗，請檢查網路連線或上方錯誤訊息。
        pause
        exit /b 1
    )
)

echo ============================================================
echo 『聲』臨其『靜』—— FastAPI + ONNX FP16 即時聲紋降噪後端伺服器
echo ------------------------------------------------------------
echo 本機筆電區域網 IPv4 位址（請填入 Flutter App 連線設定與 ESP32 韌體）：
ipconfig | findstr /i "IPv4"
echo ------------------------------------------------------------
echo  HTTP 聲紋註冊 API : http://^<IPv4^>:8000/api/v1/enroll
echo  Flutter JSON WS   : ws://^<IPv4^>:8000/ws/v1/app
echo  ESP32 Binary WS   : ws://^<IPv4^>:8000/ws/v1/esp32
echo  健康檢查與 GPU 狀態 : http://127.0.0.1:8000/api/v1/status
echo ============================================================
echo.

".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --ws-ping-interval 20 --ws-ping-timeout 20
pause
