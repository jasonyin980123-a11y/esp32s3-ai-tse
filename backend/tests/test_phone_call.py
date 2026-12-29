"""整合測試：手機雙機即時通話房間（方案 A）與全域 ESP32-S3 狀態隔離驗證。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.audio_utils import generate_synthetic_speech_wav
from app.config import CHUNK_BYTES, EMBEDDING_DIM
from app.main import create_app


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def _recv_json_type(ws, expected_type: str, *, predicate=None, max_tries: int = 20) -> dict:
    for _ in range(max_tries):
        data = json.loads(ws.receive_text())
        if data.get("type") == expected_type and (predicate is None or predicate(data)):
            return data
    raise AssertionError(f"未在 {max_tries} 則訊息內收到 {expected_type}")


def test_two_peers_join_bypass_relay_and_rooms_listing(client: TestClient) -> None:
    sample_wav = generate_synthetic_speech_wav(seconds=6.0)
    chunk_640 = sample_wav[44 : 44 + CHUNK_BYTES]
    assert len(chunk_640) == CHUNK_BYTES

    with client.websocket_connect(
        "/ws/v1/call/room1?peer_id=peer_a&name=手機A&mode=bypass&loopback=false"
    ) as ws_a:
        init_a = _recv_json_type(ws_a, "room_state")
        assert init_a["room_id"] == "room1"
        assert init_a["self_peer_id"] == "peer_a"
        assert len(init_a["peers"]) == 1

        with client.websocket_connect(
            "/ws/v1/call/room1?peer_id=peer_b&name=手機B&mode=bypass&loopback=false"
        ) as ws_b:
            state_b = _recv_json_type(ws_b, "room_state", predicate=lambda d: len(d["peers"]) == 2)
            state_a = _recv_json_type(ws_a, "room_state", predicate=lambda d: len(d["peers"]) == 2)
            assert len(state_a["peers"]) == 2
            assert len(state_b["peers"]) == 2

            # GET /api/v1/call/rooms 正確列出 room1 與 2 名成員
            r_rooms = client.get("/api/v1/call/rooms")
            assert r_rooms.status_code == 200
            rooms_body = r_rooms.json()
            assert rooms_body["status"] == "ok"
            room1 = next((r for r in rooms_body["rooms"] if r["room_id"] == "room1"), None)
            assert room1 is not None
            assert room1["peer_count"] == 2

            # bypass 模式：peer_a 發送 640B，peer_b 收到位元一致 640B
            ws_a.send_bytes(chunk_640)
            relayed = ws_b.receive_bytes()
            assert relayed == chunk_640


def test_ai_denoise_with_peer_and_global_voiceprint_and_isolation(client: TestClient) -> None:
    # 確保全域狀態初始為 bypass 且無 ESP32 連線
    client.delete("/api/v1/enroll")
    status_before = client.get("/api/v1/status").json()["runtime"]
    assert status_before["mode"] == "bypass"
    assert status_before["esp32_clients"] == 0

    good_wav = generate_synthetic_speech_wav(seconds=6.0)
    pcm_payload = good_wav[44 : 44 + CHUNK_BYTES * 6]

    # 1. 上傳全域聲紋，驗證通話房可透過 use_global_voiceprint=true 使用
    assert (
        client.post(
            "/api/v1/enroll",
            files={"file": ("global.wav", good_wav, "audio/wav")},
        ).status_code
        == 200
    )

    # 2. 上傳專屬聲紋給 peer_a
    r_peer_enroll = client.post(
        "/api/v1/call/rooms/room_ai/enroll?peer_id=peer_a",
        files={"file": ("peer_a.wav", good_wav, "audio/wav")},
    )
    assert r_peer_enroll.status_code == 200
    enroll_json = r_peer_enroll.json()
    assert enroll_json["success"] is True
    assert enroll_json["embedding_dim"] == EMBEDDING_DIM
    assert enroll_json["room_id"] == "room_ai"
    assert enroll_json["peer_id"] == "peer_a"

    with client.websocket_connect(
        "/ws/v1/call/room_ai?peer_id=peer_a&name=手機A&mode=bypass&use_global_voiceprint=true"
    ) as ws_a:
        init_a = _recv_json_type(ws_a, "room_state")
        assert init_a["has_peer_voiceprint"] is True
        assert init_a["has_voiceprint"] is True

        with client.websocket_connect(
            "/ws/v1/call/room_ai?peer_id=peer_b&name=手機B&mode=bypass&use_global_voiceprint=true"
        ) as ws_b:
            _recv_json_type(ws_b, "room_state", predicate=lambda d: len(d["peers"]) == 2)
            _recv_json_type(ws_a, "room_state", predicate=lambda d: len(d["peers"]) == 2)

            # peer_a 切換 ai_denoise
            ws_a.send_text(json.dumps({"type": "set_mode", "mode": "ai_denoise"}))
            updated_a = _recv_json_type(
                ws_a, "room_state", predicate=lambda d: d.get("mode") == "ai_denoise"
            )
            assert updated_a["mode"] == "ai_denoise"
            # 消費 broadcast_room_state 推送給 peer_b 的更新訊息
            _recv_json_type(
                ws_b,
                "room_state",
                predicate=lambda d: any(
                    p.get("peer_id") == "peer_a" and p.get("mode") == "ai_denoise"
                    for p in d.get("peers", [])
                ),
            )

            # 發送多個 640B 音訊封包，驗證 peer_b 收到等長 640B，peer_a 收到 call_telemetry
            for i in range(6):
                chunk = pcm_payload[i * CHUNK_BYTES : (i + 1) * CHUNK_BYTES]
                ws_a.send_bytes(chunk)
                reply = ws_b.receive_bytes()
                assert len(reply) == CHUNK_BYTES

            telemetry = _recv_json_type(ws_a, "call_telemetry")
            assert telemetry["mode"] == "ai_denoise"
            assert telemetry["rx_packets"] >= 1
            assert telemetry["tx_packets"] >= 1

    # 3. 清除專屬聲紋後驗證移除結果
    r_del = client.delete("/api/v1/call/rooms/room_ai/enroll?peer_id=peer_a")
    assert r_del.status_code == 200
    assert r_del.json()["removed"] is True

    # 4. 隔離性驗證：全域狀態未受通話房影響
    status_after = client.get("/api/v1/status").json()["runtime"]
    assert status_after["mode"] == "bypass"
    assert status_after["esp32_clients"] == 0

    # 清理全域聲紋恢復預設
    client.delete("/api/v1/enroll")


def test_loopback_mode_self_echo(client: TestClient) -> None:
    sample_wav = generate_synthetic_speech_wav(seconds=6.0)
    chunk_640 = sample_wav[44 : 44 + CHUNK_BYTES]

    with client.websocket_connect(
        "/ws/v1/call/room_loop?peer_id=solo&name=耳機自測&mode=bypass&loopback=true"
    ) as ws_solo:
        init = _recv_json_type(ws_solo, "room_state")
        assert init["loopback"] is True

        ws_solo.send_bytes(chunk_640)
        echoed = ws_solo.receive_bytes()
        assert echoed == chunk_640
