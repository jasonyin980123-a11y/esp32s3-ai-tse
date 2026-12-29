/**
 * ============================================================================
 * 專題名稱：「『聲』臨其『靜』—— 基於 AI 聲紋辨識與 ESP32-S3 的即時通話降噪系統」
 * 模組名稱：雙核心 PSRAM WebSocket 即時音訊串流韌體 (esp32s3_tse_node.ino)
 * 適用階段：Phase 1 區域網 Bypass (< 50ms) ～ Phase 4 全系統端雲即時降噪 (< 100ms)
 *
 * 強制環境與燒錄設定 (Arduino IDE 2.x)：
 *   - 開發板核心　：Espressif esp32 2.0.14 或 2.0.17 穩定版（嚴禁升至 3.x）
 *   - 開發板選項　：ESP32S3 Dev Module
 *   - Flash Size　：16MB (128Mb)
 *   - PSRAM 選項　：OPI PSRAM（8MB；嚴禁讀寫或觸碰內部腳位 GPIO 33 ~ 37）
 *   - 指定第三方庫：WebSockets (Markus Sattler, 2.7.2)、ArduinoJson (Benoit Blanchon, 7.4.3)
 *
 * 雙核心與記憶體架構（100% 對齊 GEMINI.md 規範）：
 *   1. OPI PSRAM 應用層雙環形緩衝：
 *      - TX Ring Buffer (16 × 640B = 10,240B) 與 RX Ring Buffer (16 × 640B = 10,240B)
 *        配置於 8MB OPI PSRAM 並執行開機位元圖樣自檢；I2S DMA Buffer 嚴格維持於內部 SRAM。
 *   2. Core 0 音訊採集與發送：
 *      - micCaptureTask (Prio 10)：I2S0 (INMP441: GPIO 14/15/16) 讀取 20ms (320 samples)，
 *        執行 24-bit 右移 MIC_GAIN_SHIFT (15)、一階消直流與 int16 飽和夾限，寫入 PSRAM TX
 *        Ring Buffer 並以 Task Notification 零延遲喚醒網路任務。
 *      - wsClientTask (Prio 5)：關閉 Wi-Fi Modem Sleep (WIFI_PS_NONE) 確保低延遲，獨佔管理
 *        WebSocketsClient (WS /ws/v1/esp32)，自 PSRAM TX 取出 640 Bytes 原生 PCM 封包以零配置
 *        (zero-malloc) 就地遮罩傳送；並將回傳 640B 音訊封包寫入 PSRAM RX Ring Buffer，同時以
 *        ArduinoJson v7 執行 1Hz JSON 心跳同步後端 bypass / ai_denoise 狀態。
 *   3. Core 1 播放端 Jitter Buffer 與監控：
 *      - dacPlaybackTask (Prio 10)：維護 2~3 個封包 (40ms~60ms) Jitter Buffer，搭配 4ms
 *        邊界淡入淡出防爆音，將 640B 單聲道封包展開為 L/R 雙聲道寫入 I2S1 (PCM5102A: GPIO 17/18/21)。
 *      - loop() (Prio 1)：50Hz 更新 GPIO 48 WS2812 RGB 與 GPIO 2 狀態燈號、1Hz 輸出端到端 RTT
 *        與緩衝健康遙測，並支援序列埠 CLI 即時修改 Wi-Fi / 伺服器 IP / Jitter 並存入 NVS。
 * ============================================================================
 */

#include <Arduino.h>
#include <ArduinoJson.h>
#include <Preferences.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <driver/i2s.h>
#include <esp_heap_caps.h>
#include <esp_wifi.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "config.h"
#include "network_config.h"
#include "psram_ring_buffer.h"
#include "audio_hal.h"

// -------------------- 編譯期開發規範防呆鎖定 --------------------
#if defined(ESP_ARDUINO_VERSION_MAJOR) && (ESP_ARDUINO_VERSION_MAJOR >= 3)
#error "嚴禁使用 Arduino ESP32 3.x 核心！請於開發板管理員降級安裝 esp32 2.0.14 或 2.0.17 穩定版。"
#endif

#if defined(ARDUINOJSON_VERSION_MAJOR) && (ARDUINOJSON_VERSION_MAJOR < 7)
#error "請安裝 ArduinoJson 7.4.3 (v7) 以上版本以符合 GEMINI.md 規範！"
#endif

#define IS_FORBIDDEN_PSRAM_PIN(p) ((p) >= 33 && (p) <= 37)
static_assert(!IS_FORBIDDEN_PSRAM_PIN(I2S_MIC_SCK) && !IS_FORBIDDEN_PSRAM_PIN(I2S_MIC_WS) &&
              !IS_FORBIDDEN_PSRAM_PIN(I2S_MIC_SD)  && !IS_FORBIDDEN_PSRAM_PIN(I2S_DAC_BCK) &&
              !IS_FORBIDDEN_PSRAM_PIN(I2S_DAC_LCK) && !IS_FORBIDDEN_PSRAM_PIN(I2S_DAC_DIN) &&
              !IS_FORBIDDEN_PSRAM_PIN(LED_PIN)     && !IS_FORBIDDEN_PSRAM_PIN(RGB_PIN),
              "FATAL: GPIO 33~37 為 8MB OPI PSRAM 內部專用腳位，嚴禁操作！");
static_assert(SAMPLE_RATE == 16000 && CHUNK_SAMPLES == 320 && CHUNK_BYTES == 640,
              "FATAL: 統一音訊契約必須鎖定為 16000 Hz / 16-bit / Mono / 320 samples (640 Bytes)！");
static_assert(MIC_GAIN_SHIFT == 15, "FATAL: MIC_GAIN_SHIFT 必須鎖定為 15！");

// -------------------- 後端推論模式列舉 --------------------
enum BackendMode : uint8_t {
    BACKEND_MODE_UNKNOWN = 0,
    BACKEND_MODE_BYPASS = 1,
    BACKEND_MODE_AI_DENOISE = 2
};

// -------------------- 可持久化網路與串流設定 --------------------
struct NodeConfig {
    char wifi_ssid[64];
    char wifi_pass[64];
    char server_host[64];
    uint16_t server_port;
    char ws_path[64];
    uint8_t jitter_prefill;
    uint8_t jitter_max;
};

// -------------------- 1:1 封包 RTT 微秒級追蹤器 --------------------
struct RttTracker {
    static constexpr uint32_t CAP = 32;
    uint32_t sent_us[CAP] = {};
    uint32_t head = 0;
    uint32_t tail = 0;

    float win_sum_ms = 0.0f;
    float win_max_ms = 0.0f;
    float last_ms = 0.0f;
    uint32_t win_count = 0;

    void reset() {
        head = 0;
        tail = 0;
        win_sum_ms = 0.0f;
        win_max_ms = 0.0f;
        last_ms = 0.0f;
        win_count = 0;
    }

    void recordTx(uint32_t now_us) {
        if ((head - tail) >= CAP) {
            tail++;
        }
        sent_us[head % CAP] = now_us;
        head++;
    }

    void recordRx(uint32_t now_us) {
        if ((head - tail) == 0) {
            return;
        }
        uint32_t t0 = sent_us[tail % CAP];
        tail++;

        uint32_t dt_us = now_us - t0;
        float rtt_ms = (float)dt_us * 0.001f;
        if (rtt_ms >= 0.0f && rtt_ms <= 2000.0f) {
            last_ms = rtt_ms;
            win_sum_ms += rtt_ms;
            if (rtt_ms > win_max_ms) {
                win_max_ms = rtt_ms;
            }
            win_count++;
        } else {
            // 若異常逾時導致對齊失準，立即清空佇列重新同步
            head = tail;
        }
    }

    void consumeWindow(float& avg_out, float& max_out, float& last_out, uint32_t& cnt_out) {
        cnt_out = win_count;
        avg_out = (win_count > 0) ? (win_sum_ms / (float)win_count) : 0.0f;
        max_out = win_max_ms;
        last_out = last_ms;
        win_sum_ms = 0.0f;
        win_max_ms = 0.0f;
        win_count = 0;
    }
};

// -------------------- 內部 SRAM 音訊任務靜態緩衝區 --------------------
static int32_t s_mic_raw_buf[CHUNK_SAMPLES];        // Core 0: I2S0 原始 32-bit 緩衝
static int16_t s_mic_mono_buf[CHUNK_SAMPLES];       // Core 0: 轉換後 640B 單聲道封包
static uint8_t s_ws_tx_buf[CHUNK_BYTES];            // Core 0: WebSocket 傳送緩衝 (就地遮罩零 malloc)
static uint8_t s_rx_partial_buf[CHUNK_BYTES];       // Core 0: WebSocket 分片封包重組緩衝
static size_t  s_rx_partial_len = 0;
static bool    s_in_bin_fragment = false;

