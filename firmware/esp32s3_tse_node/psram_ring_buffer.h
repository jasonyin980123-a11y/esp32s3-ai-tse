#pragma once
#include <Arduino.h>
#include <esp_heap_caps.h>
#include <freertos/FreeRTOS.h>
#include <freertos/portmacro.h>
#include <string.h>
#include "config.h"

// ============================================================================
// 8MB OPI PSRAM 應用層固定封包 Ring Buffer (固定 640 Bytes / 320 int16 契約)
// 設計重點：
//   1. 優先於 8MB OPI PSRAM 配置 (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)，
//      並於開機執行位元圖樣讀寫自檢；若未開啟 OPI PSRAM 則發出警告並退回 SRAM。
//   2. 支援雙核心跨核安全讀寫 (portMUX spinlock，臨界區僅更新索引不複製資料)。
//   3. 保留 1 格安全空位 (capacity - 1)，確保寫入槽位與讀取槽位永不重疊。
// ============================================================================
class PsramChunkRingBuffer {
public:
    PsramChunkRingBuffer() = default;

    bool init(const char* tag, uint32_t capacity_chunks) {
        if (capacity_chunks < 4) {
            return false;
        }
        _capacity = capacity_chunks;
        const size_t total_samples = (size_t)_capacity * (size_t)CHUNK_SAMPLES;
        const size_t total_bytes   = total_samples * sizeof(int16_t);

        if (psramFound()) {
            _storage = (int16_t*)heap_caps_malloc(total_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
            if (_storage != nullptr) {
                // 位元圖樣讀寫完整性測試，確認 OPI PSRAM 與供電穩定
                for (size_t i = 0; i < total_samples; ++i) {
                    _storage[i] = (int16_t)(((i * 0x5A37U) ^ 0xA55AU) & 0xFFFFU);
                }
                __sync_synchronize();
                for (size_t i = 0; i < total_samples; ++i) {
                    int16_t expected = (int16_t)(((i * 0x5A37U) ^ 0xA55AU) & 0xFFFFU);
                    if (_storage[i] != expected) {
                        Serial.printf("[FATAL] %s OPI PSRAM verify failed at sample %u!\n",
                                      tag, (unsigned int)i);
                        heap_caps_free(_storage);
                        _storage = nullptr;
                        return false;
                    }
                }
                memset(_storage, 0, total_bytes);
                _in_psram = true;
                reset();
                Serial.printf("[OK]   %s RingBuf in OPI PSRAM: %u chunks (%u Bytes) R/W Verified\n",
                              tag, (unsigned int)_capacity, (unsigned int)total_bytes);
                return true;
            }
        }

        Serial.printf("[WARN] %s OPI PSRAM unavailable! Check Tools -> PSRAM -> 'OPI PSRAM'. Falling back to SRAM.\n",
                      tag);
        _storage = (int16_t*)heap_caps_malloc(total_bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        if (_storage == nullptr) {
            Serial.printf("[FATAL] %s RingBuf allocation failed!\n", tag);
            return false;
        }
        memset(_storage, 0, total_bytes);
        _in_psram = false;
        reset();
        return true;
    }

    void reset() {
        portENTER_CRITICAL(&_mux);
        _head = 0;
        _tail = 0;
        _primed = false;
        portEXIT_CRITICAL(&_mux);
    }

    void resetCounters() {
        portENTER_CRITICAL(&_mux);
        _overflow_cnt = 0;
        _underrun_cnt = 0;
        _trim_cnt = 0;
        portEXIT_CRITICAL(&_mux);
    }

    // 推入 1 個完整 640 Bytes 封包（不覆寫未讀槽位；滿載時計數 overflow）
    bool push(const void* chunk_640b) {
        if (_storage == nullptr || chunk_640b == nullptr) {
            return false;
        }

        uint32_t write_slot = 0;
        bool can_push = false;

        portENTER_CRITICAL(&_mux);
        uint32_t used = _head - _tail;
        if (used < (_capacity - 1)) {
            write_slot = _head % _capacity;
            can_push = true;
        } else {
            _overflow_cnt++;
        }
        portEXIT_CRITICAL(&_mux);

        if (!can_push) {
            return false;
        }

        memcpy(&_storage[write_slot * CHUNK_SAMPLES], chunk_640b, CHUNK_BYTES);
        __sync_synchronize();

        portENTER_CRITICAL(&_mux);
        _head++;
        portEXIT_CRITICAL(&_mux);
        return true;
    }

    // 若佇列堆積超過 max_keep 格，裁切最舊封包並保留最新 target_keep 格（維持低延遲）
    uint32_t trimOldest(uint32_t max_keep, uint32_t target_keep) {
        if (target_keep > max_keep) {
            target_keep = max_keep;
        }
        uint32_t dropped = 0;
        portENTER_CRITICAL(&_mux);
        uint32_t avail = _head - _tail;
        if (avail > max_keep) {
            dropped = avail - target_keep;
            _tail = _head - target_keep;
            _trim_cnt += dropped;
        }
        portEXIT_CRITICAL(&_mux);
        return dropped;
    }

    // 彈出 1 個 640 Bytes 封包（成功回傳 true，佇列為空回傳 false）
    bool pop(void* out_640b) {
        if (_storage == nullptr || out_640b == nullptr) {
            return false;
        }

        uint32_t read_slot = 0;
        bool has_item = false;

        portENTER_CRITICAL(&_mux);
        uint32_t avail = _head - _tail;
        if (avail > 0) {
            read_slot = _tail % _capacity;
            has_item = true;
        }
        portEXIT_CRITICAL(&_mux);

        if (!has_item) {
            return false;
        }

        memcpy(out_640b, &_storage[read_slot * CHUNK_SAMPLES], CHUNK_BYTES);
        __sync_synchronize();

        portENTER_CRITICAL(&_mux);
        // 若同時遭到 reset() 則避免回繞
        if ((_head - _tail) > 0) {
            _tail++;
        }
        portEXIT_CRITICAL(&_mux);
        return true;
    }

    // 搭配 Jitter Buffer 規則彈出：自動處理預熱 (prefill) 與上限裁切 (max_chunks)
    // 回傳 true 代表取出有效音訊；trimmed_out 指示本次是否發生過舊封包裁切
    bool popJittered(void* out_640b,
                     uint32_t prefill_chunks,
                     uint32_t max_chunks,
                     bool& trimmed_out) {
        trimmed_out = false;
        if (_storage == nullptr || out_640b == nullptr) {
            return false;
        }

        uint32_t read_slot = 0;
        bool has_item = false;

        portENTER_CRITICAL(&_mux);
        uint32_t avail = _head - _tail;

        if (!_primed) {
            if (avail >= prefill_chunks) {
                _primed = true;
            }
        }

        if (_primed) {
            if (avail == 0) {
                _primed = false;
                _underrun_cnt++;
            } else {
                if (avail > max_chunks) {
                    uint32_t dropped = avail - prefill_chunks;
                    _tail = _head - prefill_chunks;
                    _trim_cnt += dropped;
                    trimmed_out = true;
                }
                read_slot = _tail % _capacity;
                has_item = true;
            }
        }
        portEXIT_CRITICAL(&_mux);

        if (!has_item) {
            return false;
        }

        memcpy(out_640b, &_storage[read_slot * CHUNK_SAMPLES], CHUNK_BYTES);
        __sync_synchronize();

        portENTER_CRITICAL(&_mux);
        if ((_head - _tail) > 0) {
            _tail++;
        }
        portEXIT_CRITICAL(&_mux);
        return true;
    }

    bool isPrimed() const {
        portENTER_CRITICAL(&_mux);
        bool p = _primed;
        portEXIT_CRITICAL(&_mux);
        return p;
    }

    uint32_t available() const {
        portENTER_CRITICAL(&_mux);
        uint32_t avail = _head - _tail;
        portEXIT_CRITICAL(&_mux);
        return avail;
    }

    uint32_t capacity() const { return _capacity; }
    bool isInPsram() const { return _in_psram; }

    void getStats(uint32_t& avail_out,
                  uint32_t& overflow_out,
                  uint32_t& underrun_out,
                  uint32_t& trim_out) const {
        portENTER_CRITICAL(&_mux);
        avail_out    = _head - _tail;
        overflow_out = _overflow_cnt;
        underrun_out = _underrun_cnt;
        trim_out     = _trim_cnt;
        portEXIT_CRITICAL(&_mux);
    }

private:
    int16_t* _storage = nullptr;
    uint32_t _capacity = 0;
    bool _in_psram = false;
    mutable portMUX_TYPE _mux = portMUX_INITIALIZER_UNLOCKED;
    volatile uint32_t _head = 0;
    volatile uint32_t _tail = 0;
    volatile uint32_t _overflow_cnt = 0;
    volatile uint32_t _underrun_cnt = 0;
    volatile uint32_t _trim_cnt = 0;
    volatile bool _primed = false;
};
