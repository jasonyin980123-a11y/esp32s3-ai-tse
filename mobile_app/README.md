# Mobile App — 『聲』臨其『靜』Flutter 聲紋註冊與 60fps 雙軌波形儀表板

負責 `5～10 秒` `16000 Hz / 16-bit Signed PCM / Mono WAV` 聲紋錄製上傳、模式切換（`bypass` / `ai_denoise`）、`AppLifecycleState` 前景自動重連與 **60fps 雙軌波形 / ΔSNR** 渲染；內建 **離線 Mock 模擬引擎**，無需硬體或後端即可完整驗收。

## 常用啟動與打包指令

### 1. 在 Windows 筆電用 Chrome 秒開預覽
```powershell
cd c:\esp32s3-ai-tse\mobile_app
flutter run -d chrome
```

### 2. 在你的 iPhone 17 透過同一個 Wi-Fi 預覽（Safari 行動網頁 / 加入主畫面）
```powershell
cd c:\esp32s3-ai-tse\mobile_app
flutter run -d web-server --web-hostname 0.0.0.0 --web-port 8080
```
啟動後，用 iPhone 17 打開 `http://<筆電區域網IP>:8080`，點選 Safari 下方分享鈕 ➔ **「加入主畫面」** 即可全螢幕操作（若於非 HTTPS 區域網測試，可直接點擊畫面中的「免麥克風：載入 6 秒測試聲紋體驗註冊」驗證全流程）。

### 3. 打包獨立安裝檔 `.apk`（傳給學校同學的 Android 手機安裝）
```powershell
cd c:\esp32s3-ai-tse\mobile_app
flutter build apk --release
```
輸出檔案位置：`mobile_app\build\app\outputs\flutter-apk\app-release.apk`