static int16_t s_dac_mono_buf[CHUNK_SAMPLES];       // Core 1: 待播放 640B 單聲道封包
static int16_t s_dac_fade_buf[CHUNK_SAMPLES];       // Core 1: 欠載平滑淡出靜音緩衝
static int16_t s_dac_stereo_buf[CHUNK_SAMPLES * 2]; // Core 1: L/R 雙聲道交錯緩衝
static int16_t s_zero_mono_buf[CHUNK_SAMPLES];      // 全零靜音封包

// -------------------- 8MB OPI PSRAM 雙環形緩衝區 --------------------
static PsramChunkRingBuffer s_tx_rb;                // Core 0 Mic -> Core 0 WS TX
static PsramChunkRingBuffer s_rx_rb;                // Core 0 WS RX -> Core 1 DAC Jitter Buffer

// -------------------- 跨核共享設定與即時狀態 --------------------
static Preferences s_prefs;
static portMUX_TYPE s_cfg_mux   = portMUX_INITIALIZER_UNLOCKED;
static portMUX_TYPE s_stats_mux = portMUX_INITIALIZER_UNLOCKED;

static NodeConfig s_cfg = {};
static volatile bool s_wifi_reconfig_req = false;
static volatile bool s_ws_reconfig_req   = false;
static volatile bool s_local_loopback    = false;

static TaskHandle_t s_ws_task_handle = nullptr;
static WebSocketsClient s_ws;

static int32_t s_dc_offset_q8 = 0;

static volatile bool s_wifi_connected = false;
static volatile bool s_wifi_configured = false;
static volatile int32_t s_wifi_rssi = 0;
static char s_local_ip_str[20] = "0.0.0.0";

static volatile bool s_ws_connected = false;
static volatile uint8_t s_backend_mode = BACKEND_MODE_UNKNOWN;
static volatile bool s_backend_enrolled = false;
static volatile bool s_send_heartbeat_now = false;
static volatile uint32_t s_hb_sent_us = 0;
static volatile bool s_hb_pending = false;
static volatile float s_hb_rtt_ms = 0.0f;

static RttTracker s_rtt;
static volatile float s_latest_mic_rms = 0.0f;
static volatile int32_t s_latest_mic_peak = 0;
static volatile float s_latest_dac_rms = 0.0f;
static volatile uint32_t s_flatline_chunks = 0;
static volatile uint32_t s_tx_chunks_total = 0;
static volatile uint32_t s_rx_chunks_total = 0;
static volatile uint32_t s_ws_tx_fail_cnt = 0;
static volatile uint32_t s_ws_err_cnt = 0;
static volatile uint32_t s_ws_reconnect_cnt = 0;

// -------------------- LED 與序列埠 CLI 狀態 (Core 1 loop 專用) --------------------
static uint8_t s_last_r = 255, s_last_g = 255, s_last_b = 255;
static uint8_t s_voice_hold_cnt = 0;
static uint32_t s_last_log_ms = 0;
static uint32_t s_prev_tx_total = 0;
static uint32_t s_prev_rx_total = 0;
static char s_cli_line[192];
static size_t s_cli_pos = 0;

// ============================================================================
// 輔助函式：安全更新 GPIO 48 WS2812 RGB 燈號（僅顏色變化時觸發 RMT）
// ============================================================================
static inline void setStatusRGB(uint8_t r, uint8_t g, uint8_t b) {
    if (r == s_last_r && g == s_last_g && b == s_last_b) {
        return;
    }
    s_last_r = r;
    s_last_g = g;
    s_last_b = b;

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
#if RGB_SWAP_RG
    neopixelWrite(RGB_PIN, g, r, b);
#else
    neopixelWrite(RGB_PIN, r, g, b);
#endif
#pragma GCC diagnostic pop
}

// ============================================================================
// 輔助函式：字串安全複製、預設值雜湊與未設定偵測
// ============================================================================
static void copyStrSafe(char* dst, size_t dst_size, const char* src) {
    if (dst == nullptr || dst_size == 0) {
        return;
    }
    if (src == nullptr) {
        dst[0] = '\0';
        return;
    }
    strncpy(dst, src, dst_size - 1);
    dst[dst_size - 1] = '\0';
}

static uint32_t fnv1aUpdate(uint32_t h, const char* s) {
    if (s == nullptr) return h;
    while (*s) {
        h ^= (uint8_t)(*s++);
        h *= 16777619UL;
    }
    h ^= 0xFFU;
    h *= 16777619UL;
    return h;
}

static uint32_t computeDefaultConfigHash() {
    uint32_t h = 2166136261UL;
    h = fnv1aUpdate(h, DEFAULT_WIFI_SSID);
    h = fnv1aUpdate(h, DEFAULT_WIFI_PASSWORD);
    h = fnv1aUpdate(h, DEFAULT_SERVER_HOST);
    h = fnv1aUpdate(h, DEFAULT_WS_PATH);
    h ^= (uint32_t)DEFAULT_SERVER_PORT;
    h *= 16777619UL;
    return h;
}

static bool isPlaceholderSsid(const char* ssid) {
    if (ssid == nullptr || ssid[0] == '\0') {
        return true;
    }
    return (strcmp(ssid, "YOUR_24GHZ_WIFI_SSID") == 0) ||
           (strcmp(ssid, "YOUR_WIFI_SSID") == 0);
}

static void populateDefaultConfig(NodeConfig& out) {
    memset(&out, 0, sizeof(out));
    copyStrSafe(out.wifi_ssid, sizeof(out.wifi_ssid), DEFAULT_WIFI_SSID);
    copyStrSafe(out.wifi_pass, sizeof(out.wifi_pass), DEFAULT_WIFI_PASSWORD);
    copyStrSafe(out.server_host, sizeof(out.server_host), DEFAULT_SERVER_HOST);
    out.server_port    = DEFAULT_SERVER_PORT;
    copyStrSafe(out.ws_path, sizeof(out.ws_path), DEFAULT_WS_PATH);
    out.jitter_prefill = DEFAULT_JITTER_PREFILL_CHUNKS;
    out.jitter_max     = DEFAULT_JITTER_MAX_CHUNKS;
}

static void saveConfigToNvs(const NodeConfig& cfg, uint32_t def_hash) {
    if (!s_prefs.begin("tse_node", false)) {
        Serial.println("[WARN] Failed to open NVS namespace 'tse_node' for writing.");
        return;
    }
    s_prefs.putUInt("def_hash", def_hash);
    s_prefs.putString("ssid", cfg.wifi_ssid);
    s_prefs.putString("pass", cfg.wifi_pass);
    s_prefs.putString("host", cfg.server_host);
    s_prefs.putUShort("port", cfg.server_port);
    s_prefs.putString("path", cfg.ws_path);
    s_prefs.putUChar("j_pre", cfg.jitter_prefill);
    s_prefs.putUChar("j_max", cfg.jitter_max);
    s_prefs.end();
}

