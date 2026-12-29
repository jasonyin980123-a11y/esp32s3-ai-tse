/**
 * ============================================================================
 * 專題名稱：「『聲』臨其『靜』—— 基於 AI 聲紋辨識與 ESP32-S3 的即時通話降噪系統」
 * 模組名稱：單機 I2S 收放音硬體驗收程式 (esp32s3_i2s_selftest.ino)
 * 適用階段：Phase 1 — 麵包板接線驗收、5.0V 電池獨立供電測試、洞洞板焊接前後驗收
 *
 * 強制環境與燒錄設定 (Arduino IDE)：
 *   - 核心版本：Espressif esp32 2.0.14 或 2.0.17 (嚴禁升至 3.x)
 *   - 開發板　：ESP32S3 Dev Module
 *   - Flash Size：16MB (128Mb)
 *   - PSRAM　　：OPI PSRAM (嚴禁觸碰內部專用腳位 GPIO 33 ~ 37)
 *
 * 驗收功能清單：
 *   1. 開機自檢：檢查 8MB OPI PSRAM、初始化 I2S0 (INMP441) 與 I2S1 (PCM5102A)
 *   2. 提示音　：開機播放 0.5 秒 500Hz 正弦波提示音（含 10ms 淡入淡出防爆音）
 *   3. 即時直通：以統一契約 16kHz / 16-bit / Mono / 20ms (320 samples, 640 Bytes)
 *               將 INMP441 收音即時送入 PCM5102A 雙聲道耳機孔 / AUX 輸出
 *   4. 聲控燈號：待機時 GPIO 48 WS2812 RGB 恆亮綠燈；偵測說話音量超標時轉為藍燈
 *               （亮度隨音量動態變化，並同步聯動 GPIO 2 板載單色 LED 方便雙重確認）
 * ============================================================================
 */

#include <Arduino.h>
#include <driver/i2s.h>
#include <math.h>
#include "config.h"

#if defined(ESP_ARDUINO_VERSION_MAJOR) && (ESP_ARDUINO_VERSION_MAJOR >= 3)
#error "嚴禁使用 Arduino ESP32 3.x 核心！請降級安裝 esp32 2.0.14 或 2.0.17 穩定版。"
#endif

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

// -------------------- 驗收調校常數 --------------------
#define BOOT_TONE_FREQ_HZ       500     // 開機提示音頻率 500Hz
#define BOOT_TONE_DURATION_MS   500     // 開機提示音長度 0.5 秒 (25 個 20ms Chunk)
#define BOOT_TONE_AMPLITUDE     8000    // 提示音峰值振幅 (約 -12 dBFS，保護耳機與擴音器)
#define BOOT_TONE_FADE_SAMPLES  160     // 首尾 10ms (160 點) 線性淡入淡出，消除啵聲

#define VOICE_RMS_THRESHOLD     350.0f  // 聲控綠轉藍門檻 (安靜環境約 20~120，說話約 800~6000)
#define VOICE_HOLD_CHUNKS       6       // 語音尾音保持 6 個 Chunk (120ms)，避免字間閃爍

// -------------------- 音訊緩衝區 --------------------
// I2S0 原始 32-bit 接收緩衝 (INMP441 24-bit MSB 對齊於 32-bit 容器)
static int32_t s_mic_raw_buf[CHUNK_SAMPLES];

// 統一契約音訊緩衝：16kHz / 16-bit Signed PCM / Mono / 320 samples (640 Bytes)
static int16_t s_pcm_mono_buf[CHUNK_SAMPLES];

// I2S1 立體聲交錯輸出緩衝：將單聲道複製至 L/R 雙聲道，確保 3.5mm 雙耳有聲且鎖定 32*fs BCK
static int16_t s_dac_stereo_buf[CHUNK_SAMPLES * 2];

// 一階定點數直流偏置濾波狀態 (截止頻率約 5Hz，消除 INMP441 微小 DC 偏置)
static int32_t s_dc_offset_q8 = 0;

// RGB 燈號狀態快取與語音保持計數器
static uint8_t s_last_r = 255, s_last_g = 255, s_last_b = 255;
static uint8_t s_voice_hold_cnt = 0;
static uint32_t s_last_log_ms = 0;

// ============================================================================
// 輔助函式：安全更新 GPIO 48 WS2812 RGB 燈號（僅於顏色改變時發送 RMT 訊號）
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
    neopixelWrite(RGB_PIN, r, g, b);
#pragma GCC diagnostic pop
}

