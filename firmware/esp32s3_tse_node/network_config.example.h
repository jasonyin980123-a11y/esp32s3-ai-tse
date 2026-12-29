#pragma once
#include <Arduino.h>
// ============================================================================
// 『聲』臨其『靜』—— 網路連線、伺服器端點與串流調校參數 (範例設定檔)
// 使用方式：
//   請將本檔案複製或重新命名為 `network_config.h`，再填入自己的 Wi-Fi 與 IP 後編譯燒錄。
// 提示：
//   1. ESP32-S3 僅支援 2.4GHz Wi-Fi (802.11 b/g/n)；筆電與手機可連同一台路由器
//      之 5GHz 頻段（同一區網子網段即可互通），但此處請填入 2.4GHz SSID。
//   2. 啟動 backend\start_backend.bat 後，將畫面顯示的筆電區域網 IPv4 填入
//      DEFAULT_SERVER_HOST（亦可在燒錄後直接透過序列埠指令即時修改並存於 NVS）。
// ============================================================================

// -------------------- 1. Wi-Fi 與 FastAPI 後端預設連線設定 --------------------
#define DEFAULT_WIFI_SSID       "YOUR_2.4GHZ_WIFI_SSID"
#define DEFAULT_WIFI_PASSWORD   "YOUR_WIFI_PASSWORD"
#define DEFAULT_SERVER_HOST     "192.168.1.100"
#define DEFAULT_SERVER_PORT     8000
#define DEFAULT_WS_PATH         "/ws/v1/esp32"

// Wi-Fi 連線與重連間隔 (ms)
#define WIFI_CONNECT_RETRY_MS   8000
#define WS_RECONNECT_INTERVAL_MS 2000

// RFC 6455 WebSocket 協定心跳 (對齊 start_backend.bat --ws-ping-interval 20)
#define WS_PING_INTERVAL_MS     15000
#define WS_PONG_TIMEOUT_MS      3000
#define WS_DISCONNECT_MISS_CNT  2

// 應用層 JSON 狀態同步心跳間隔 (1000ms 向 FastAPI 查詢 bypass / ai_denoise 模式)
#define APP_HEARTBEAT_INTERVAL_MS 1000

// -------------------- 2. PSRAM 緩衝與 Jitter Buffer 參數 --------------------
// 應用層 TX / RX Ring Buffer 皆配置於 8MB OPI PSRAM（I2S DMA 維持於內部 SRAM）
#define TX_RING_CHUNKS          16    // 16 * 640B = 10,240 Bytes (320ms 容量)
#define RX_RING_CHUNKS          16    // 16 * 640B = 10,240 Bytes (320ms 容量)

// 若 Wi-Fi 瞬時阻塞導致待傳送封包堆積，超過上限自動捨棄最舊音訊維持即時性
#define TX_MAX_BACKLOG_CHUNKS   3     // 60ms

// Core 1 播放端 Jitter Buffer 鎖定規範：2~3 個封包 (40ms~60ms)
#define DEFAULT_JITTER_PREFILL_CHUNKS  2  // 累積 2 個封包 (40ms) 啟動播放
#define DEFAULT_JITTER_MAX_CHUNKS      3  // 超過 3 個封包 (60ms) 裁切舊封包防止延遲膨脹
#define JITTER_MIN_LIMIT               1
#define JITTER_MAX_LIMIT               12

// I2S DMA 參數（維持於內部 SRAM，與 esp32s3_i2s_selftest 實測參數完全一致）
#define DMA_DESC_COUNT          4     // 4 組 DMA 描述子
#define DMA_FRAME_LEN           160   // 每組 160 frames (10ms)

// 欠載／恢復／裁切邊界線性淡入淡出長度（4ms = 64 samples，消除耳機爆音）
#define DAC_FADE_SAMPLES        64

// -------------------- 3. 開機提示音、燈號與診斷參數 --------------------
#define ENABLE_BOOT_TONE        1     // 1 = 開機播放 0.5s 500Hz 提示音；0 = 跳過直接進連線
#define BOOT_TONE_FREQ_HZ       500
#define BOOT_TONE_DURATION_MS   500
#define BOOT_TONE_AMPLITUDE     10000
#define BOOT_TONE_FADE_SAMPLES  160
#define DAC_PLL_LOCK_CHUNKS     5     // 開機前導 100ms 靜音鎖定 PCM5102A PLL

#define VOICE_RMS_THRESHOLD     350.0f // 說話語音活動門檻（驅動燈號亮度與 GPIO 2 LED）
#define VOICE_HOLD_CHUNKS       6      // 尾音保持 120ms
#define RGB_SWAP_RG             1      // 若個別副廠板紅綠顛倒，改為 1

// 序列埠監控遙測輸出週期 (ms)
#define STATUS_LOG_INTERVAL_MS  1000
