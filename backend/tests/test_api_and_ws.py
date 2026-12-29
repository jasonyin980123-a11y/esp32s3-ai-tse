"""整合測試：FastAPI HTTP 聲紋註冊、Flutter JSON WebSocket 與 ESP32 640B Binary WebSocket。"""

from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.audio_utils import generate_synthetic_speech_wav
from app.config import CHUNK_BYTES, CHUNK_SAMPLES, EMBEDDING_DIM, SAMPLE_RATE
from app.main import create_app


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def test_health_and_status_endpoints(client: TestClient) -> None:
    r_health = client.get("/health")
    assert r_health.status_code == 200
    body = r_health.json()
    assert body["status"] == "ok"
    assert body["tse_loaded"] is True

    r_status = client.get("/api/v1/status")
    assert r_status.status_code == 200
    s_body = r_status.json()
    assert s_body["status"] == "ok"
    assert "compute" in s_body and "runtime" in s_body


def test_enroll_rejects_short_audio_and_accepts_6s_wav(client: TestClient) -> None:
    # 1. 過短音訊 -> 400
    short_wav = generate_synthetic_speech_wav(seconds=2.5)
    r_bad = client.post(
        "/api/v1/enroll",
        files={"file": ("short.wav", short_wav, "audio/wav")},
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["success"] is False

    # 2. 合規 6 秒 16kHz Mono WAV -> 200（完整對應 Flutter EnrollmentResult.fromJson）
    good_wav = generate_synthetic_speech_wav(seconds=6.0)
    r_ok = client.post(
        "/api/v1/enroll",
        files={"file": ("voiceprint.wav", good_wav, "audio/wav")},
    )
    assert r_ok.status_code == 200
    data = r_ok.json()
    assert data["status"] == "ok"
    assert data["success"] is True
    assert data["embedding_dim"] == EMBEDDING_DIM
    assert abs(data["embedding_norm"] - 1.0) < 1e-3
    assert data["duration_sec"] >= 5.5


def test_app_ws_mode_switch_and_esp32_640b_streaming(client: TestClient) -> None:
    # 先清除狀態確認未註冊時無法誤開 ai_denoise
    r_del = client.delete("/api/v1/enroll")
    assert r_del.status_code == 200

    with client.websocket_connect("/ws/v1/app") as ws_app:
        init_frame = json.loads(ws_app.receive_text())
        assert init_frame["type"] == "telemetry"
        assert init_frame["mode"] == "bypass"
        assert init_frame["enrolled"] is False

        # 未註冊要求切換 ai_denoise -> 安全維持 bypass
        ws_app.send_text(json.dumps({"type": "set_mode", "mode": "ai_denoise"}))
        after_blocked = json.loads(ws_app.receive_text())
        assert after_blocked["mode"] == "bypass"

        # 完成聲紋註冊
        good_wav = generate_synthetic_speech_wav(seconds=6.0)
        r_ok = client.post(
            "/api/v1/enroll",
            files={"file": ("voiceprint.wav", good_wav, "audio/wav")},
        )
        assert r_ok.status_code == 200

        # 切換至 ai_denoise
        ws_app.send_text(json.dumps({"type": "set_mode", "mode": "ai_denoise"}))
        mode_frame = None
        for _ in range(30):
            candidate = json.loads(ws_app.receive_text())
            if candidate.get("mode") == "ai_denoise" and candidate.get("enrolled") is True:
                mode_frame = candidate
                break
        assert mode_frame is not None

        # 模擬 ESP32-S3 透過 /ws/v1/esp32 串流 640 Bytes 二進位音訊封包
        pcm_payload = good_wav[44 : 44 + CHUNK_BYTES * 8]
        with client.websocket_connect("/ws/v1/esp32") as ws_esp:
            for i in range(8):
                chunk = pcm_payload[i * CHUNK_BYTES : (i + 1) * CHUNK_BYTES]
                ws_esp.send_bytes(chunk)
                reply = ws_esp.receive_bytes()
                assert len(reply) == CHUNK_BYTES

            # 測試 ping 心跳可立即收到最新遙測幀（且 esp32_connected == True）
            ws_app.send_text(json.dumps({"type": "ping", "mode": "ai_denoise"}))
            ping_reply = None
            for _ in range(30):
                frame = json.loads(ws_app.receive_text())
                if frame.get("esp32_connected") is True:
                    ping_reply = frame
                    break
            assert ping_reply is not None
            assert ping_reply["raw_rms"] >= 0.0

        # 切回 bypass 測試位元級原音直通
        ws_app.send_text(json.dumps({"type": "set_mode", "mode": "bypass"}))
        with client.websocket_connect("/ws/v1/esp32") as ws_esp:
            chunk = pcm_payload[:CHUNK_BYTES]
            ws_esp.send_bytes(chunk)
            echo = ws_esp.receive_bytes()
            assert echo == chunk


def test_debug_tap_records_paired_16k_mono_wavs(client: TestClient) -> None:
    good_wav = generate_synthetic_speech_wav(seconds=6.0)
    pcm_payload = good_wav[44 : 44 + CHUNK_BYTES * 4]

    r_start = client.post(
        "/api/v1/debug/record/start",
        json={"tag": "pytest_tap", "max_seconds": 30},
    )
    assert r_start.status_code == 200
    tap_start = r_start.json()["debug_tap"]
    assert tap_start["active"] is True
    session_dir = Path(tap_start["session_dir"])

    try:
        with client.websocket_connect("/ws/v1/esp32") as ws_esp:
            for i in range(4):
                chunk = pcm_payload[i * CHUNK_BYTES : (i + 1) * CHUNK_BYTES]
                ws_esp.send_bytes(chunk)
                reply = ws_esp.receive_bytes()
                assert len(reply) == CHUNK_BYTES

        r_status = client.get("/api/v1/debug/record/status")
        assert r_status.status_code == 200
        assert r_status.json()["debug_tap"]["chunks_written"] == 4

        r_stop = client.post("/api/v1/debug/record/stop")
        assert r_stop.status_code == 200
        tap_stop = r_stop.json()["debug_tap"]
        assert tap_stop["active"] is False
        assert tap_stop["chunks_written"] == 4

        for key in ("raw_wav_path", "clean_wav_path"):
            wav_path = Path(tap_stop[key])
            assert wav_path.exists()
            with wave.open(str(wav_path), "rb") as wf:
                assert wf.getnchannels() == 1
                assert wf.getsampwidth() == 2
                assert wf.getframerate() == SAMPLE_RATE
                assert wf.getnframes() == 4 * CHUNK_SAMPLES
    finally:
        client.post("/api/v1/debug/record/stop")
        if session_dir.exists():
            shutil.rmtree(session_dir, ignore_errors=True)


def test_esp32_hub_pushes_mode_change_ack_immediately(client: TestClient) -> None:
    good_wav = generate_synthetic_speech_wav(seconds=6.0)
    r_ok = client.post(
        "/api/v1/enroll",
        files={"file": ("voiceprint.wav", good_wav, "audio/wav")},
    )
    assert r_ok.status_code == 200

    with client.websocket_connect("/ws/v1/app") as ws_app:
        _ = json.loads(ws_app.receive_text())
        ws_app.send_text(json.dumps({"type": "set_mode", "mode": "bypass"}))
        _ = json.loads(ws_app.receive_text())

        with client.websocket_connect("/ws/v1/esp32") as ws_esp:
            ws_app.send_text(json.dumps({"type": "set_mode", "mode": "ai_denoise"}))

            pushed_ack = json.loads(ws_esp.receive_text())
            assert pushed_ack["type"] == "ack"
            assert pushed_ack["mode"] == "ai_denoise"
            assert pushed_ack["enrolled"] is True

            ws_app.send_text(json.dumps({"type": "set_mode", "mode": "bypass"}))
            pushed_bypass = json.loads(ws_esp.receive_text())
            assert pushed_bypass["type"] == "ack"
            assert pushed_bypass["mode"] == "bypass"
            assert pushed_bypass["enrolled"] is True


def test_thresholds_api_and_esp32_direct_enrollment(client: TestClient) -> None:
    import time

    try:
        # 1. 動態調整門檻 API 與邊界夾限
        r_get = client.get("/api/v1/tse/thresholds")
        assert r_get.status_code == 200
        init_t = r_get.json()
        assert init_t["sim_low"] == pytest.approx(0.28, abs=1e-3)
        assert init_t["sim_high"] == pytest.approx(0.42, abs=1e-3)

        r_set = client.post("/api/v1/tse/thresholds", json={"sim_low": 0.36, "sim_high": 0.50})
        assert r_set.status_code == 200
        assert r_set.json()["sim_low"] == pytest.approx(0.36, abs=1e-3)
        assert r_set.json()["sim_high"] == pytest.approx(0.50, abs=1e-3)

        r_clamp = client.post("/api/v1/tse/thresholds", json={"sim_low": 0.99, "sim_high": 0.10})
        assert r_clamp.status_code == 200
        assert r_clamp.json()["sim_low"] == pytest.approx(0.85, abs=1e-3)
        assert r_clamp.json()["sim_high"] == pytest.approx(0.90, abs=1e-3)

        # 2. 未連線 ESP32 時啟動直接錄製須回傳 400
        client.delete("/api/v1/enroll")
        r_no_esp = client.post("/api/v1/enroll/esp32", json={"duration_sec": 5.0})
        assert r_no_esp.status_code == 400

        # 3. 連線模擬 ESP32 並串流 5.0 秒 (250 × 640B) 完成同麥克風聲紋註冊
        good_wav = generate_synthetic_speech_wav(seconds=5.5)
        pcm_5s = good_wav[44 : 44 + CHUNK_BYTES * 250]
        assert len(pcm_5s) == CHUNK_BYTES * 250

        with client.websocket_connect("/ws/v1/esp32") as ws_esp:
            r_start = client.post("/api/v1/enroll/esp32", json={"duration_sec": 5.0})
            assert r_start.status_code == 200
            assert r_start.json()["enroll"]["status"] == "recording"

            # bypass 模式下分段傳送 250 幀（每批 25 幀加速測試）
            for start_idx in range(0, len(pcm_5s), CHUNK_BYTES * 25):
                batch = pcm_5s[start_idx : start_idx + CHUNK_BYTES * 25]
                ws_esp.send_bytes(batch)
                reply = ws_esp.receive_bytes()
                assert len(reply) == len(batch)

            final_status = None
            for _ in range(80):
                st = client.get("/api/v1/enroll/esp32/status").json()["enroll"]
                if st["status"] in {"done", "error"}:
                    final_status = st
                    break
                time.sleep(0.05)

            assert final_status is not None
            assert final_status["status"] == "done", f"ESP32 enroll failed: {final_status}"
            assert final_status["result"]["embedding_dim"] == EMBEDDING_DIM

        runtime = client.get("/api/v1/status").json()["runtime"]
        assert runtime["enrolled"] is True
    finally:
        client.post("/api/v1/tse/thresholds", json={"sim_low": 0.28, "sim_high": 0.42})
        client.delete("/api/v1/enroll")