// ============================================================================
// 輔助函式：飽和夾限轉換 int32 -> int16
// ============================================================================
static inline int16_t clampInt16(int32_t val) {
    if (val > 32767) return 32767;
    if (val < -32768) return -32768;
    return (int16_t)val;
}

// ============================================================================
// 硬體初始化：I2S0 接收端 (INMP441 數位麥克風)
// ============================================================================
static bool initI2SMic() {
    i2s_config_t mic_cfg = {};
    mic_cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
    mic_cfg.sample_rate = SAMPLE_RATE;
    mic_cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
    mic_cfg.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT; // L/R 接 GND 鎖定左聲道
    mic_cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    mic_cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    mic_cfg.dma_buf_count = 4;               // 4 組 DMA 描述子 (內部 SRAM)
    mic_cfg.dma_buf_len   = CHUNK_SAMPLES;   // 每組 320 點 = 20ms
#pragma GCC diagnostic pop
    mic_cfg.use_apll = false;
    mic_cfg.tx_desc_auto_clear = false;
    mic_cfg.fixed_mclk = 0;

    esp_err_t err = i2s_driver_install(I2S_MIC_PORT, &mic_cfg, 0, NULL);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S0 Mic driver install failed: %d\n", err);
        return false;
    }

    i2s_pin_config_t mic_pins = {};
    mic_pins.mck_io_num = I2S_PIN_NO_CHANGE; // 免 MCLK，防止誤佔 GPIO 0
    mic_pins.bck_io_num = I2S_MIC_SCK;       // GPIO 14
    mic_pins.ws_io_num = I2S_MIC_WS;         // GPIO 15
    mic_pins.data_out_num = I2S_PIN_NO_CHANGE;
    mic_pins.data_in_num = I2S_MIC_SD;       // GPIO 16

    err = i2s_set_pin(I2S_MIC_PORT, &mic_pins);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S0 Mic pin config failed: %d\n", err);
        return false;
    }

    i2s_zero_dma_buffer(I2S_MIC_PORT);
    return true;
}

// ============================================================================
// 硬體初始化：I2S1 發送端 (PCM5102A DAC 解碼模組)
// ============================================================================
static bool initI2SDac() {
    i2s_config_t dac_cfg = {};
    dac_cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
    dac_cfg.sample_rate = SAMPLE_RATE;
    dac_cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
    dac_cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT; // 雙聲道輸出，確保 PCM5102A PLL 鎖定 32*fs BCK 且雙耳有聲
    dac_cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    dac_cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    dac_cfg.dma_buf_count = 4;               // 4 組 DMA 描述子 (內部 SRAM)
    dac_cfg.dma_buf_len   = CHUNK_SAMPLES;   // 每組 320 個立體聲 Frame (20ms)
#pragma GCC diagnostic pop
    dac_cfg.use_apll = false;
    dac_cfg.tx_desc_auto_clear = true;       // 緩衝欠載時自動補零靜音，防止殘留雜音
    dac_cfg.fixed_mclk = 0;

    esp_err_t err = i2s_driver_install(I2S_DAC_PORT, &dac_cfg, 0, NULL);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S1 DAC driver install failed: %d\n", err);
        return false;
    }

    i2s_pin_config_t dac_pins = {};
    dac_pins.mck_io_num = I2S_PIN_NO_CHANGE; // PCM5102A SCK 已接 GND 啟用內部 PLL，免 MCLK
    dac_pins.bck_io_num = I2S_DAC_BCK;       // GPIO 17
    dac_pins.ws_io_num = I2S_DAC_LCK;        // GPIO 18
    dac_pins.data_out_num = I2S_DAC_DIN;     // GPIO 21
    dac_pins.data_in_num = I2S_PIN_NO_CHANGE;

    err = i2s_set_pin(I2S_DAC_PORT, &dac_pins);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S1 DAC pin config failed: %d\n", err);
        return false;
    }

    i2s_zero_dma_buffer(I2S_DAC_PORT);
    return true;
}

// ============================================================================
// 將統一契約之單聲道 Chunk (320 samples / 640 Bytes) 寫入 PCM5102A 立體聲輸出
// ============================================================================
static void writeMonoChunkToDac(const int16_t* mono_chunk) {
    for (int i = 0; i < CHUNK_SAMPLES; ++i) {
        int16_t sample = mono_chunk[i];
        s_dac_stereo_buf[2 * i]     = sample; // Left
        s_dac_stereo_buf[2 * i + 1] = sample; // Right
    }

    size_t bytes_written = 0;
    i2s_write(I2S_DAC_PORT, s_dac_stereo_buf, sizeof(s_dac_stereo_buf), &bytes_written, portMAX_DELAY);
}

