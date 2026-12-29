@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [提示] 尚未建置虛擬環境，請先執行 setup_backend.ps1 或原本的 start_backend.bat。
    pause
    exit /b 1
)

echo ============================================================
echo 『聲』臨其『靜』—— PCM5102A 燒毀應急模式（手機網頁直接播音）
echo （零修改既有韌體、後端與 App；換好 PCM5102A 後改回 start_backend.bat 即可）
echo ------------------------------------------------------------
echo 本機筆電區域網 IPv4 位址：
ipconfig | findstr /i "IPv4"
echo ------------------------------------------------------------
echo  手機瀏覽器直接播音 : http://^<IPv4^>:8000/phone-out
echo  應急轉發狀態 API   : http://127.0.0.1:8000/api/v1/emergency/phone-out/status
echo ------------------------------------------------------------
echo  （以下既有端點完全保留不變）
echo  HTTP 聲紋註冊 API  : http://^<IPv4^>:8000/api/v1/enroll
echo  Flutter JSON WS    : ws://^<IPv4^>:8000/ws/v1/app
echo  ESP32 Binary WS    : ws://^<IPv4^>:8000/ws/v1/esp32
echo  健康檢查與 GPU 狀態 : http://127.0.0.1:8000/api/v1/status
echo ============================================================
echo.

echo [檢查] 正在確認 Port 8000 是否被舊程式佔用...
powershell -NoProfile -Command "$lines = netstat -ano -p tcp; $pids = @($lines | ForEach-Object { if ($_ -match ':8000\s+\S+\s+LISTENING\s+(\d+)\s*$' -and $matches[1] -ne '0') { [int]$matches[1] } } | Sort-Object -Unique); if ($pids.Count -gt 0) { foreach ($p in $pids) { $proc = Get-Process -Id $p -ErrorAction SilentlyContinue; $pname = if ($proc) { $proc.ProcessName } else { 'unknown' }; Write-Host ('[清理] 發現舊程式佔用 Port 8000 (PID: ' + $p + ', 名稱: ' + $pname + ')，正在關閉...'); try { Stop-Process -Id $p -Force -ErrorAction Stop } catch { Write-Host ('[錯誤] 無法關閉 PID ' + $p + ' (' + $pname + ')：' + $_.Exception.Message); exit 2 } }; Start-Sleep -Seconds 1; $still = @(netstat -ano -p tcp | Where-Object { $_ -match ':8000\s+\S+\s+LISTENING\s+(\d+)\s*$' }); if ($still.Count -gt 0) { Write-Host '[錯誤] Port 8000 仍被佔用，請右鍵「以系統管理員身分執行」本檔案，或先在工作管理員結束該程式。'; exit 2 }; Write-Host '[完成] 已釋放 Port 8000。' } else { Write-Host '[檢查] Port 8000 目前未被佔用。' }"
if errorlevel 1 (
    echo [提示] 無法自動釋放 Port 8000，已中止啟動。
    pause
    exit /b 1
)
echo.

".venv\Scripts\python.exe" -m uvicorn emergency_phone_out.server:app --host 0.0.0.0 --port 8000 --ws-ping-interval 20 --ws-ping-timeout 20
pause