static void loadConfigFromNvs() {
    NodeConfig loaded;
    populateDefaultConfig(loaded);
    const uint32_t cur_def_hash = computeDefaultConfigHash();

    if (s_prefs.begin("tse_node", false)) {
        const uint32_t stored_hash = s_prefs.getUInt("def_hash", 0);
        if (stored_hash != cur_def_hash) {
            // 若使用者在 Arduino IDE 修改 network_config.h 並重新燒錄，自動套用新預設值
            s_prefs.end();
            saveConfigToNvs(loaded, cur_def_hash);
            Serial.println("[CFG]  Applied compile-time defaults from network_config.h (saved to NVS).");
        } else {
            String ssid = s_prefs.getString("ssid", DEFAULT_WIFI_SSID);
            String pass = s_prefs.getString("pass", DEFAULT_WIFI_PASSWORD);
            String host = s_prefs.getString("host", DEFAULT_SERVER_HOST);
            String path = s_prefs.getString("path", DEFAULT_WS_PATH);
            uint16_t port = s_prefs.getUShort("port", DEFAULT_SERVER_PORT);
            uint8_t j_pre = s_prefs.getUChar("j_pre", DEFAULT_JITTER_PREFILL_CHUNKS);
            uint8_t j_max = s_prefs.getUChar("j_max", DEFAULT_JITTER_MAX_CHUNKS);
            s_prefs.end();

            copyStrSafe(loaded.wifi_ssid, sizeof(loaded.wifi_ssid), ssid.c_str());
            copyStrSafe(loaded.wifi_pass, sizeof(loaded.wifi_pass), pass.c_str());
            copyStrSafe(loaded.server_host, sizeof(loaded.server_host), host.c_str());
            copyStrSafe(loaded.ws_path, sizeof(loaded.ws_path), path.c_str());
            loaded.server_port = (port > 0) ? port : DEFAULT_SERVER_PORT;

            if (j_pre < JITTER_MIN_LIMIT) j_pre = JITTER_MIN_LIMIT;
            if (j_pre > JITTER_MAX_LIMIT) j_pre = JITTER_MAX_LIMIT;
            if (j_max < j_pre) j_max = j_pre;
            if (j_max > JITTER_MAX_LIMIT) j_max = JITTER_MAX_LIMIT;
            loaded.jitter_prefill = j_pre;
            loaded.jitter_max     = j_max;
            Serial.println("[CFG]  Loaded persisted runtime config from NVS.");
        }
    }

    portENTER_CRITICAL(&s_cfg_mux);
    s_cfg = loaded;
    portEXIT_CRITICAL(&s_cfg_mux);

    s_wifi_configured = !isPlaceholderSsid(loaded.wifi_ssid);
}

static NodeConfig snapshotConfig() {
    NodeConfig copy;
    portENTER_CRITICAL(&s_cfg_mux);
    copy = s_cfg;
    portEXIT_CRITICAL(&s_cfg_mux);
    return copy;
}

static float computePcm16Rms(const int16_t* samples, int count) {
    if (samples == nullptr || count <= 0) {
        return 0.0f;
    }
    uint64_t sum_sq = 0;
    for (int i = 0; i < count; ++i) {
        int32_t s = (int32_t)samples[i];
        sum_sq += (uint64_t)((int64_t)s * (int64_t)s);
    }
    return sqrtf((float)sum_sq / (float)count);
}

static void resetStreamingPipelines() {
    s_tx_rb.reset();
    s_rx_rb.reset();
    s_rx_partial_len = 0;
    s_in_bin_fragment = false;

    portENTER_CRITICAL(&s_stats_mux);
    s_rtt.reset();
    s_hb_pending = false;
    s_latest_dac_rms = 0.0f;
    portEXIT_CRITICAL(&s_stats_mux);
}

// ============================================================================
// Core 0：處理接收自 FastAPI 之二進位音訊流（支援完整 640B、多包合併與分片重組）
// ============================================================================
static void pushCompleteRxChunk(const uint8_t* chunk_640b, uint32_t now_us) {
    s_rx_rb.push(chunk_640b);

    portENTER_CRITICAL(&s_stats_mux);
    s_rtt.recordRx(now_us);
    s_rx_chunks_total++;
    portEXIT_CRITICAL(&s_stats_mux);
}

static void ingestRxAudioBytes(const uint8_t* data, size_t length) {
    if (data == nullptr || length == 0) {
        return;
    }
    const uint32_t now_us = micros();

    // 最常見高速路徑：單一完整 640 Bytes 封包直寫 PSRAM RX Ring Buffer（零額外複製）
    if (s_rx_partial_len == 0 && length == CHUNK_BYTES) {
        pushCompleteRxChunk(data, now_us);
        return;
    }

    size_t offset = 0;

    // 若先前有未滿 640B 的殘餘分片，優先補齊
    if (s_rx_partial_len > 0) {
        size_t need = CHUNK_BYTES - s_rx_partial_len;
        size_t take = (length < need) ? length : need;
        memcpy(s_rx_partial_buf + s_rx_partial_len, data, take);
        s_rx_partial_len += take;
        offset += take;

        if (s_rx_partial_len == CHUNK_BYTES) {
            pushCompleteRxChunk(s_rx_partial_buf, now_us);
            s_rx_partial_len = 0;
        }
    }

    // 處理剩餘的完整 640B 區塊
    while ((length - offset) >= CHUNK_BYTES) {
        pushCompleteRxChunk(data + offset, now_us);
        offset += CHUNK_BYTES;
    }

    // 暫存不滿 640B 的尾段分片
    size_t remain = length - offset;
    if (remain > 0) {
        memcpy(s_rx_partial_buf, data + offset, remain);
        s_rx_partial_len = remain;
    }
}

// ============================================================================
// Core 0：WebSocket 事件回呼（於 wsClientTask 內呼叫，100% 單執行緒安全）
// ============================================================================
static void onWebSocketEvent(WStype_t type, uint8_t* payload, size_t length) {
    switch (type) {
        case WStype_DISCONNECTED: {
            bool was_conn = s_ws_connected;
            s_ws_connected = false;
            s_backend_mode = BACKEND_MODE_UNKNOWN;
            s_backend_enrolled = false;
            resetStreamingPipelines();
            if (was_conn) {
                s_ws_reconnect_cnt++;
                Serial.println("[WS]   Disconnected from FastAPI server. Auto-reconnecting...");
            }
            break;
        }

        case WStype_CONNECTED: {
            resetStreamingPipelines();
            s_ws_connected = true;
            s_backend_mode = BACKEND_MODE_BYPASS;
            s_send_heartbeat_now = true;
            NodeConfig cfg = snapshotConfig();
            Serial.printf("[WS]   Connected! Endpoint: ws://%s:%u%s\n",
                          cfg.server_host,
                          (unsigned int)cfg.server_port,
                          cfg.ws_path);
            break;
        }

        case WStype_BIN: {
            s_in_bin_fragment = false;
            ingestRxAudioBytes(payload, length);
            break;
        }

        case WStype_FRAGMENT_BIN_START: {
            s_in_bin_fragment = true;
            ingestRxAudioBytes(payload, length);
            break;
        }

        case WStype_FRAGMENT: {
            if (s_in_bin_fragment) {
                ingestRxAudioBytes(payload, length);
            }
            break;
        }

        case WStype_FRAGMENT_FIN: {
            if (s_in_bin_fragment) {
                ingestRxAudioBytes(payload, length);
                s_in_bin_fragment = false;
            }
            break;
        }

        case WStype_TEXT: {
            if (payload == nullptr || length == 0) {
                break;
            }
            JsonDocument doc;
            DeserializationError err = deserializeJson(doc, payload, length);
            if (err) {
                break;
            }

            const char* msg_type = doc["type"] | "";
            if (strcmp(msg_type, "ack") == 0) {
                const char* mode_str = doc["mode"] | "bypass";
                bool enrolled = doc["enrolled"] | false;
                uint8_t new_mode = (strcmp(mode_str, "ai_denoise") == 0)
                                       ? BACKEND_MODE_AI_DENOISE
                                       : BACKEND_MODE_BYPASS;

                uint8_t prev_mode = s_backend_mode;
                bool prev_enrolled = s_backend_enrolled;
                s_backend_mode = new_mode;
                s_backend_enrolled = enrolled;

                if (s_hb_pending) {
                    uint32_t dt_us = micros() - s_hb_sent_us;
                    s_hb_rtt_ms = (float)dt_us * 0.001f;
                    s_hb_pending = false;
                }

                if (prev_mode != new_mode || prev_enrolled != enrolled) {
                    Serial.printf("[SYNC] Backend state -> Mode: %s | Voiceprint: %s\n",
                                  (new_mode == BACKEND_MODE_AI_DENOISE) ? "AI_DENOISE" : "BYPASS",
                                  enrolled ? "ENROLLED" : "NOT_ENROLLED");
                }
            }
            break;
        }

        case WStype_ERROR: {
            s_ws_err_cnt++;
            break;
        }

        case WStype_PING:
        case WStype_PONG:
        default:
            break;
    }
}

// ============================================================================
// Core 0：傳送 1Hz JSON 心跳同步後端 bypass / ai_denoise 狀態 (ArduinoJson v7)
// ============================================================================
static void sendJsonHeartbeat() {
    JsonDocument doc;
    doc["type"] = "heartbeat";
    doc["uptime_ms"] = millis();
    doc["rssi"] = (int32_t)s_wifi_rssi;
    doc["rx_buf"] = s_rx_rb.available();
    doc["tx_buf"] = s_tx_rb.available();

    float last_rtt = 0.0f;
    portENTER_CRITICAL(&s_stats_mux);
    last_rtt = s_rtt.last_ms;
    portEXIT_CRITICAL(&s_stats_mux);
    doc["rtt_ms"] = (int)(last_rtt + 0.5f);

    char json_buf[192];
    size_t len = serializeJson(doc, json_buf, sizeof(json_buf));
    if (len > 0 && len < sizeof(json_buf)) {
        s_hb_sent_us = micros();
        s_hb_pending = true;
        s_ws.sendTXT(json_buf, len);
    }
}

