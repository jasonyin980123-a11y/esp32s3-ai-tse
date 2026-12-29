# ==============================================================================
# 『聲』臨其『靜』—— 後端一鍵完整安裝腳本 (Python 3.10 + CUDA 12.1 + ONNX GPU + 模型)
# 全程自動於 backend\ 目錄內建立獨立 .python / .venv，不污染系統環境變數或登錄檔
# ==============================================================================
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$BackendDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ToolsDir   = Join-Path $BackendDir ".tools"
$WheelsDir  = Join-Path $ToolsDir "wheels"
$PythonDir  = Join-Path $BackendDir ".python"
$VenvDir    = Join-Path $BackendDir ".venv"
$UvExe      = Join-Path $ToolsDir "uv.exe"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$ReqFile    = Join-Path $BackendDir "requirements.txt"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " 『聲』臨其『靜』—— FastAPI + CUDA 12.1 + ONNX FP16 一鍵安裝" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "工作目錄: $BackendDir"

# 1. 下載獨立版 uv.exe（輕量高速套件與 Python 管理器，免管理員權限）
New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
New-Item -ItemType Directory -Force -Path $PythonDir | Out-Null
New-Item -ItemType Directory -Force -Path $WheelsDir | Out-Null

if (-not (Test-Path $UvExe)) {
    Write-Host "`n[1/6] 下載獨立版 uv 套件管理器..." -ForegroundColor Yellow
    $UvZip = Join-Path $ToolsDir "uv-win64.zip"
    $UvUrl = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $UvUrl -OutFile $UvZip -UseBasicParsing
    Expand-Archive -Path $UvZip -DestinationPath $ToolsDir -Force
    Remove-Item $UvZip -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path $UvExe)) {
        $Found = Get-ChildItem -Path $ToolsDir -Recurse -Filter "uv.exe" | Select-Object -First 1
        if ($Found) { Copy-Item $Found.FullName $UvExe -Force }
    }
}
Write-Host "[OK] uv 版本: $(& $UvExe --version)" -ForegroundColor Green

# 2. 安裝獨立 Python 3.10 至 backend\.python
$env:UV_PYTHON_INSTALL_DIR = $PythonDir
$env:UV_CACHE_DIR = Join-Path $ToolsDir "uv-cache"
$env:UV_LINK_MODE = "copy"

Write-Host "`n[2/6] 安裝獨立 Python 3.10 執行環境..." -ForegroundColor Yellow
& $UvExe python install 3.10
$PyExe = (& $UvExe python find 3.10).Trim()
Write-Host "[OK] Python 3.10 路徑: $PyExe" -ForegroundColor Green

# 3. 建立 .venv 虛擬環境（含 pip/setuptools/wheel）
if (-not (Test-Path $VenvPython)) {
    Write-Host "`n[3/6] 建立專案虛擬環境 backend\.venv ..." -ForegroundColor Yellow
    & $UvExe venv --seed --python $PyExe $VenvDir
} else {
    Write-Host "`n[3/6] 偵測到既有 backend\.venv，沿用並更新套件..." -ForegroundColor Yellow
}

# 清理可能殘留的舊暫存下載資料夾
Get-ChildItem -Force -Path $env:UV_CACHE_DIR -Filter ".tmp*" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# 4. 8 執行緒斷點續傳下載官方 torch 2.5.1+cu121 wheel（避免單連線限速停滯）
Write-Host "`n[4/6] 多執行緒加速下載官方 PyTorch 2.5.1+cu121 CUDA Wheel..." -ForegroundColor Yellow
& $VenvPython (Join-Path $BackendDir "scripts\download_torch_wheel.py") $WheelsDir

# 5. 先由本地完整 Wheel 安裝 torch 2.5.1+cu121，再一次安裝其餘全部依賴（直接命中 uv-cache，秒級完成）
Write-Host "`n[5/6] 安裝所有 Python 套件 (PyTorch 2.5.1+cu121 / ONNX Runtime GPU / SpeechBrain / FastAPI)..." -ForegroundColor Yellow
$LocalTorchWhl = Join-Path $WheelsDir "torch-2.5.1+cu121-cp310-cp310-win_amd64.whl"
& $UvExe pip install --python $VenvPython --no-deps $LocalTorchWhl
& $UvExe pip install --python $VenvPython --find-links $WheelsDir --index-strategy unsafe-best-match -r $ReqFile

# 確認未誤裝 CPU 版 onnxruntime 造成與 onnxruntime-gpu 衝突
Write-Host "[檢查] 確認僅保留 onnxruntime-gpu..." -ForegroundColor DarkGray
$PrevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $UvExe pip uninstall --python $VenvPython onnxruntime *> $null
$ErrorActionPreference = $PrevPref

# 清理 .tools\wheels 內已安裝完畢的 2.3 GiB 暫存 whl 釋放筆電磁碟空間
Remove-Item (Join-Path $WheelsDir "torch-2.5.1+cu121-cp310-cp310-win_amd64.whl") -Force -ErrorAction SilentlyContinue

# 6. 下載預訓練模型 (SpeechBrain ECAPA-TDNN + Causal GTCRN) 並匯出 FP16 ONNX + GPU 自檢
Write-Host "`n[6/6] 下載預訓練聲紋與因果降噪模型並執行 MX350 GPU 自檢..." -ForegroundColor Yellow
& $VenvPython (Join-Path $BackendDir "scripts\prepare_models.py")

Write-Host "`n============================================================" -ForegroundColor Green
Write-Host " 安裝完成！請雙擊 backend\start_backend.bat 啟動伺服器" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
