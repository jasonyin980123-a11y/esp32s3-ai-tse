"""『聲』臨其『靜』—— FastAPI + ONNX Runtime GPU FP16 即時目標說話者抽取伺服器。

三端通訊介面（嚴格對齊 `GEMINI.md` 與 `mobile_app/`）：
1. `WS  /ws/v1/esp32`（別名 `/ws/audio`）：ESP32-S3 雙向 640 Bytes (20ms) 16kHz 16-bit Mono PCM 串流。
2. `POST /api/v1/enroll`：Flutter App 上傳 5～10 秒 16kHz 單聲道 WAV，執行 VAD + 音量正規化 + ECAPA-TDNN 192 維 L2 快取。
3. `WS  /ws/v1/app`：Flutter App 控制模式切換 (`bypass` / `ai_denoise`) 與 12.5 Hz 即時雙軌能量 / ΔSNR 推送。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .audio_utils import (
    AudioValidationError,
    compute_rms,
    decode_enrollment_wav,
    extract_spectral_profile,
    pcm16_bytes_to_float32,
    split_pcm_into_chunks,
    vad_trim_and_normalize,
)
from .config import (
    CHUNK_BYTES,
    DEBUG_TAP_AUTO,
    EMBEDDING_DIM,
    RECORDINGS_DIR,
    SAMPLE_RATE,
    TELEMETRY_INTERVAL_SEC,
)
from .cuda_env import (
    configure_cuda_runtime,
    get_gpu_vram_usage_mb,
    inspect_compute_environment,
)
from .debug_tap import DebugAudioTap
from .phone_call import register_phone_call_routes
from .speaker_encoder import SpeakerEncoder
from .state import RuntimeState, VoiceprintRecord
from .tse_engine import RealTimeTseEngine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tse.server")


class ModeUpdateRequest(BaseModel):
    mode: str


class DebugRecordRequest(BaseModel):
    tag: str | None = None
    max_seconds: float | None = None


class ThresholdsUpdateRequest(BaseModel):
    sim_low: float
    sim_high: float | None = None


class Esp32EnrollRequest(BaseModel):
    duration_sec: float = 6.0


class Esp32EnrollSession:
    """從 ESP32-S3 INMP441 即時串流擷取 5～10 秒 PCM 以註冊同麥克風聲紋。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status: str = "idle"
        self._target_bytes: int = SAMPLE_RATE * 2 * 6
        self._collected_bytes: int = 0
        self._buffer: bytearray = bytearray()
        self._message: str = "尚未開始錄製 ESP32 聲紋。"
        self._result: dict[str, Any] | None = None

    def start(self, duration_sec: float = 6.0) -> dict[str, Any]:
        dur = max(5.0, min(10.0, float(duration_sec)))
        with self._lock:
            self._status = "recording"
            self._target_bytes = int(round(dur * SAMPLE_RATE)) * 2
            self._collected_bytes = 0
            self._buffer = bytearray()
            self._result = None
            self._message = f"錄音中（0.0 / {dur:.1f} 秒）— 請對著 ESP32 麥克風正常說話，旁人請安靜。"
            return self._snapshot_unlocked()

    def feed(self, pcm_bytes: bytes) -> bytes | None:
        if not pcm_bytes:
            return None
        with self._lock:
            if self._status != "recording":
                return None
            need = self._target_bytes - len(self._buffer)
            if need > 0:
                self._buffer.extend(pcm_bytes[:need])
            self._collected_bytes = len(self._buffer)
            cur_sec = self._collected_bytes / float(SAMPLE_RATE * 2)
            tgt_sec = self._target_bytes / float(SAMPLE_RATE * 2)
            if self._collected_bytes >= self._target_bytes:
                raw_pcm = bytes(self._buffer[: self._target_bytes])
                self._buffer.clear()
                self._status = "processing"
                self._message = "錄音完成，正在抽取 ECAPA-TDNN 聲紋向量..."
                return raw_pcm
            self._message = (
                f"錄音中（{cur_sec:.1f} / {tgt_sec:.1f} 秒）— 請對著 ESP32 麥克風正常說話，旁人請安靜。"
            )
            return None

    def set_done(self, result: dict[str, Any], message: str) -> None:
        with self._lock:
            self._status = "done"
            self._result = result
            self._message = message

    def set_error(self, message: str) -> None:
        with self._lock:
            self._buffer.clear()
            self._status = "error"
            self._result = None
            self._message = message

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            self._buffer.clear()
            self._collected_bytes = 0
            self._status = "idle"
            self._result = None
            self._message = "已取消 ESP32 聲紋錄製。"
            return self._snapshot_unlocked()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def _snapshot_unlocked(self) -> dict[str, Any]:
        tgt_sec = self._target_bytes / float(SAMPLE_RATE * 2)
        cur_sec = self._collected_bytes / float(SAMPLE_RATE * 2)
        progress = 1.0 if self._status in {"processing", "done"} else (
            min(1.0, self._collected_bytes / float(max(1, self._target_bytes)))
        )
        return {
            "status": self._status,
            "duration_sec": round(tgt_sec, 2),
            "collected_sec": round(cur_sec, 2),
            "progress": round(progress, 3),
            "message": self._message,
            "result": self._result,
        }