// ============================================================================
// Core 0 專職任務 A (Prio 10)：I2S0 麥克風採集 ➔ 右移 15 位元與夾限 ➔ PSRAM TX
// ============================================================================
static void micCaptureTask(void* param) {
    (void)param;
    size_t bytes_read = 0;

    while (true) {
        esp_err_t err = i2s_read(I2S_MIC_PORT,
                                 s_mic_raw_buf,
                                 sizeof(s_mic_raw_buf),
                                 &bytes_read,
                                 portMAX_DELAY);
        if (err != ESP_OK || bytes_read == 0) {
            continue;
        }

        const int samples_read = bytes_read / sizeof(int32_t);
        if (samples_read <= 0) {
            continue;
        }

        uint64_t sum_sq  = 0;
        int32_t peak_abs = 0;
        int32_t raw_min  = s_mic_raw_buf[0];
        int32_t raw_max  = s_mic_raw_buf[0];

        for (int i = 0; i < samples_read; ++i) {
            int32_t raw = s_mic_raw_buf[i];
            if (raw < raw_min) raw_min = raw;
            if (raw > raw_max) raw_max = raw;

            // 依 GEMINI.md 規範：24-bit 右移 MIC_GAIN_SHIFT (15) + 一階消直流 + int16 飽和夾限
            int32_t shifted = raw >> MIC_GAIN_SHIFT;
            s_dc_offset_q8 += ((shifted << 8) - s_dc_offset_q8) >> 9;
            int32_t centered = shifted - (s_dc_offset_q8 >> 8);

            int16_t pcm16 = clampInt16(centered);
            s_mic_mono_buf[i] = pcm16;

            int32_t abs_val = (pcm16 < 0) ? -(int32_t)pcm16 : (int32_t)pcm16;
            if (abs_val > peak_abs) {
                peak_abs = abs_val;
            }
            sum_sq += (uint64_t)((int64_t)pcm16 * (int64_t)pcm16);
        }

        for (int i = samples_read; i < CHUNK_SAMPLES; ++i) {
            s_mic_mono_buf[i] = 0;
        }

        float chunk_rms = sqrtf((float)sum_sq / (float)samples_read);
        bool is_flatline = (raw_min == raw_max);

        portENTER_CRITICAL(&s_stats_mux);
        s_latest_mic_rms  = chunk_rms;
        s_latest_mic_peak = peak_abs;
        if (is_flatline) {
            s_flatline_chunks++;
        } else {
            s_flatline_chunks = 0;
        }
        portEXIT_CRITICAL(&s_stats_mux);

        if (s_local_loopback) {
            // 離線本地硬體直通除錯模式：繞過網路直接推入 PSRAM RX 緩衝
            s_rx_rb.push(s_mic_mono_buf);
        } else if (s_ws_connected) {
            // 正常端雲串流模式：推入 PSRAM TX Ring Buffer 並即時喚醒 Core 0 WebSocket 任務
            s_tx_rb.push(s_mic_mono_buf);
            if (s_ws_task_handle != nullptr) {
                xTaskNotifyGive(s_ws_task_handle);
            }
        }
    }
}

// ============================================================================
// Core 0 專職任務 B (Prio 5)：Wi-Fi 低延遲連線與 WebSocket 640B 雙向封包收發
// ============================================================================
static void wsClientTask(void* param) {
    (void)param;

    bool ws_started = false;
    bool was_wifi_up = false;
    bool warned_placeholder = false;
    uint32_t last_wifi_attempt_ms = 0;
    uint32_t last_rssi_poll_ms = 0;
    uint32_t last_hb_ms = 0;

    WiFi.mode(WIFI_STA);
    WiFi.persistent(false);
    WiFi.setAutoReconnect(true);
    WiFi.setSleep(false);
    esp_wifi_set_ps(WIFI_PS_NONE);

    while (true) {
        // 1. 處理來自序列埠 CLI 的執行期熱重載請求（安全於 Core 0 執行）
        if (s_wifi_reconfig_req) {
            s_wifi_reconfig_req = false;
            s_ws_reconfig_req = false;
            if (ws_started) {
                s_ws.disconnect();
                ws_started = false;
            }
            s_ws_connected = false;
            s_wifi_connected = false;
            was_wifi_up = false;
            warned_placeholder = false;
            resetStreamingPipelines();
            WiFi.disconnect(false);
            last_wifi_attempt_ms = 0; // 立即重連
            vTaskDelay(pdMS_TO_TICKS(100));
        } else if (s_ws_reconfig_req) {
            s_ws_reconfig_req = false;
            if (ws_started) {
                s_ws.disconnect();
                ws_started = false;
            }
            s_ws_connected = false;
            resetStreamingPipelines();
            vTaskDelay(pdMS_TO_TICKS(50));
        }

        // 2. 若切換至本地硬體直通除錯模式，先安全斷開 WS 以釋放佇列
        if (s_local_loopback) {
            if (ws_started) {
                s_ws.disconnect();
                ws_started = false;
                s_ws_connected = false;
                s_tx_rb.reset();
            }
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }

        NodeConfig cfg = snapshotConfig();
        const bool ssid_valid = !isPlaceholderSsid(cfg.wifi_ssid);
        s_wifi_configured = ssid_valid;

        if (!ssid_valid) {
            if (!warned_placeholder) {
                warned_placeholder = true;
                Serial.println("[WIFI] Wi-Fi SSID 尚未設定！請修改 network_config.h 重新燒錄，或直接於序列埠輸入：");
                Serial.println("       wifi <2.4GHz_SSID> <PASSWORD>");
                Serial.println("       server <LAPTOP_IPv4> 8000");
            }
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }

        // 3. Wi-Fi STA 狀態管理與斷線重連
        const uint32_t now_ms = millis();
        const bool wifi_up = (WiFi.status() == WL_CONNECTED);

        if (!wifi_up) {
            if (was_wifi_up) {
                was_wifi_up = false;
                s_wifi_connected = false;
                s_wifi_rssi = 0;
                portENTER_CRITICAL(&s_stats_mux);
                copyStrSafe(s_local_ip_str, sizeof(s_local_ip_str), "0.0.0.0");
                portEXIT_CRITICAL(&s_stats_mux);
                Serial.println("[WIFI] Connection lost! Reconnecting...");
            }
            if (ws_started) {
                s_ws.disconnect();
                ws_started = false;
                s_ws_connected = false;
                resetStreamingPipelines();
            }

            if (last_wifi_attempt_ms == 0 || (now_ms - last_wifi_attempt_ms) >= WIFI_CONNECT_RETRY_MS) {
                last_wifi_attempt_ms = now_ms;
                Serial.printf("[WIFI] Connecting to 2.4GHz SSID '%s' ...\n", cfg.wifi_ssid);
                WiFi.mode(WIFI_STA);
                WiFi.begin(cfg.wifi_ssid, cfg.wifi_pass);
                WiFi.setSleep(false);
                esp_wifi_set_ps(WIFI_PS_NONE);
            }

            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }

        // Wi-Fi 剛連上時強制鎖定 WIFI_PS_NONE 並快取 IP / RSSI
        if (!was_wifi_up) {
            was_wifi_up = true;
            s_wifi_connected = true;
            WiFi.setSleep(false);
            esp_wifi_set_ps(WIFI_PS_NONE);

            IPAddress ip = WiFi.localIP();
            int32_t rssi = WiFi.RSSI();
            s_wifi_rssi = rssi;
            portENTER_CRITICAL(&s_stats_mux);
            snprintf(s_local_ip_str, sizeof(s_local_ip_str), "%u.%u.%u.%u",
                     ip[0], ip[1], ip[2], ip[3]);
            portEXIT_CRITICAL(&s_stats_mux);

            Serial.printf("[WIFI] Connected! IP=%s | RSSI=%d dBm | PowerSave=OFF (WIFI_PS_NONE)\n",
                          s_local_ip_str, (int)rssi);
        } else if (now_ms - last_rssi_poll_ms >= 500) {
            last_rssi_poll_ms = now_ms;
            s_wifi_rssi = WiFi.RSSI();
        }

        // 4. 啟動 WebSocket 連線 (ws://<server_host>:<server_port>/ws/v1/esp32)
        if (!ws_started) {
            s_ws.onEvent(onWebSocketEvent);
            s_ws.setReconnectInterval(WS_RECONNECT_INTERVAL_MS);
            s_ws.enableHeartbeat(WS_PING_INTERVAL_MS, WS_PONG_TIMEOUT_MS, WS_DISCONNECT_MISS_CNT);
            s_ws.begin(cfg.server_host, cfg.server_port, cfg.ws_path);
            ws_started = true;
            Serial.printf("[WS]   Connecting to ws://%s:%u%s ...\n",
                          cfg.server_host, (unsigned int)cfg.server_port, cfg.ws_path);
        }

        // 5. 推動 WebSocket RX 接收與協定狀態機
        s_ws.loop();

        // 6. 若已連線，立即排空 PSRAM TX Ring Buffer 並發送 640B 原生二進位 PCM 封包
        if (s_ws_connected) {
            // 若 Wi-Fi 短暫卡頓導致發送佇列堆積 > 60ms，裁切舊封包僅送最新語音
            s_tx_rb.trimOldest(TX_MAX_BACKLOG_CHUNKS, 1);

            for (int burst = 0; burst < 2 && s_ws_connected; ++burst) {
                if (!s_tx_rb.pop(s_ws_tx_buf)) {
                    break;
                }

                const uint32_t tx_us = micros();
                // 傳入非 const uint8_t* 讓 WebSocketsClient 就地遮罩，達成每 20ms 零 malloc 配置
                bool ok = s_ws.sendBIN(s_ws_tx_buf, CHUNK_BYTES);
                if (ok) {
                    portENTER_CRITICAL(&s_stats_mux);
                    s_rtt.recordTx(tx_us);
                    s_tx_chunks_total++;
                    portEXIT_CRITICAL(&s_stats_mux);
                } else {
                    s_ws_tx_fail_cnt++;
                }

                // 發送後立刻推動一次 loop()，第一時間收下 < 2ms Bypass 回傳封包
                s_ws.loop();
            }

            // 定期 1Hz 傳送 JSON 心跳，同步後端 bypass / ai_denoise 與聲紋註冊狀態
            const uint32_t hb_now = millis();
            if (s_send_heartbeat_now || (hb_now - last_hb_ms >= APP_HEARTBEAT_INTERVAL_MS)) {
                s_send_heartbeat_now = false;
                last_hb_ms = hb_now;
                sendJsonHeartbeat();
                s_ws.loop();
            }
        }

        // 7. 若 TX 尚有待送資料立刻繼續，否則進入最多 1ms 通知等待（兼顧次毫秒喚醒、1ms RX 輪詢與 IDLE0 餵狗）
        if (s_tx_rb.available() == 0) {
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(1));
        }
    }
}

