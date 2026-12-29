#pragma once
#include <Arduino.h>
#include <driver/i2s.h>
#include <math.h>
#include <string.h>
#include "config.h"
#include "network_config.h"

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

// ============================================================================
// 傳統 I2S 硬體抽象層 (強制使用 driver/i2s.h，100% 對齊 esp32s3_i2s_selftest)
//   - I2S0 (Core 0): INMP441 6孔麥克風 (SCK=14, WS=15, SD=16, L/R->GND)
//   - I2S1 (Core 1): PCM5102A DAC 模組 (BCK=17, LCK=18, DIN=21, SCK->GND)
//   - DMA Buffer 嚴格維持於內部 SRAM (4 * 160 frames)
// ============================================================================

static inline int16_t clampInt16(int32_t val) {
    if (val > 32767) return 32767;
    if (val < -32768) return -32768;
    return (int16_t)val;
}

static inline bool initI2SMic() {
    i2s_config_t mic_cfg = {};
    mic_cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
    mic_cfg.sample_rate = SAMPLE_RATE;
    mic_cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
    mic_cfg.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT; // L/R 接 GND 鎖定左聲道
    mic_cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    mic_cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    mic_cfg.dma_buf_count = DMA_DESC_COUNT;             // DMA 維持於內部 SRAM
    mic_cfg.dma_buf_len   = DMA_FRAME_LEN;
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
    mic_pins.mck_io_num   = I2S_PIN_NO_CHANGE;
    mic_pins.bck_io_num   = I2S_MIC_SCK;       // GPIO 14
    mic_pins.ws_io_num    = I2S_MIC_WS;        // GPIO 15
    mic_pins.data_out_num = I2S_PIN_NO_CHANGE;
    mic_pins.data_in_num  = I2S_MIC_SD;        // GPIO 16

    err = i2s_set_pin(I2S_MIC_PORT, &mic_pins);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S0 Mic pin config failed: %d\n", err);
        return false;
    }

    i2s_zero_dma_buffer(I2S_MIC_PORT);
    return true;
}

static inline bool initI2SDac() {
    i2s_config_t dac_cfg = {};
    dac_cfg.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
    dac_cfg.sample_rate = SAMPLE_RATE;
    dac_cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
    dac_cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT; // 鎖定 32*fs BCK 供 PCM5102A PLL 並雙耳發聲
    dac_cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    dac_cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
    dac_cfg.dma_buf_count = DMA_DESC_COUNT;              // DMA 維持於內部 SRAM
    dac_cfg.dma_buf_len   = DMA_FRAME_LEN;
#pragma GCC diagnostic pop
    dac_cfg.use_apll = false;
    dac_cfg.tx_desc_auto_clear = true;                   // 欠載時自動補零防爆音
    dac_cfg.fixed_mclk = 0;

    esp_err_t err = i2s_driver_install(I2S_DAC_PORT, &dac_cfg, 0, NULL);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S1 DAC driver install failed: %d\n", err);
        return false;
    }

    i2s_pin_config_t dac_pins = {};
    dac_pins.mck_io_num   = I2S_PIN_NO_CHANGE; // PCM5102A SCK->GND 啟用內部 PLL
    dac_pins.bck_io_num   = I2S_DAC_BCK;       // GPIO 17
    dac_pins.ws_io_num    = I2S_DAC_LCK;       // GPIO 18
    dac_pins.data_out_num = I2S_DAC_DIN;       // GPIO 21
    dac_pins.data_in_num  = I2S_PIN_NO_CHANGE;

    err = i2s_set_pin(I2S_DAC_PORT, &dac_pins);
    if (err != ESP_OK) {
        Serial.printf("[ERROR] I2S1 DAC pin config failed: %d\n", err);
        return false;
    }

    i2s_zero_dma_buffer(I2S_DAC_PORT);
    return true;
}