// ============================================================================
// 開機播放 0.5 秒 500Hz 正弦波提示音（含 10ms 線性淡入淡出）
// ============================================================================
static void playBootTone500Hz() {
    const int total_samples = (SAMPLE_RATE * BOOT_TONE_DURATION_MS) / 1000; // 8000 點 (0.5 秒)
    const int total_chunks = total_samples / CHUNK_SAMPLES;                 // 25 個 20ms Chunk
    const float phase_inc = 2.0f * (float)M_PI * (float)BOOT_TONE_FREQ_HZ / (float)SAMPLE_RATE;

    Serial.println("[TEST] Playing 0.5s 500Hz boot tone on PCM5102A...");
    int sample_idx = 0;

    for (int c = 0; c < total_chunks; ++c) {
        for (int i = 0; i < CHUNK_SAMPLES; ++i, ++sample_idx) {
            float env = 1.0f;
            if (sample_idx < BOOT_TONE_FADE_SAMPLES) {
                env = (float)sample_idx / (float)BOOT_TONE_FADE_SAMPLES;
            } else if (sample_idx > (total_samples - BOOT_TONE_FADE_SAMPLES)) {
                env = (float)(total_samples - sample_idx) / (float)BOOT_TONE_FADE_SAMPLES;
            }

            float val = sinf(phase_inc * (float)sample_idx) * (float)BOOT_TONE_AMPLITUDE * env;
            s_pcm_mono_buf[i] = clampInt16((int32_t)val);
        }
        writeMonoChunkToDac(s_pcm_mono_buf);
    }

    // 補 2 個靜音 Chunk (40ms)，讓 DAC 平滑銜接即時收音
    memset(s_pcm_mono_buf, 0, CHUNK_BYTES);
    writeMonoChunkToDac(s_pcm_mono_buf);
    writeMonoChunkToDac(s_pcm_mono_buf);
}

// ============================================================================
// 預熱排空 INMP441 上電初期約 60ms 暫態資料並初始化 DC 偏置估計
// ============================================================================
static void warmupMicFilter() {
    size_t bytes_read = 0;
    for (int c = 0; c < 3; ++c) {
        i2s_read(I2S_MIC_PORT, s_mic_raw_buf, sizeof(s_mic_raw_buf), &bytes_read, portMAX_DELAY);
        for (int i = 0; i < CHUNK_SAMPLES; ++i) {
            int32_t shifted = s_mic_raw_buf[i] >> MIC_GAIN_SHIFT;
            if (c == 0 && i == 0) {
                s_dc_offset_q8 = shifted << 8;
            } else {
                s_dc_offset_q8 += ((shifted << 8) - s_dc_offset_q8) >> 9;
            }
        }
    }
}

// ============================================================================
// Arduino Setup
// ============================================================================
void setup() {
    // 注意：嚴禁使用 while(!Serial)，確保 5.0V 電池獨立供電（未接電腦 USB）時也能直接開機運作
    Serial.begin(115200);
    delay(300);

    pinMode(LED_PIN, OUTPUT);
    digitalWrite(LED_PIN, HIGH);        // 開機自檢期間點亮 GPIO 2 單色 LED
    setStatusRGB(32, 16, 0);            // 開機自檢期間 GPIO 48 顯示暖黃燈

    Serial.println("\n=======================================================");
    Serial.println("  『聲』臨其『靜』 - ESP32-S3 單機 I2S 收放音硬體驗收");
    Serial.println("=======================================================");
    Serial.printf("[INFO] Audio Contract : %d Hz / 16-bit / Mono / %d Samples (%u Bytes)\n",
                  SAMPLE_RATE, CHUNK_SAMPLES, (unsigned int)CHUNK_BYTES);

    if (psramFound()) {
        Serial.printf("[OK]   OPI PSRAM Ready : %u KB total / %u KB free\n",
                      ESP.getPsramSize() / 1024, ESP.getFreePsram() / 1024);
    } else {
        Serial.println("[WARN] PSRAM NOT detected! Check Tools -> PSRAM -> 'OPI PSRAM'");
    }

    // 初始化 I2S1 DAC 與 I2S0 麥克風
    bool dac_ok = initI2SDac();
    bool mic_ok = initI2SMic();

    if (!dac_ok || !mic_ok) {
        Serial.println("[FATAL] I2S initialization failed! Halting with RED status LED.");
        setStatusRGB(64, 0, 0); // 故障紅燈告警
        while (true) {
            digitalWrite(LED_PIN, !digitalRead(LED_PIN));
            delay(200);
        }
    }

    Serial.println("[OK]   I2S0 (INMP441: GPIO 14,15,16) & I2S1 (PCM5102A: GPIO 17,18,21) Ready.");

    // 1. 播放 0.5 秒 500Hz 開機提示音
    playBootTone500Hz();

    // 2. 預熱排空麥克風上電暫態
    warmupMicFilter();

    // 3. 進入綠燈待機狀態，開始即時收放音直通
    digitalWrite(LED_PIN, LOW);
    setStatusRGB(0, 32, 0); // 待機綠燈
    Serial.println("[READY] Passthrough active! Speak into INMP441 (Standby=GREEN, Voice=BLUE).");
}