// ============================================================================
// Core 1 專職任務 (Prio 10)：維護 2~3 個封包 (40ms~60ms) Jitter Buffer 並寫入 I2S1
// ============================================================================
static void dacPlaybackTask(void* param) {
    (void)param;

    bool was_playing = false;
    int16_t last_sample = 0;

    while (true) {
        uint8_t prefill = DEFAULT_JITTER_PREFILL_CHUNKS;
        uint8_t max_chunks = DEFAULT_JITTER_MAX_CHUNKS;
        portENTER_CRITICAL(&s_cfg_mux);
        prefill    = s_cfg.jitter_prefill;
        max_chunks = s_cfg.jitter_max;
        portEXIT_CRITICAL(&s_cfg_mux);

        bool trimmed = false;
        bool has_chunk = s_rx_rb.popJittered(s_dac_mono_buf,
                                             prefill,
                                             max_chunks,
                                             trimmed);

        if (has_chunk) {
            if (!was_playing) {
                // 自靜音／欠載恢復播放：4ms (64 samples) 線性淡入消除爆音
                for (int i = 0; i < DAC_FADE_SAMPLES; ++i) {
                    int32_t s = ((int32_t)s_dac_mono_buf[i] * i) / DAC_FADE_SAMPLES;
                    s_dac_mono_buf[i] = (int16_t)s;
                }
            } else if (trimmed) {
                // Jitter 裁切舊封包邊界：2ms (32 samples) 平滑過渡銜接上一取樣點
                const int blend_n = DAC_FADE_SAMPLES / 2;
                for (int i = 0; i < blend_n; ++i) {
                    int32_t a = (int32_t)last_sample * (blend_n - i);
                    int32_t b = (int32_t)s_dac_mono_buf[i] * i;
                    s_dac_mono_buf[i] = (int16_t)((a + b) / blend_n);
                }
            }

            float dac_rms = computePcm16Rms(s_dac_mono_buf, CHUNK_SAMPLES);
            portENTER_CRITICAL(&s_stats_mux);
            s_latest_dac_rms = dac_rms;
            portEXIT_CRITICAL(&s_stats_mux);

            last_sample = s_dac_mono_buf[CHUNK_SAMPLES - 1];
            was_playing = true;
            writeMonoChunkToDac(s_dac_mono_buf, s_dac_stereo_buf);
        } else {
            if (was_playing) {
                // 剛進入欠載或斷線：4ms 線性淡出至 0 消除耳機啵聲
                for (int i = 0; i < DAC_FADE_SAMPLES; ++i) {
                    int32_t s = ((int32_t)last_sample * (DAC_FADE_SAMPLES - 1 - i)) / DAC_FADE_SAMPLES;
                    s_dac_fade_buf[i] = (int16_t)s;
                }
                memset(&s_dac_fade_buf[DAC_FADE_SAMPLES],
                       0,
                       (size_t)(CHUNK_SAMPLES - DAC_FADE_SAMPLES) * sizeof(int16_t));
                was_playing = false;
                last_sample = 0;

                portENTER_CRITICAL(&s_stats_mux);
                s_latest_dac_rms = 0.0f;
                portEXIT_CRITICAL(&s_stats_mux);

                writeMonoChunkToDac(s_dac_fade_buf, s_dac_stereo_buf);
            } else {
                // 持續輸出靜音封包，維持 I2S1 DMA 與 PCM5102A PLL 時脈鎖定
                writeMonoChunkToDac(s_zero_mono_buf, s_dac_stereo_buf);
            }
        }
    }
}

// ============================================================================
// Core 1：序列埠互動式設定與診斷 CLI (115200 baud，支援熱切換免重燒錄)
// ============================================================================
static void printCliHelp() {
    Serial.println("-------------------- Serial CLI Commands (115200) --------------------");
    Serial.println("  help                        : 顯示指令說明");
    Serial.println("  status                      : 顯示完整網路、後端模式、PSRAM 與 RTT 狀態");
    Serial.println("  wifi <ssid> [password]      : 設定 2.4GHz Wi-Fi 並存入 NVS 立即重連");
    Serial.println("  ssid <wifi_ssid>            : 單獨設定含空白之 Wi-Fi SSID 並存入 NVS");
    Serial.println("  pass <wifi_password>        : 單獨設定含空白之 Wi-Fi 密碼並存入 NVS");
    Serial.println("  server <host_ip> [port]     : 設定 FastAPI 筆電 IP 與埠號 (預設 8000)");
    Serial.println("  jitter <prefill> <max>      : 調整 Jitter Buffer (預設 2 3 = 40~60ms)");
    Serial.println("  loopback <on|off>           : 切換本地硬體直通除錯模式 (免 Wi-Fi 驗收)");
    Serial.println("  resetcfg                    : 清除 NVS 還原 network_config.h 預設值");
    Serial.println("  reboot                      : 重新啟動 ESP32-S3");
    Serial.println("----------------------------------------------------------------------");
}

