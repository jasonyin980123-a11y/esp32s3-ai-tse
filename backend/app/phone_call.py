"""手機雙機即時通話房間模組（方案 A —— 純新增功能，與 ESP32-S3 / 主控台完全隔離）。

端點清單：
1. `GET    /api/v1/call/rooms`：查詢目前所有通話房間與在線成員。
2. `POST   /api/v1/call/rooms/{room_id}/enroll?peer_id=...`：上傳 5～10 秒 16kHz 單聲道 WAV 註冊該通話端專屬聲紋。
3. `DELETE /api/v1/call/rooms/{room_id}/enroll?peer_id=...`：清除該通話端專屬聲紋。
4. `WS     /ws/v1/call/{room_id}`：雙向 640 Bytes (20ms) 16kHz 16-bit Mono PCM 通話串流，
   支援 `bypass` / `ai_denoise` 即時切換、`loopback` 單機耳機自測與 `use_global_voiceprint` 沿用主控台聲紋。

隔離保證：
- 絕不修改全域 `RuntimeState`（不更動 `state.mode`、`state._esp32_clients` 或 `state._voiceprint`）。
- 每個通話成員皆配置獨立 `stream_state`（由 `tse_engine.create_stream_state()` 產生），彼此不干擾。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from .audio_utils import (
    AudioValidationError,
    decode_enrollment_wav,
    extract_spectral_profile,
    split_pcm_into_chunks,
    vad_trim_and_normalize,
)
from .config import EMBEDDING_DIM
from .speaker_encoder import SpeakerEncoder
from .state import RuntimeState, VoiceprintRecord
from .tse_engine import ChunkProcessResult, RealTimeTseEngine

logger = logging.getLogger("tse.phone_call")

CallMode = Literal["bypass", "ai_denoise"]

TELEMETRY_MIN_INTERVAL_SEC = 0.10  # 約 10 Hz 節流推送給發話端


def _normalize_room_id(raw: str) -> str:
    cleaned = raw.strip()
    return cleaned if cleaned else "room1"


def _normalize_mode(raw: str) -> CallMode:
    return "ai_denoise" if str(raw).strip().lower() == "ai_denoise" else "bypass"


@dataclass
class CallPeer:
    peer_id: str
    name: str
    room_id: str
    ws: WebSocket
    stream_state: Any
    mode: CallMode = "bypass"
    loopback: bool = False
    use_global_voiceprint: bool = True
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rx_packets: int = 0
    tx_packets: int = 0
    last_telemetry_ts: float = 0.0
    joined_at: float = field(default_factory=time.time)


class PhoneCallHub:
    """管理所有手機通話房間、專屬聲紋快取與非阻塞即時轉發。"""

    def __init__(self) -> None:
        self._rooms: dict[str, dict[str, CallPeer]] = {}
        self._peer_voiceprints: dict[tuple[str, str], VoiceprintRecord] = {}
        self._lock = asyncio.Lock()
        # 保護並發呼叫 ONNX/CUDA TSE 推論，避免 MX350 2GB VRAM kernel 搶佔衝突
        self._inference_lock = threading.Lock()

    def get_peer_voiceprint(self, room_id: str, peer_id: str) -> VoiceprintRecord | None:
        return self._peer_voiceprints.get((room_id, peer_id))

    def set_peer_voiceprint(
        self,
        room_id: str,
        peer_id: str,
        record: VoiceprintRecord,
    ) -> None:
        self._peer_voiceprints[(room_id, peer_id)] = record

    def clear_peer_voiceprint(self, room_id: str, peer_id: str) -> bool:
        return self._peer_voiceprints.pop((room_id, peer_id), None) is not None

    def get_effective_voiceprint(
        self,
        peer: CallPeer,
        global_state: RuntimeState,
    ) -> VoiceprintRecord | None:
        peer_vp = self._peer_voiceprints.get((peer.room_id, peer.peer_id))
        if peer_vp is not None:
            return peer_vp
        if peer.use_global_voiceprint:
            return global_state.get_voiceprint()
        return None

    def resolve_mode(
        self,
        peer: CallPeer,
        requested_mode: str,
        global_state: RuntimeState,
    ) -> CallMode:
        normalized = _normalize_mode(requested_mode)
        if normalized == "ai_denoise" and self.get_effective_voiceprint(peer, global_state) is None:
            return "bypass"
        return normalized

    def run_tse_serialized(
        self,
        tse_engine: RealTimeTseEngine,
        chunk: bytes,
        *,
        mode: CallMode,
        voiceprint: VoiceprintRecord | None,
        stream_state: Any,
        enable_async_verify: bool,
    ) -> ChunkProcessResult:
        with self._inference_lock:
            return tse_engine.process_chunk(
                chunk,
                mode=mode,
                voiceprint=voiceprint,
                stream_state=stream_state,
                enable_async_verify=enable_async_verify,
            )

    async def register_peer(self, peer: CallPeer) -> None:
        async with self._lock:
            room = self._rooms.setdefault(peer.room_id, {})
            room[peer.peer_id] = peer

    async def unregister_peer(self, peer: CallPeer) -> None:
        async with self._lock:
            room = self._rooms.get(peer.room_id)
            if room is None:
                return
            current = room.get(peer.peer_id)
            if current is peer:
                room.pop(peer.peer_id, None)
            if not room:
                self._rooms.pop(peer.room_id, None)

    async def get_room_peers(self, room_id: str) -> list[CallPeer]:
        async with self._lock:
            room = self._rooms.get(room_id)
            if not room:
                return []
            return list(room.values())

    async def get_peer(self, room_id: str, peer_id: str) -> CallPeer | None:
        async with self._lock:
            room = self._rooms.get(room_id)
            if not room:
                return None
            return room.get(peer_id)

    async def list_rooms(self) -> list[dict[str, Any]]:
        async with self._lock:
            summary: list[dict[str, Any]] = []
            for room_id, peers_map in self._rooms.items():
                peers_list = [
                    {
                        "peer_id": p.peer_id,
                        "name": p.name,
                        "mode": p.mode,
                        "loopback": p.loopback,
                    }
                    for p in peers_map.values()
                ]
                summary.append(
                    {
                        "room_id": room_id,
                        "peer_count": len(peers_list),
                        "peers": peers_list,
                    }
                )
            return summary

    def build_room_state_payload(
        self,
        peer: CallPeer,
        peers_snapshot: list[CallPeer],
        global_state: RuntimeState,
    ) -> dict[str, Any]:
        has_peer_vp = (peer.room_id, peer.peer_id) in self._peer_voiceprints
        global_enrolled = global_state.is_enrolled
        has_effective_vp = has_peer_vp or (peer.use_global_voiceprint and global_enrolled)
        return {
            "type": "room_state",
            "room_id": peer.room_id,
            "self_peer_id": peer.peer_id,
            "mode": peer.mode,
            "loopback": peer.loopback,
            "use_global_voiceprint": peer.use_global_voiceprint,
            "has_peer_voiceprint": has_peer_vp,
            "has_voiceprint": has_effective_vp,
            "global_enrolled": global_enrolled,
            "peers": [
                {
                    "peer_id": p.peer_id,
                    "name": p.name,
                    "mode": p.mode,
                }
                for p in peers_snapshot
            ],
        }

    async def safe_send_text(self, peer: CallPeer, payload_str: str) -> bool:
        try:
            async with peer.send_lock:
                await peer.ws.send_text(payload_str)
            return True
        except Exception:
            return False

    async def safe_send_bytes(self, peer: CallPeer, data: bytes) -> bool:
        try:
            async with peer.send_lock:
                await peer.ws.send_bytes(data)
            return True
        except Exception:
            return False

    async def send_room_state_to_peer(
        self,
        peer: CallPeer,
        global_state: RuntimeState,
    ) -> None:
        peers = await self.get_room_peers(peer.room_id)
        payload = self.build_room_state_payload(peer, peers, global_state)
        await self.safe_send_text(peer, json.dumps(payload, ensure_ascii=False))

    async def broadcast_room_state(
        self,
        room_id: str,
        global_state: RuntimeState,
    ) -> None:
        peers = await self.get_room_peers(room_id)
        if not peers:
            return
        await asyncio.gather(
            *(
                self.safe_send_text(
                    p,
                    json.dumps(
                        self.build_room_state_payload(p, peers, global_state),
                        ensure_ascii=False,
                    ),
                )
                for p in peers
            ),
            return_exceptions=True,
        )


def register_phone_call_routes(
    app: FastAPI,
    *,
    state: RuntimeState,
    tse_engine: RealTimeTseEngine,
    speaker_encoder: SpeakerEncoder,
) -> PhoneCallHub:
    """註冊手機雙機即時通話房間 HTTP 與 WebSocket 路由，不更動任何既有端點。"""
    hub = PhoneCallHub()

    @app.get("/api/v1/call/rooms")
    async def list_call_rooms() -> dict[str, Any]:
        rooms = await hub.list_rooms()
        return {
            "status": "ok",
            "room_count": len(rooms),
            "rooms": rooms,
        }

    @app.post("/api/v1/call/rooms/{room_id}/enroll")
    async def enroll_call_peer_voiceprint(
        room_id: str,
        peer_id: str = Query(..., min_length=1, description="通話成員唯一識別碼"),
        file: UploadFile = File(...),
    ) -> JSONResponse:
        norm_room = _normalize_room_id(room_id)
        norm_peer = peer_id.strip()
        if not norm_peer:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "success": False,
                    "message": "peer_id 不可為空白。",
                },
            )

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
                    "room_id": norm_room,
                    "peer_id": norm_peer,
                    "duration_sec": 0.0,
                    "embedding_dim": 0,
                    "message": str(exc),
                },
            )
        except Exception as exc:
            logger.exception("通話專屬聲紋註冊失敗")
            raise HTTPException(status_code=500, detail=f"通話聲紋抽取失敗：{exc}") from exc

        hub.set_peer_voiceprint(norm_room, norm_peer, record)
        await hub.broadcast_room_state(norm_room, state)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        logger.info(
            "通話專屬聲紋註冊完成 | room=%s | peer=%s | dur=%.2fs (voiced=%.2fs) | dim=%d | %.1f ms",
            norm_room,
            norm_peer,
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
                "room_id": norm_room,
                "peer_id": norm_peer,
                "duration_sec": round(record.duration_sec, 2),
                "voiced_duration_sec": round(record.voiced_duration_sec, 2),
                "embedding_dim": int(record.embedding.shape[0]),
                "embedding_norm": round(emb_norm, 6),
                "encoder": record.encoder_name,
                "elapsed_ms": round(elapsed_ms, 1),
                "message": (
                    f"已註冊通話專屬聲紋（有效語音 {record.voiced_duration_sec:.1f} 秒，"
                    f"{int(record.embedding.shape[0])} 維向量）。"
                ),
            },
        )

    @app.delete("/api/v1/call/rooms/{room_id}/enroll")
    async def delete_call_peer_voiceprint(
        room_id: str,
        peer_id: str = Query(..., min_length=1, description="通話成員唯一識別碼"),
    ) -> dict[str, Any]:
        norm_room = _normalize_room_id(room_id)
        norm_peer = peer_id.strip()
        removed = hub.clear_peer_voiceprint(norm_room, norm_peer)

        peer = await hub.get_peer(norm_room, norm_peer)
        if peer is not None:
            peer.mode = hub.resolve_mode(peer, peer.mode, state)
        await hub.broadcast_room_state(norm_room, state)
        return {
            "status": "ok",
            "room_id": norm_room,
            "peer_id": norm_peer,
            "removed": removed,
            "message": "已清除此通話端專屬聲紋。" if removed else "此通話端目前無專屬聲紋。",
        }

    @app.websocket("/ws/v1/call/{room_id}")
    async def websocket_phone_call(
        ws: WebSocket,
        room_id: str,
        peer_id: str | None = Query(default=None),
        name: str = Query(default="手機端"),
        mode: str = Query(default="bypass"),
        loopback: bool = Query(default=False),
        use_global_voiceprint: bool = Query(default=True),
    ) -> None:
        await ws.accept()
        norm_room = _normalize_room_id(room_id)
        resolved_peer_id = (peer_id or "").strip() or f"peer-{uuid.uuid4().hex[:8]}"
        resolved_name = name.strip() or "手機端"

        peer = CallPeer(
            peer_id=resolved_peer_id,
            name=resolved_name,
            room_id=norm_room,
            ws=ws,
            stream_state=tse_engine.create_stream_state(),
            mode="bypass",
            loopback=bool(loopback),
            use_global_voiceprint=bool(use_global_voiceprint),
        )
        peer.mode = hub.resolve_mode(peer, mode, state)

        await hub.register_peer(peer)
        logger.info(
            "手機通話端加入 | room=%s | peer=%s (%s) | mode=%s | loopback=%s",
            norm_room,
            peer.peer_id,
            peer.name,
            peer.mode,
            peer.loopback,
        )
        await hub.broadcast_room_state(norm_room, state)

        try:
            while True:
                event = await ws.receive()
                event_type = event.get("type")
                if event_type == "websocket.disconnect":
                    break

                binary_data = event.get("bytes")
                if binary_data is not None:
                    chunks = split_pcm_into_chunks(binary_data)
                    if not chunks:
                        continue

                    out_parts: list[bytes] = []
                    last_res: ChunkProcessResult | None = None
                    last_latency_ms = 0.0

                    for chunk in chunks:
                        vp = hub.get_effective_voiceprint(peer, state)
                        if peer.mode == "ai_denoise" and vp is not None:
                            res = await asyncio.to_thread(
                                hub.run_tse_serialized,
                                tse_engine,
                                chunk,
                                mode="ai_denoise",
                                voiceprint=vp,
                                stream_state=peer.stream_state,
                                enable_async_verify=True,
                            )
                            last_latency_ms = res.total_ms + (0.0 if res.gate_active else 12.0)
                        else:
                            res = tse_engine.process_chunk(
                                chunk,
                                mode="bypass",
                                voiceprint=vp,
                                stream_state=peer.stream_state,
                                enable_async_verify=False,
                            )
                            last_latency_ms = res.total_ms

                        out_parts.append(res.pcm_bytes)
                        last_res = res

                    out_bytes = b"".join(out_parts)
                    peer.rx_packets += len(chunks)

                    if peer.loopback:
                        sent = await hub.safe_send_bytes(peer, out_bytes)
                        if sent:
                            peer.tx_packets += len(chunks)
                    else:
                        peers_snapshot = await hub.get_room_peers(norm_room)
                        targets = [p for p in peers_snapshot if p.peer_id != peer.peer_id]
                        if targets:
                            results = await asyncio.gather(
                                *(hub.safe_send_bytes(t, out_bytes) for t in targets),
                                return_exceptions=True,
                            )
                            for ok in results:
                                if ok is True:
                                    peer.tx_packets += len(chunks)

                    now = time.monotonic()
                    if last_res is not None and (now - peer.last_telemetry_ts) >= TELEMETRY_MIN_INTERVAL_SEC:
                        peer.last_telemetry_ts = now
                        telemetry_payload = {
                            "type": "call_telemetry",
                            "room_id": norm_room,
                            "peer_id": peer.peer_id,
                            "mode": peer.mode,
                            "raw_rms": round(float(last_res.raw_rms), 4),
                            "clean_rms": round(float(last_res.clean_rms), 4),
                            "delta_snr_db": round(float(last_res.delta_snr_db), 2),
                            "inference_ms": round(float(last_res.inference_ms), 2),
                            "latency_ms": round(float(last_latency_ms), 2),
                            "speaker_similarity": round(float(last_res.speaker_similarity), 3),
                            "gate_active": bool(last_res.gate_active),
                            "rx_packets": peer.rx_packets,
                            "tx_packets": peer.tx_packets,
                        }
                        await hub.safe_send_text(
                            peer,
                            json.dumps(telemetry_payload, ensure_ascii=False),
                        )
                    continue

                text_data = event.get("text")
                if text_data is not None:
                    try:
                        msg = json.loads(text_data)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue

                    msg_type = str(msg.get("type", "")).strip().lower()
                    if msg_type == "set_mode":
                        requested = str(msg.get("mode", "bypass"))
                        peer.mode = hub.resolve_mode(peer, requested, state)
                        logger.info(
                            "通話成員切換模式 | room=%s | peer=%s | %s -> %s",
                            norm_room,
                            peer.peer_id,
                            requested,
                            peer.mode,
                        )
                        await hub.broadcast_room_state(norm_room, state)
                    elif msg_type == "set_options":
                        if "loopback" in msg:
                            peer.loopback = bool(msg["loopback"])
                        if "use_global_voiceprint" in msg:
                            peer.use_global_voiceprint = bool(msg["use_global_voiceprint"])
                        peer.mode = hub.resolve_mode(peer, peer.mode, state)
                        await hub.broadcast_room_state(norm_room, state)
                    elif msg_type == "ping":
                        await hub.send_room_state_to_peer(peer, state)
        except WebSocketDisconnect:
            logger.info("手機通話端正常離線 | room=%s | peer=%s", norm_room, peer.peer_id)
        except Exception as exc:
            logger.warning("手機通話 WebSocket 異常結束 (%s/%s)：%s", norm_room, peer.peer_id, exc)
        finally:
            await hub.unregister_peer(peer)
            await hub.broadcast_room_state(norm_room, state)
            logger.info("手機通話端已清理 | room=%s | peer=%s", norm_room, peer.peer_id)

    return hub