// 將 320 samples (640 Bytes) 單聲道契約封包複製為 L/R 雙聲道寫入 I2S1
static inline void writeMonoChunkToDac(const int16_t* mono_chunk, int16_t* stereo_scratch) {
    for (int i = 0; i < CHUNK_SAMPLES; ++i) {
        int16_t sample = mono_chunk[i];
        stereo_scratch[2 * i]     = sample;
        stereo_scratch[2 * i + 1] = sample;
    }
    size_t bytes_written = 0;
    i2s_write(I2S_DAC_PORT,
              stereo_scratch,
              (size_t)CHUNK_SAMPLES * 2 * sizeof(int16_t),
              &bytes_written,
              portMAX_DELAY);
}

// 開機播放 0.5 秒 500Hz 提示音（含 100ms PLL 鎖定靜音與 10ms 淡入淡出）
static inline void playBootTone500Hz(int16_t* mono_scratch,
                                     int16_t* stereo_scratch,
                                     const int16_t* zero_chunk) {
    for (int c = 0; c < DAC_PLL_LOCK_CHUNKS; ++c) {
        writeMonoChunkToDac(zero_chunk, stereo_scratch);
    }

    const int total_samples = (SAMPLE_RATE * BOOT_TONE_DURATION_MS) / 1000;
    const int total_chunks  = total_samples / CHUNK_SAMPLES;
    const float phase_inc   = 2.0f * (float)M_PI * (float)BOOT_TONE_FREQ_HZ / (float)SAMPLE_RATE;

    Serial.println("[BOOT] Playing 0.5s 500Hz boot tone on PCM5102A...");
    int sample_idx = 0;
    for (int c = 0; c < total_chunks; ++c) {
        for (int i = 0; i < CHUNK_SAMPLES; ++i, ++sample_idx) {
            float env = 1.0f;
            if (sample_idx < BOOT_TONE_FADE_SAMPLES) {
                env = (float)sample_idx / (float)BOOT_TONE_FADE_SAMPLES;
            } else if (sample_idx >= (total_samples - BOOT_TONE_FADE_SAMPLES)) {
                env = (float)(total_samples - 1 - sample_idx) / (float)BOOT_TONE_FADE_SAMPLES;
            }
            float val = sinf(phase_inc * (float)sample_idx) * (float)BOOT_TONE_AMPLITUDE * env;
            mono_scratch[i] = clampInt16((int32_t)val);
        }
        writeMonoChunkToDac(mono_scratch, stereo_scratch);
    }

    writeMonoChunkToDac(zero_chunk, stereo_scratch);
    writeMonoChunkToDac(zero_chunk, stereo_scratch);
}

// 排空 INMP441 上電暫態並快速收斂一階消直流偏置，同時維持 DAC PLL 時脈
static inline void warmupMicAndKeepDacPrimed(int32_t* mic_raw_scratch,
                                             int16_t* stereo_scratch,
                                             const int16_t* zero_chunk,
                                             int32_t& dc_offset_q8) {
    i2s_zero_dma_buffer(I2S_MIC_PORT);
    size_t bytes_read = 0;

    for (int c = 0; c < 5; ++c) {
        i2s_read(I2S_MIC_PORT,
                 mic_raw_scratch,
                 (size_t)CHUNK_SAMPLES * sizeof(int32_t),
                 &bytes_read,
                 portMAX_DELAY);
        writeMonoChunkToDac(zero_chunk, stereo_scratch);

        int samples = bytes_read / sizeof(int32_t);
        for (int i = 0; i < samples; ++i) {
            int32_t shifted = mic_raw_scratch[i] >> MIC_GAIN_SHIFT;
            if (c == 0 && i == 0) {
                dc_offset_q8 = shifted << 8;
            } else if (c < 3) {
                dc_offset_q8 += ((shifted << 8) - dc_offset_q8) >> 5;
            } else {
                dc_offset_q8 += ((shifted << 8) - dc_offset_q8) >> 9;
            }
        }
    }
}