static void printFullStatus() {
    NodeConfig cfg = snapshotConfig();
    uint32_t tx_avail, tx_ovf, tx_und, tx_trim;
    uint32_t rx_avail, rx_ovf, rx_und, rx_trim;
    s_tx_rb.getStats(tx_avail, tx_ovf, tx_und, tx_trim);
    s_rx_rb.getStats(rx_avail, rx_ovf, rx_und, rx_trim);

    char ip_copy[20];
    float mic_rms, dac_rms, last_rtt;
    int32_t mic_peak;
    uint32_t tx_tot, rx_tot;
    portENTER_CRITICAL(&s_stats_mux);
    copyStrSafe(ip_copy, sizeof(ip_copy), s_local_ip_str);
    mic_rms  = s_latest_mic_rms;
    dac_rms  = s_latest_dac_rms;
    mic_peak = s_latest_mic_peak;
    last_rtt = s_rtt.last_ms;
    tx_tot   = s_tx_chunks_total;
    rx_tot   = s_rx_chunks_total;
    portEXIT_CRITICAL(&s_stats_mux);

    const char* mode_str = "UNKNOWN";
    if (s_local_loopback) {
        mode_str = "LOCAL_LOOPBACK";
    } else if (s_backend_mode == BACKEND_MODE_AI_DENOISE) {
        mode_str = "AI_DENOISE";
    } else if (s_backend_mode == BACKEND_MODE_BYPASS) {
        mode_str = "BYPASS";
    }

    Serial.println("====================== ESP32-S3 TSE Node Status ======================");
    Serial.printf("  Wi-Fi    : %s | SSID='%s' | IP=%s | RSSI=%d dBm\n",
                  s_wifi_connected ? "CONNECTED" : "DISCONNECTED",
                  cfg.wifi_ssid, ip_copy, (int)s_wifi_rssi);
    Serial.printf("  Server   : ws://%s:%u%s | WS=%s (reconn=%u, err=%u)\n",
                  cfg.server_host, (unsigned int)cfg.server_port, cfg.ws_path,
                  s_ws_connected ? "ONLINE" : "OFFLINE",
                  (unsigned int)s_ws_reconnect_cnt, (unsigned int)s_ws_err_cnt);
    Serial.printf("  Backend  : Mode=%s | Enrolled=%s | LastRTT=%.1fms (HB=%.1fms)\n",
                  mode_str, s_backend_enrolled ? "YES" : "NO", last_rtt, (float)s_hb_rtt_ms);
    Serial.printf("  Audio    : %dHz/16-bit/Mono/%uB | MicRMS=%.1f (Peak=%d) | DacRMS=%.1f\n",
                  SAMPLE_RATE, (unsigned int)CHUNK_BYTES, mic_rms, (int)mic_peak, dac_rms);
    Serial.printf("  Jitter   : Prefill=%u (%ums) | Max=%u (%ums) | Primed=%s\n",
                  (unsigned int)cfg.jitter_prefill, (unsigned int)cfg.jitter_prefill * 20U,
                  (unsigned int)cfg.jitter_max, (unsigned int)cfg.jitter_max * 20U,
                  s_rx_rb.isPrimed() ? "YES" : "NO");
    Serial.printf("  PSRAM TX : %u/%u (%s) | Ovf=%u Trim=%u | TotalSent=%u (Fail=%u)\n",
                  (unsigned int)tx_avail, (unsigned int)s_tx_rb.capacity(),
                  s_tx_rb.isInPsram() ? "OPI-PSRAM" : "SRAM",
                  (unsigned int)tx_ovf, (unsigned int)tx_trim,
                  (unsigned int)tx_tot, (unsigned int)s_ws_tx_fail_cnt);
    Serial.printf("  PSRAM RX : %u/%u (%s) | Und=%u Ovf=%u Trim=%u | TotalRecv=%u\n",
                  (unsigned int)rx_avail, (unsigned int)s_rx_rb.capacity(),
                  s_rx_rb.isInPsram() ? "OPI-PSRAM" : "SRAM",
                  (unsigned int)rx_und, (unsigned int)rx_ovf, (unsigned int)rx_trim,
                  (unsigned int)rx_tot);
    Serial.printf("  Memory   : FreeHeap=%u KB | FreePSRAM=%u KB / %u KB\n",
                  ESP.getFreeHeap() / 1024, ESP.getFreePsram() / 1024, ESP.getPsramSize() / 1024);
    Serial.println("======================================================================");
}

static void executeCliCommand(char* line) {
    // 去除首尾空白
    while (*line == ' ' || *line == '\t') line++;
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == ' ' || line[len - 1] == '\t' ||
                       line[len - 1] == '\r' || line[len - 1] == '\n')) {
        line[--len] = '\0';
    }
    if (len == 0) {
        return;
    }

    // 切分命令動詞與剩餘參數
    char* arg = strchr(line, ' ');
    if (arg != nullptr) {
        *arg++ = '\0';
        while (*arg == ' ') arg++;
    }

    if (strcasecmp(line, "help") == 0 || strcmp(line, "?") == 0) {
        printCliHelp();
    } else if (strcasecmp(line, "status") == 0) {
        printFullStatus();
    } else if (strcasecmp(line, "reboot") == 0) {
        Serial.println("[CLI]  Rebooting ESP32-S3...");
        delay(100);
        ESP.restart();
    } else if (strcasecmp(line, "resetcfg") == 0) {
        NodeConfig def_cfg;
        populateDefaultConfig(def_cfg);
        portENTER_CRITICAL(&s_cfg_mux);
        s_cfg = def_cfg;
        portEXIT_CRITICAL(&s_cfg_mux);
        saveConfigToNvs(def_cfg, computeDefaultConfigHash());
        s_wifi_reconfig_req = true;
        Serial.println("[CLI]  Restored network_config.h defaults and cleared NVS overrides.");
    } else if (strcasecmp(line, "ssid") == 0) {
        if (arg == nullptr || *arg == '\0') {
            Serial.println("[CLI]  用法：ssid <wifi_ssid>");
            return;
        }
        NodeConfig cfg = snapshotConfig();
        copyStrSafe(cfg.wifi_ssid, sizeof(cfg.wifi_ssid), arg);
        portENTER_CRITICAL(&s_cfg_mux);
        s_cfg = cfg;
        portEXIT_CRITICAL(&s_cfg_mux);
        saveConfigToNvs(cfg, computeDefaultConfigHash());
        s_wifi_reconfig_req = true;
        Serial.printf("[CLI]  Updated Wi-Fi SSID='%s' (saved to NVS, reconnecting...)\n", cfg.wifi_ssid);
    } else if (strcasecmp(line, "pass") == 0) {
        NodeConfig cfg = snapshotConfig();
        copyStrSafe(cfg.wifi_pass, sizeof(cfg.wifi_pass), (arg != nullptr) ? arg : "");
        portENTER_CRITICAL(&s_cfg_mux);
        s_cfg = cfg;
        portEXIT_CRITICAL(&s_cfg_mux);
        saveConfigToNvs(cfg, computeDefaultConfigHash());
        s_wifi_reconfig_req = true;
        Serial.println("[CLI]  Updated Wi-Fi password (saved to NVS, reconnecting...)");
    } else if (strcasecmp(line, "wifi") == 0) {
        if (arg == nullptr || *arg == '\0') {
            Serial.println("[CLI]  用法：wifi <ssid> [password]（若名稱含空白請分別用 ssid / pass 指令）");
            return;
        }
        char* pass_ptr = strchr(arg, ' ');
        if (pass_ptr != nullptr) {
            *pass_ptr++ = '\0';
            while (*pass_ptr == ' ') pass_ptr++;
        }
        NodeConfig cfg = snapshotConfig();
        copyStrSafe(cfg.wifi_ssid, sizeof(cfg.wifi_ssid), arg);
        copyStrSafe(cfg.wifi_pass, sizeof(cfg.wifi_pass), (pass_ptr != nullptr) ? pass_ptr : "");
        portENTER_CRITICAL(&s_cfg_mux);
        s_cfg = cfg;
        portEXIT_CRITICAL(&s_cfg_mux);
        saveConfigToNvs(cfg, computeDefaultConfigHash());
        s_wifi_reconfig_req = true;
        Serial.printf("[CLI]  Updated Wi-Fi SSID='%s' (saved to NVS, reconnecting...)\n", cfg.wifi_ssid);
    } else if (strcasecmp(line, "server") == 0) {
        if (arg == nullptr || *arg == '\0') {
            Serial.println("[CLI]  用法：server <host_ip> [port]（範例：server 192.168.1.105 8000）");
            return;
        }
        char* port_ptr = strchr(arg, ' ');
        uint16_t new_port = DEFAULT_SERVER_PORT;
        if (port_ptr != nullptr) {
            *port_ptr++ = '\0';
            while (*port_ptr == ' ') port_ptr++;
            long p = strtol(port_ptr, nullptr, 10);
            if (p > 0 && p <= 65535) {
                new_port = (uint16_t)p;
            }
        } else {
            // 亦相容 server 192.168.1.105:8000 寫法
            char* colon = strchr(arg, ':');
            if (colon != nullptr) {
                *colon++ = '\0';
                long p = strtol(colon, nullptr, 10);
                if (p > 0 && p <= 65535) {
                    new_port = (uint16_t)p;
                }
            }
        }
        NodeConfig cfg = snapshotConfig();
        copyStrSafe(cfg.server_host, sizeof(cfg.server_host), arg);
        cfg.server_port = new_port;
        portENTER_CRITICAL(&s_cfg_mux);
        s_cfg = cfg;
        portEXIT_CRITICAL(&s_cfg_mux);
        saveConfigToNvs(cfg, computeDefaultConfigHash());
        s_ws_reconfig_req = true;
        Serial.printf("[CLI]  Updated FastAPI server -> ws://%s:%u%s (reconnecting...)\n",
                      cfg.server_host, (unsigned int)cfg.server_port, cfg.ws_path);
    } else if (strcasecmp(line, "jitter") == 0) {
        if (arg == nullptr) {
            Serial.println("[CLI]  用法：jitter <prefill> <max>（範例：jitter 2 3 代表 40~60ms）");
            return;
        }
        char* end1 = nullptr;
        long pre = strtol(arg, &end1, 10);
        long mx = (end1 != nullptr && *end1 != '\0') ? strtol(end1, nullptr, 10) : (pre + 1);
        if (pre < JITTER_MIN_LIMIT || pre > JITTER_MAX_LIMIT || mx < pre || mx > JITTER_MAX_LIMIT) {
            Serial.printf("[CLI]  數值超出範圍！允許 prefill=%d..%d, max=prefill..%d\n",
                          JITTER_MIN_LIMIT, JITTER_MAX_LIMIT, JITTER_MAX_LIMIT);
            return;
        }
        NodeConfig cfg = snapshotConfig();
        cfg.jitter_prefill = (uint8_t)pre;
        cfg.jitter_max     = (uint8_t)mx;
        portENTER_CRITICAL(&s_cfg_mux);
        s_cfg = cfg;
        portEXIT_CRITICAL(&s_cfg_mux);
        saveConfigToNvs(cfg, computeDefaultConfigHash());
        s_rx_rb.reset();
        Serial.printf("[CLI]  Updated Jitter Buffer -> prefill=%ld (%ldms), max=%ld (%ldms)\n",
                      pre, pre * 20L, mx, mx * 20L);
    } else if (strcasecmp(line, "loopback") == 0) {
        if (arg != nullptr && (strcasecmp(arg, "on") == 0 || strcmp(arg, "1") == 0)) {
            s_local_loopback = true;
            resetStreamingPipelines();
            Serial.println("[CLI]  Local Hardware Loopback = ON (INMP441 -> PSRAM -> PCM5102A, bypassing Wi-Fi)");
        } else if (arg != nullptr && (strcasecmp(arg, "off") == 0 || strcmp(arg, "0") == 0)) {
            s_local_loopback = false;
            resetStreamingPipelines();
            Serial.println("[CLI]  Local Hardware Loopback = OFF (resuming FastAPI WebSocket streaming)");
        } else {
            Serial.printf("[CLI]  Local Hardware Loopback is currently %s (用法：loopback on|off)\n",
                          s_local_loopback ? "ON" : "OFF");
        }
    } else {
        Serial.printf("[CLI]  未知指令：'%s'（輸入 help 查看可用指令）\n", line);
    }
}