class Esp32Hub:
    """管理所有連線中的 ESP32-S3 Binary WebSocket 節點，支援模式變更即時推播 ack。"""

    def __init__(self, state: RuntimeState) -> None:
        self._state = state
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def register(self, ws: WebSocket) -> int:
        async with self._lock:
            self._clients.add(ws)
            return self._state.set_esp32_connected(+1)

    async def unregister(self, ws: WebSocket) -> int:
        async with self._lock:
            if ws in self._clients:
                self._clients.remove(ws)
                return self._state.set_esp32_connected(-1)
            return self._state.get_status_summary()["esp32_clients"]  # type: ignore[return-value]

    async def broadcast_state(self, mode: str, enrolled: bool) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return

        payload = json.dumps(
            {
                "type": "ack",
                "mode": mode,
                "enrolled": enrolled,
            },
            ensure_ascii=False,
        )
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)

        for ws in stale:
            await self.unregister(ws)


class AppHub:
    """管理所有連線中的 Flutter App JSON WebSocket 客戶端並以 12.5 Hz 廣播遙測。"""

    def __init__(self, state: RuntimeState) -> None:
        self._state = state
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def register(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.add(ws)
            self._state.set_app_connected(+1)

    async def unregister(self, ws: WebSocket) -> None:
        async with self._lock:
            if ws in self._clients:
                self._clients.remove(ws)
                self._state.set_app_connected(-1)

    async def broadcast_telemetry(self) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return

        payload = json.dumps(self._state.get_telemetry_wire(), ensure_ascii=False)
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)

        for ws in stale:
            await self.unregister(ws)


