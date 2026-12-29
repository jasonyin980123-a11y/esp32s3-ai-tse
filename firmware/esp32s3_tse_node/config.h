#pragma once
#include <Arduino.h>
#include <driver/i2s.h>

// ============================================================================
// 『聲』臨其『靜』—— 已驗證硬體腳位與統一音訊常數基準 (嚴禁更動腳位與傳統 I2S API)
// Target Board : ESP32S3 Dev Module (ESP32-S3-CAM N16R8: 16MB Flash, OPI PSRAM)
// Arduino Core : Espressif esp32 2.0.14 / 2.0.17 ONLY
// Reserved Pins: GPIO 33 ~ 37 (OPI PSRAM 內部專用，嚴禁操作)
// ============================================================================

// I2S0 接收端：6 孔 INMP441 (VDD->3V3, GND->GND, L/R->GND)
#define I2S_MIC_PORT    I2S_NUM_0
#define I2S_MIC_SCK     14
#define I2S_MIC_WS      15
#define I2S_MIC_SD      16

// I2S1 發送端：PCM5102A DAC (VIN->3V3, GND->GND, SCK->GND)
#define I2S_DAC_PORT    I2S_NUM_1
#define I2S_DAC_BCK     17
#define I2S_DAC_LCK     18
#define I2S_DAC_DIN     21

// 板載狀態指示燈
#define LED_PIN         2
#define RGB_PIN         48

// 統一音訊規格 (16kHz / 16-bit / Mono / 20ms Chunk)
#define SAMPLE_RATE     16000
#define CHUNK_SAMPLES   320   // 640 Bytes @ 16-bit
#define CHUNK_BYTES     (CHUNK_SAMPLES * sizeof(int16_t))
#define MIC_GAIN_SHIFT  15    // 24-bit 轉 16-bit 安全右移（搭配 int16 夾限）