static void pollSerialCli() {
    while (Serial.available() > 0) {
        int c = Serial.read();
        if (c < 0) break;
        if (c == '\r' || c == '\n') {
            if (s_cli_pos > 0) {
                s_cli_line[s_cli_pos] = '\0';
                executeCliCommand(s_cli_line);
                s_cli_pos = 0;
            }
        } else if (s_cli_pos < (sizeof(s_cli_line) - 1)) {
            s_cli_line[s_cli_pos++] = (char)c;
        }
    }
}

// ============================================================================
// Core 1：GPIO 48 WS2812 RGB 與 GPIO 2 單色 LED 狀態機
//   - 紅燈 + GPIO 2 快閃　：硬體初始化失敗（setup 中鎖定）
//   - 暖黃燈　　　　　　　：開機自檢初始化
//   - 青燈　　　　　　　　：開機提示音播放中（或本地 Loopback 待機）
//   - 橘燈慢閃　　　　　　：Wi-Fi 未連線 / 尚未設定 SSID
//   - 紫燈慢閃　　　　　　：Wi-Fi 已連線，等待 / 重連 FastAPI WebSocket
//   - 綠燈 (說話增亮)　　 ：已連線 FastAPI，處於 Bypass 原音直通模式
//   - 藍燈 (說話增亮)　　 ：已連線 FastAPI，處於 AI Denoise 聲紋降噪模式
// ============================================================================
static void updateStatusLeds(float mic_rms, uint32_t now_ms) {
    if (mic_rms >= VOICE_RMS_THRESHOLD) {
        s_voice_hold_cnt = VOICE_HOLD_CHUNKS;
    } else if (s_voice_hold_cnt > 0) {
        s_voice_hold_cnt--;
    }
    const bool speaking = (s_voice_hold_cnt > 0);

    if (s_local_loopback) {
        if (speaking) {
            int lvl = 56 + (int)((mic_rms - VOICE_RMS_THRESHOLD) * 0.05f);
            if (lvl < 56)  lvl = 56;
            if (lvl > 200) lvl = 200;
            setStatusRGB(0, 0, (uint8_t)lvl);
            digitalWrite(LED_PIN, HIGH);
        } else {
            setStatusRGB(0, 28, 28); // 本地除錯待機青燈
            digitalWrite(LED_PIN, LOW);
        }
        return;
    }

    if (!s_wifi_connected) {
        // 橘燈慢閃 (500ms)：Wi-Fi 連線中或待設定
        bool on = ((now_ms / 500U) % 2U) == 0U;
        setStatusRGB(on ? 48 : 4, on ? 18 : 1, 0);
        digitalWrite(LED_PIN, LOW);
        return;
    }

    if (!s_ws_connected) {
        // 紫燈閃爍 (350ms)：Wi-Fi 已通，重連 FastAPI WebSocket 中
        bool on = ((now_ms / 350U) % 2U) == 0U;
        setStatusRGB(on ? 40 : 4, 0, on ? 48 : 5);
        digitalWrite(LED_PIN, LOW);
        return;
    }

    // 已連線 FastAPI：依後端模式切換綠燈 (Bypass) / 藍燈 (AI Denoise)
    if (s_backend_mode == BACKEND_MODE_AI_DENOISE) {
        if (speaking) {
            int blue_lvl = 64 + (int)((mic_rms - VOICE_RMS_THRESHOLD) * 0.06f);
            if (blue_lvl < 64)  blue_lvl = 64;
            if (blue_lvl > 210) blue_lvl = 210;
            setStatusRGB(0, 10, (uint8_t)blue_lvl);
            digitalWrite(LED_PIN, HIGH);
        } else {
            setStatusRGB(0, 6, 36); // AI 降噪待機柔和藍燈
            digitalWrite(LED_PIN, LOW);
        }
    } else {
        if (speaking) {
            int green_lvl = 56 + (int)((mic_rms - VOICE_RMS_THRESHOLD) * 0.05f);
            if (green_lvl < 56)  green_lvl = 56;
            if (green_lvl > 190) green_lvl = 190;
            setStatusRGB(0, (uint8_t)green_lvl, 0);
            digitalWrite(LED_PIN, HIGH);
        } else {
            setStatusRGB(0, 28, 0); // Bypass 待機柔和綠燈
            digitalWrite(LED_PIN, LOW);
        }
    }
}