def create_app() -> FastAPI:
    state = RuntimeState()
    speaker_encoder = SpeakerEncoder()
    tse_engine = RealTimeTseEngine(speaker_encoder)
    app_hub = AppHub(state)
    esp32_hub = Esp32Hub(state)
    debug_tap = DebugAudioTap(RECORDINGS_DIR)
    esp32_enroller = Esp32EnrollSession()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        configure_cuda_runtime()
        env_info = inspect_compute_environment()
        logger.info(
            "啟動『聲』臨其『靜』後端 | GPU=%s (%.0f MB VRAM, sm_%s) | ORT Providers=%s",
            env_info.gpu_name,
            env_info.gpu_vram_total_mb,
            env_info.gpu_compute_capability,
            env_info.ort_providers,
        )

        # 預先載入並暖機 ECAPA-TDNN 與 ONNX FP16 TSE 雙引擎（避免初次請求逾時）
        await asyncio.to_thread(speaker_encoder.load)
        await asyncio.to_thread(tse_engine.load)

        stop_event = asyncio.Event()

        async def _telemetry_loop() -> None:
            while not stop_event.is_set():
                try:
                    await app_hub.broadcast_telemetry()
                except Exception as exc:
                    logger.debug("遙測廣播略過例外：%s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=TELEMETRY_INTERVAL_SEC)
                except asyncio.TimeoutError:
                    pass

        telemetry_task = asyncio.create_task(_telemetry_loop())
        app_instance.state.runtime_state = state
        app_instance.state.speaker_encoder = speaker_encoder
        app_instance.state.tse_engine = tse_engine
        app_instance.state.app_hub = app_hub
        app_instance.state.esp32_hub = esp32_hub
        app_instance.state.debug_tap = debug_tap
        app_instance.state.esp32_enroller = esp32_enroller

        logger.info(
            "後端就緒！ECAPA=%s (%s) | TSE=%s | Audio=%dHz/16-bit/Mono/%dB",
            speaker_encoder.encoder_name,
            speaker_encoder.device,
            tse_engine.model_summary,
            SAMPLE_RATE,
            CHUNK_BYTES,
        )
        try:
            yield
        finally:
            stop_event.set()
            telemetry_task.cancel()
            try:
                await telemetry_task
            except asyncio.CancelledError:
                pass
            debug_tap.stop()
            tse_engine.shutdown()
            logger.info("『聲』臨其『靜』後端已安全關閉。")

    app = FastAPI(
        title="『聲』臨其『靜』 Real-Time TSE Backend",
        description="ESP32-S3 × FastAPI × ONNX Runtime GPU FP16 目標說話者抽取與聲紋註冊伺服器",
        version="1.0.0",
        lifespan=lifespan,
    )

    # 開放區域網 CORS，供 Chrome / iPhone Safari PWA (port 8080) 跨埠呼叫 /api/v1/enroll
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "service": "esp32s3-ai-tse-backend",
            "status": "ok",
            "endpoints": {
                "health": "/health",
                "status": "/api/v1/status",
                "enroll": "POST /api/v1/enroll",
                "mode": "POST /api/v1/mode",
                "debug_record_start": "POST /api/v1/debug/record/start",
                "debug_record_stop": "POST /api/v1/debug/record/stop",
                "debug_record_status": "GET /api/v1/debug/record/status",
                "app_ws": "WS /ws/v1/app",
                "esp32_ws": "WS /ws/v1/esp32",
            },
        }

    @app.get("/health")
    async def health() -> dict[str, Any]:
        env_info = inspect_compute_environment()
        return {
            "status": "ok",
            "gpu_name": env_info.gpu_name,
            "gpu_vram_total_mb": env_info.gpu_vram_total_mb,
            "torch_cuda": env_info.torch_cuda_available,
            "ort_cuda": env_info.ort_using_cuda,
            "ort_providers": tse_engine.active_providers,
            "ecapa_encoder": speaker_encoder.encoder_name,
            "ecapa_device": speaker_encoder.device,
            "tse_loaded": tse_engine.is_loaded,
            "gtcrn_enabled": tse_engine.gtcrn_enabled,
            "mode": state.mode,
            "enrolled": state.is_enrolled,
        }

    @app.get("/api/v1/status")
    async def get_status() -> dict[str, Any]:
        env_info = inspect_compute_environment()
        return {
            "status": "ok",
            "compute": {
                "gpu_name": env_info.gpu_name,
                "gpu_vram_total_mb": env_info.gpu_vram_total_mb,
                "compute_capability": env_info.gpu_compute_capability,
                "torch_cuda_available": env_info.torch_cuda_available,
                "ort_providers": tse_engine.active_providers,
                "vram_usage_mb": get_gpu_vram_usage_mb(),
            },
            "models": {
                "speaker_encoder": speaker_encoder.encoder_name,
                "speaker_encoder_device": speaker_encoder.device,
                "tse_engine": tse_engine.model_summary,
            },
            "runtime": state.get_status_summary(),
            "debug_tap": debug_tap.get_status(),
        }

    @app.post("/api/v1/enroll")
    async def enroll_voiceprint(file: UploadFile = File(...)) -> JSONResponse:
        t0 = time.perf_counter()
        wav_bytes = await file.read()

        def _process_enrollment() -> tuple[VoiceprintRecord, float]:
            decoded = decode_enrollment_wav(wav_bytes)
            processed, voiced_sec = vad_trim_and_normalize(decoded.samples)
            embedding = speaker_encoder.encode(processed, clear_cuda_cache=True)
            spectral_profile = extract_spectral_profile(processed)
            record = VoiceprintRecord(
                embedding=embedding,
                spectral_profile=spectral_profile,
                duration_sec=decoded.duration_sec,
                voiced_duration_sec=voiced_sec,
                encoder_name=speaker_encoder.encoder_name,
            )
            norm_val = float((embedding @ embedding) ** 0.5)
            return record, norm_val

        try:
            record, emb_norm = await asyncio.to_thread(_process_enrollment)
        except AudioValidationError as exc:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "success": False,
                    "duration_sec": 0.0,
                    "embedding_dim": 0,
                    "message": str(exc),
                },
            )
        except Exception as exc:
            logger.exception("聲紋註冊處理失敗")
            raise HTTPException(status_code=500, detail=f"聲紋抽取失敗：{exc}") from exc

        state.set_voiceprint(record)
        await app_hub.broadcast_telemetry()
        await esp32_hub.broadcast_state(state.mode, state.is_enrolled)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        logger.info(
            "聲紋註冊完成 | file=%s | dur=%.2fs (voiced=%.2fs) | dim=%d | %.1f ms",
            file.filename,
            record.duration_sec,
            record.voiced_duration_sec,
            EMBEDDING_DIM,
            elapsed_ms,
        )

        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "success": True,
                "duration_sec": round(record.duration_sec, 2),
                "voiced_duration_sec": round(record.voiced_duration_sec, 2),
                "embedding_dim": int(record.embedding.shape[0]),
                "embedding_norm": round(emb_norm, 6),
                "encoder": record.encoder_name,
                "elapsed_ms": round(elapsed_ms, 1),
                "message": (
                    f"聲紋註冊成功！已完成 VAD 裁切（有效語音 {record.voiced_duration_sec:.1f} 秒）"
                    f"並快取 {int(record.embedding.shape[0])} 維 ECAPA-TDNN L2 向量。"
                ),
            },
        )

    @app.delete("/api/v1/enroll")
    async def reset_voiceprint() -> dict[str, Any]:
        state.clear_voiceprint()
        await app_hub.broadcast_telemetry()
        await esp32_hub.broadcast_state(state.mode, state.is_enrolled)
        return {
            "status": "ok",
            "enrolled": False,
            "mode": state.mode,
            "message": "已清除快取聲紋向量並切回原音直通 (Bypass) 模式。",
        }

    @app.post("/api/v1/mode")
    async def set_mode_http(req: ModeUpdateRequest) -> dict[str, Any]:
        applied = state.set_mode(req.mode)
        await app_hub.broadcast_telemetry()
        await esp32_hub.broadcast_state(applied, state.is_enrolled)
        return {
            "status": "ok",
            "mode": applied,
            "enrolled": state.is_enrolled,
        }

    @app.get("/api/v1/tse/thresholds")
    async def get_tse_thresholds() -> dict[str, Any]:
        low, high = state.get_speaker_thresholds()
        return {
            "status": "ok",
            "sim_low": round(low, 3),
            "sim_high": round(high, 3),
        }

    @app.post("/api/v1/tse/thresholds")
    async def set_tse_thresholds(req: ThresholdsUpdateRequest) -> dict[str, Any]:
        low, high = state.set_speaker_thresholds(req.sim_low, req.sim_high)
        logger.info("動態更新語者相似度門檻：sim_low=%.3f, sim_high=%.3f", low, high)
        return {
            "status": "ok",
            "sim_low": round(low, 3),
            "sim_high": round(high, 3),
        }

    async def _finalize_esp32_enrollment(raw_pcm: bytes) -> None:
        t0 = time.perf_counter()

        def _extract() -> tuple[VoiceprintRecord, float]:
            samples = pcm16_bytes_to_float32(raw_pcm)
            if samples.size == 0:
                raise AudioValidationError("未收到任何 ESP32 音訊樣本，請確認 ESP32 連線正常。")
            samples = samples - float(samples.mean())
            if compute_rms(samples) < 1e-4:
                raise AudioValidationError("ESP32 麥克風音量過低或全靜音，請靠近 INMP441 重新錄製。")
            dur_sec = float(samples.size) / float(SAMPLE_RATE)
            processed, voiced_sec = vad_trim_and_normalize(samples)
            embedding = speaker_encoder.encode(processed, clear_cuda_cache=True)
            spectral_profile = extract_spectral_profile(processed)
            record = VoiceprintRecord(
                embedding=embedding,
                spectral_profile=spectral_profile,
                duration_sec=dur_sec,
                voiced_duration_sec=voiced_sec,
                encoder_name=speaker_encoder.encoder_name,
            )
            norm_val = float((embedding @ embedding) ** 0.5)
            return record, norm_val

        try:
            record, emb_norm = await asyncio.to_thread(_extract)
        except AudioValidationError as exc:
            esp32_enroller.set_error(str(exc))
            return
        except Exception as exc:
            logger.exception("ESP32 聲紋註冊處理失敗")
            esp32_enroller.set_error(f"ESP32 聲紋抽取失敗：{exc}")
            return

        state.set_voiceprint(record)
        await app_hub.broadcast_telemetry()
        await esp32_hub.broadcast_state(state.mode, state.is_enrolled)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result = {
            "duration_sec": round(record.duration_sec, 2),
            "voiced_duration_sec": round(record.voiced_duration_sec, 2),
            "embedding_dim": int(record.embedding.shape[0]),
            "embedding_norm": round(emb_norm, 6),
            "encoder": record.encoder_name,
            "elapsed_ms": round(elapsed_ms, 1),
        }
        msg = (
            f"ESP32 聲紋註冊成功！（有效語音 {record.voiced_duration_sec:.1f} 秒，"
            f"已使用 INMP441 麥克風音色建立聲紋）"
        )
        esp32_enroller.set_done(result, msg)
        logger.info(
            "ESP32 聲紋註冊完成 | dur=%.2fs (voiced=%.2fs) | dim=%d | %.1f ms",
            record.duration_sec,
            record.voiced_duration_sec,
            EMBEDDING_DIM,
            elapsed_ms,
        )

    @app.post("/api/v1/enroll/esp32")
    async def start_esp32_enroll(
        req: Esp32EnrollRequest | None = Body(default=None),
    ) -> JSONResponse:
        esp_count = int(state.get_status_summary()["esp32_clients"])
        if esp_count <= 0:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "message": "ESP32-S3 尚未連線，無法使用 INMP441 錄製聲紋。",
                },
            )
        dur = req.duration_sec if req is not None else 6.0
        snap = esp32_enroller.start(duration_sec=dur)
        return JSONResponse(status_code=200, content={"status": "ok", "enroll": snap})

    @app.get("/api/v1/enroll/esp32/status")
    async def get_esp32_enroll_status() -> dict[str, Any]:
        return {"status": "ok", "enroll": esp32_enroller.get_status()}

    @app.post("/api/v1/enroll/esp32/cancel")
    async def cancel_esp32_enroll() -> dict[str, Any]:
        return {"status": "ok", "enroll": esp32_enroller.cancel()}

    @app.post("/api/v1/debug/record/start")
    async def start_debug_record(
        req: DebugRecordRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        tag = req.tag if req is not None else None
        max_seconds = req.max_seconds if req is not None else None
        status = debug_tap.start(tag=tag, max_seconds=max_seconds)
        return {"status": "ok", "debug_tap": status}

    @app.post("/api/v1/debug/record/stop")
    async def stop_debug_record() -> dict[str, Any]:
        status = debug_tap.stop()
        return {"status": "ok", "debug_tap": status}

    @app.get("/api/v1/debug/record/status")
    async def get_debug_record_status() -> dict[str, Any]:
        return {"status": "ok", "debug_tap": debug_tap.get_status()}

    @app.websocket("/ws/v1/app")
    async def websocket_app(ws: WebSocket) -> None:
        await ws.accept()
        await app_hub.register(ws)
        logger.info("Flutter App WebSocket 已連線 (%s)", ws.client)

        try:
            # 連線瞬間立即送出目前模式與註冊狀態
            await ws.send_text(
                json.dumps(state.get_telemetry_wire(), ensure_ascii=False)
            )
            while True:
                raw_text = await ws.receive_text()
                try:
                    msg = json.loads(raw_text)
                except json.JSONDecodeError:
                    continue

                if not isinstance(msg, dict):
                    continue

                msg_type = str(msg.get("type", "")).lower()
                if msg_type == "set_mode":
                    requested = str(msg.get("mode", "bypass"))
                    applied = state.set_mode(requested)
                    logger.info("App 切換模式：requested=%s -> applied=%s", requested, applied)
                    await app_hub.broadcast_telemetry()
                    await esp32_hub.broadcast_state(applied, state.is_enrolled)
                elif msg_type == "ping":
                    await ws.send_text(
                        json.dumps(state.get_telemetry_wire(), ensure_ascii=False)
                    )
        except WebSocketDisconnect:
            logger.info("Flutter App WebSocket 已斷線 (%s)", ws.client)
        except Exception as exc:
            logger.debug("Flutter App WebSocket 連線結束：%s", exc)
        finally:
            await app_hub.unregister(ws)

    async def _handle_esp32_ws(ws: WebSocket) -> None:
        await ws.accept()
        count = await esp32_hub.register(ws)
        stream_state = tse_engine.create_stream_state()
        if DEBUG_TAP_AUTO and count == 1 and not debug_tap.is_active:
            debug_tap.start(tag="auto")
        logger.info("ESP32-S3 音訊節點已連線 (%s)，目前節點數=%d", ws.client, count)

        try:
            while True:
                event = await ws.receive()
                event_type = event.get("type")
                if event_type == "websocket.disconnect":
                    break

                binary_data = event.get("bytes")
                if binary_data is not None:
                    chunks = split_pcm_into_chunks(binary_data)
                    out_parts: list[bytes] = []

                    for chunk in chunks:
                        completed_pcm = esp32_enroller.feed(chunk)
                        if completed_pcm is not None:
                            asyncio.create_task(_finalize_esp32_enrollment(completed_pcm))

                        cur_mode = state.mode
                        vp = state.get_voiceprint()

                        if cur_mode == "ai_denoise" and vp is not None:
                            sim_low, sim_high = state.get_speaker_thresholds()
                            res = await asyncio.to_thread(
                                tse_engine.process_chunk,
                                chunk,
                                mode=cur_mode,
                                voiceprint=vp,
                                stream_state=stream_state,
                                enable_async_verify=True,
                                sim_low=sim_low,
                                sim_high=sim_high,
                            )
                            # 端到端伺服器處理＋12ms 演算法對齊延遲
                            reported_latency = res.total_ms + (0.0 if res.gate_active else 12.0)
                        else:
                            # Bypass 直通不跨執行緒排程，達成次毫秒 (< 0.5ms) 極速回傳
                            res = tse_engine.process_chunk(
                                chunk,
                                mode="bypass",
                                voiceprint=vp,
                                stream_state=stream_state,
                                enable_async_verify=False,
                            )
                            reported_latency = res.total_ms

                        out_parts.append(res.pcm_bytes)
                        debug_tap.record_pair(chunk, res.pcm_bytes)
                        state.update_telemetry(
                            raw_rms=res.raw_rms,
                            clean_rms=res.clean_rms,
                            delta_snr_db=res.delta_snr_db,
                            latency_ms=reported_latency,
                            inference_ms=res.inference_ms,
                            speaker_similarity=res.speaker_similarity,
                            gate_active=res.gate_active,
                        )

                    await ws.send_bytes(b"".join(out_parts))
                    continue

                text_data = event.get("text")
                if text_data is not None:
                    # 支援 ESP32 發送文字心跳或除錯指令
                    await ws.send_text(
                        json.dumps(
                            {
                                "type": "ack",
                                "mode": state.mode,
                                "enrolled": state.is_enrolled,
                            },
                            ensure_ascii=False,
                        )
                    )
        except WebSocketDisconnect:
            logger.info("ESP32-S3 音訊節點已斷線 (%s)", ws.client)
        except Exception as exc:
            logger.warning("ESP32-S3 WebSocket 異常結束：%s", exc)
        finally:
            remaining = await esp32_hub.unregister(ws)
            logger.info("ESP32-S3 連線已清理，剩餘節點數=%d", remaining)
            await app_hub.broadcast_telemetry()

    @app.websocket("/ws/v1/esp32")
    async def websocket_esp32(ws: WebSocket) -> None:
        await _handle_esp32_ws(ws)

    @app.websocket("/ws/audio")
    async def websocket_esp32_alias(ws: WebSocket) -> None:
        await _handle_esp32_ws(ws)

    app.state.phone_call_hub = register_phone_call_routes(
        app,
        state=state,
        tse_engine=tse_engine,
        speaker_encoder=speaker_encoder,
    )

    return app


app = create_app()