// ============================================================================
// Arduino Loop：每次處理 20ms (320 samples = 640 Bytes) 音訊區塊
// ============================================================================
void loop() {
    size_t bytes_read = 0;
    esp_err_t err = i2s_read(I2S_MIC_PORT, s_mic_raw_buf, sizeof(s_mic_raw_buf), &bytes_read, portMAX_DELAY);
    if (err != ESP_OK || bytes_read == 0) {
        return;
    }

    const int samples_read = bytes_read / sizeof(int32_t);
    if (samples_read <= 0) {
        return;
    }
    uint64_t sum_sq = 0;
    int32_t peak_abs = 0;

    // 1. 24-bit (於 32-bit 容器) 右移 15 位元 + 一階消直流 + int16 飽和夾限
    for (int i = 0; i < samples_read; ++i) {
        int32_t shifted = s_mic_raw_buf[i] >> MIC_GAIN_SHIFT;
        s_dc_offset_q8 += ((shifted << 8) - s_dc_offset_q8) >> 9;
        int32_t centered = shifted - (s_dc_offset_q8 >> 8);

        int16_t pcm16 = clampInt16(centered);
        s_pcm_mono_buf[i] = pcm16;

        int32_t abs_val = (pcm16 < 0) ? -(int32_t)pcm16 : (int32_t)pcm16;
        if (abs_val > peak_abs) {
            peak_abs = abs_val;
        }
        sum_sq += (uint64_t)((int64_t)pcm16 * (int64_t)pcm16);
    }

    // 若罕見讀取不足一個完整 Chunk，補零對齊 320 點
    for (int i = samples_read; i < CHUNK_SAMPLES; ++i) {
        s_pcm_mono_buf[i] = 0;
    }

    // 2. 立即送往 PCM5102A I2S1 播放（低延遲單機直通）
    writeMonoChunkToDac(s_pcm_mono_buf);

    // 3. 計算區塊 RMS 能量並更新 GPIO 48 綠轉藍聲控燈號
    float rms = sqrtf((float)sum_sq / (float)samples_read);
    if (rms >= VOICE_RMS_THRESHOLD) {
        s_voice_hold_cnt = VOICE_HOLD_CHUNKS;
    } else if (s_voice_hold_cnt > 0) {
        s_voice_hold_cnt--;
    }

    if (s_voice_hold_cnt > 0) {
        // 說話觸發：轉為藍燈，亮度依語音 RMS 於 48 ~ 180 之間動態變化
        int blue_level = 48 + (int)((rms - VOICE_RMS_THRESHOLD) * 0.05f);
        if (blue_level < 48)  blue_level = 48;
        if (blue_level > 180) blue_level = 180;

        setStatusRGB(0, 0, (uint8_t)blue_level);
        digitalWrite(LED_PIN, HIGH);
    } else {
        // 安靜待機：維持柔和綠燈
        setStatusRGB(0, 32, 0);
        digitalWrite(LED_PIN, LOW);
    }

    // 4. 每 250ms 於序列埠輸出一次收音能量指標，方便麵包板與焊接排錯（不阻塞音訊）
    uint32_t now_ms = millis();
    if (now_ms - s_last_log_ms >= 250) {
        s_last_log_ms = now_ms;
        Serial.printf("[AUDIO] RMS: %6.1f | Peak: %5d | LED: %s\n",
                      rms,
                      (int)peak_abs,
                      (s_voice_hold_cnt > 0) ? "BLUE (VOICE)" : "GREEN (STANDBY)");
    }
}