// ============================================================================
// Arduino Setup
// ============================================================================
void setup() {
    // 嚴禁使用 while(!Serial)，確保接 5.0V 電池盒獨立供電時可直接冷啟動
    Serial.begin(115200);
    delay(250);

    memset(s_zero_mono_buf, 0, sizeof(s_zero_mono_buf));

    pinMode(LED_PIN, OUTPUT);
    digitalWrite(LED_PIN, HIGH);
    setStatusRGB(32, 16, 0); // 開機自檢暖黃燈

    Serial.println("\n==============================================================");
    Serial.println("  『聲』臨其『靜』 - ESP32-S3 雙核心 PSRAM WebSocket 串流節點");
    Serial.println("==============================================================");
    Serial.printf("[INFO] Audio Contract : %d Hz / 16-bit LE / Mono / %d samples (%u Bytes / 20ms)\n",
                  SAMPLE_RATE, CHUNK_SAMPLES, (unsigned int)CHUNK_BYTES);

    // 1. 初始化並驗證 8MB OPI PSRAM TX / RX 雙環形緩衝區
    bool tx_ok = s_tx_rb.init("TX", TX_RING_CHUNKS);
    bool rx_ok = s_rx_rb.init("RX", RX_RING_CHUNKS);

    // 2. 初始化傳統 driver/i2s.h (I2S1 PCM5102A DAC 與 I2S0 INMP441 麥克風)
    bool dac_ok = initI2SDac();
    bool mic_ok = initI2SMic();

    if (!tx_ok || !rx_ok || !dac_ok || !mic_ok) {
        Serial.println("[FATAL] Hardware initialization failed! Halting with RED LED.");
        setStatusRGB(64, 0, 0);
        while (true) {
            digitalWrite(LED_PIN, !digitalRead(LED_PIN));
            delay(200);
        }
    }

    Serial.printf("[OK]   PSRAM Free: %u KB / %u KB | Heap Free: %u KB\n",
                  ESP.getFreePsram() / 1024, ESP.getPsramSize() / 1024, ESP.getFreeHeap() / 1024);
    Serial.println("[OK]   I2S0 (INMP441: GPIO 14,15,16) & I2S1 (PCM5102A: GPIO 17,18,21) Ready.");

    // 3. 播放開機 0.5 秒 500Hz 提示音（青燈），確認耳機與 DAC 正常
#if ENABLE_BOOT_TONE
    setStatusRGB(0, 24, 24);
    playBootTone500Hz(s_dac_mono_buf, s_dac_stereo_buf, s_zero_mono_buf);
#else
    for (int c = 0; c < DAC_PLL_LOCK_CHUNKS; ++c) {
        writeMonoChunkToDac(s_zero_mono_buf, s_dac_stereo_buf);
    }
#endif

    // 4. 排空 INMP441 上電暫態並快速收斂直流偏置
    warmupMicAndKeepDacPrimed(s_mic_raw_buf, s_dac_stereo_buf, s_zero_mono_buf, s_dc_offset_q8);

    // 5. 載入網路與伺服器設定 (NVS + network_config.h 變更自動偵測)
    loadConfigFromNvs();
    NodeConfig cfg = snapshotConfig();
    Serial.printf("[CFG]  Target Server  : ws://%s:%u%s\n",
                  cfg.server_host, (unsigned int)cfg.server_port, cfg.ws_path);
    Serial.printf("[CFG]  Jitter Buffer  : prefill=%u (%ums) / max=%u (%ums)\n",
                  (unsigned int)cfg.jitter_prefill, (unsigned int)cfg.jitter_prefill * 20U,
                  (unsigned int)cfg.jitter_max, (unsigned int)cfg.jitter_max * 20U);

    // 6. 啟動雙核心即時任務
    digitalWrite(LED_PIN, LOW);

    BaseType_t t_ws = xTaskCreatePinnedToCore(
        wsClientTask,
        "WsClientC0",
        8192,
        NULL,
        5,
        &s_ws_task_handle,
        0   // Core 0：Wi-Fi + WebSocket 640B 雙向封包發送與接收
    );

    BaseType_t t_mic = xTaskCreatePinnedToCore(
        micCaptureTask,
        "MicCaptureC0",
        4096,
        NULL,
        10,
        NULL,
        0   // Core 0：高優先權 I2S0 麥克風採集 (20ms 穩定節拍)
    );

    BaseType_t t_dac = xTaskCreatePinnedToCore(
        dacPlaybackTask,
        "DacPlayC1",
        4096,
        NULL,
        10,
        NULL,
        1   // Core 1：高優先權 I2S1 DAC Jitter Buffer (40~60ms) 播放
    );

    if (t_ws != pdPASS || t_mic != pdPASS || t_dac != pdPASS) {
        Serial.println("[FATAL] Failed to launch dual-core FreeRTOS tasks!");
        setStatusRGB(64, 0, 0);
        while (true) {
            digitalWrite(LED_PIN, !digitalRead(LED_PIN));
            delay(200);
        }
    }

    Serial.println("[READY] Dual-core streaming node launched! Type 'help' for Serial CLI.");
}

// ============================================================================
// Arduino Loop (Core 1 Prio 1：序列埠 CLI、50Hz LED 狀態機與 1Hz 遙測輸出)
// ============================================================================
void loop() {
    pollSerialCli();

    float mic_rms = 0.0f;
    float dac_rms = 0.0f;
    int32_t mic_peak = 0;
    uint32_t flat_cnt = 0;

    portENTER_CRITICAL(&s_stats_mux);
    mic_rms  = s_latest_mic_rms;
    dac_rms  = s_latest_dac_rms;
    mic_peak = s_latest_mic_peak;
    flat_cnt = s_flatline_chunks;
    portEXIT_CRITICAL(&s_stats_mux);

    const uint32_t now_ms = millis();
    updateStatusLeds(mic_rms, now_ms);

    if (now_ms - s_last_log_ms >= STATUS_LOG_INTERVAL_MS) {
        s_last_log_ms = now_ms;

        float rtt_avg = 0.0f, rtt_max = 0.0f, rtt_last = 0.0f;
        uint32_t rtt_cnt = 0;
        uint32_t tx_tot = 0, rx_tot = 0;

        portENTER_CRITICAL(&s_stats_mux);
        s_rtt.consumeWindow(rtt_avg, rtt_max, rtt_last, rtt_cnt);
        tx_tot = s_tx_chunks_total;
        rx_tot = s_rx_chunks_total;
        portEXIT_CRITICAL(&s_stats_mux);

        uint32_t tx_rate = tx_tot - s_prev_tx_total;
        uint32_t rx_rate = rx_tot - s_prev_rx_total;
        s_prev_tx_total = tx_tot;
        s_prev_rx_total = rx_tot;

        uint32_t tx_avail, tx_ovf, tx_und, tx_trim;
        uint32_t rx_avail, rx_ovf, rx_und, rx_trim;
        s_tx_rb.getStats(tx_avail, tx_ovf, tx_und, tx_trim);
        s_rx_rb.getStats(rx_avail, rx_ovf, rx_und, rx_trim);

        if (s_local_loopback) {
            Serial.printf("[LOOPBACK] MicRMS: %6.1f (Peak:%5d) | DacRMS: %6.1f | RX-Buf: %2u/%u (U/O/T:%u/%u/%u)\n",
                          mic_rms, (int)mic_peak, dac_rms,
                          (unsigned int)rx_avail, (unsigned int)s_rx_rb.capacity(),
                          (unsigned int)rx_und, (unsigned int)rx_ovf, (unsigned int)rx_trim);
        } else if (s_ws_connected) {
            const char* mode_tag = (s_backend_mode == BACKEND_MODE_AI_DENOISE) ? "AI_TSE" : "BYPASS";
            Serial.printf("[STREAM] %s(%s) | RSSI:%3ddBm | RTT:%5.1f/%5.1fms | Mic:%5.0f Dac:%5.0f | TX:%2u RX:%2u (U/O/T:%u/%u/%u) | %u/%u fps\n",
                          mode_tag,
                          s_backend_enrolled ? "VP+" : "VP-",
                          (int)s_wifi_rssi,
                          rtt_avg,
                          rtt_max,
                          mic_rms,
                          dac_rms,
                          (unsigned int)tx_avail,
                          (unsigned int)rx_avail,
                          (unsigned int)rx_und,
                          (unsigned int)rx_ovf,
                          (unsigned int)rx_trim,
                          (unsigned int)tx_rate,
                          (unsigned int)rx_rate);
        } else if (s_wifi_connected) {
            Serial.printf("[WAIT-WS] Wi-Fi OK (%ddBm) | Reconnecting FastAPI... | MicRMS: %6.1f | Peak: %5d\n",
                          (int)s_wifi_rssi, mic_rms, (int)mic_peak);
        } else if (s_wifi_configured) {
            Serial.printf("[WAIT-WF] Connecting Wi-Fi... | MicRMS: %6.1f | Peak: %5d\n",
                          mic_rms, (int)mic_peak);
        }

        if (flat_cnt >= 25) {
            Serial.println("[DIAG]  警告：INMP441 連續 0.5 秒讀值無變化（全 0 或卡死）！"
                           "請檢查 GPIO 14(SCK)/15(WS)/16(SD) 與 L/R->GND 是否虛焊或未供 3.3V。");
        }
    }

    vTaskDelay(pdMS_TO_TICKS(20));
}
