"""測試獨立應急手機播音轉發層 (`emergency_phone_out`) 與既有路由相容性。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.audio_utils import generate_synthetic_speech_wav
from app.config import CHUNK_BYTES
from app.main import create_app
from emergency_phone_out.server import AudioTapHub, create_phone_out_app


@pytest.fixture(scope="module")
def client() -> TestClient:
    wrapped_app = create_phone_out_app(create_app())
    with TestClient(wrapped_app) as tc:
        yield tc


def test_audio_tap_hub_drop_oldest_is_deterministic() -> None:
    hub = AudioTapHub(default_queue_size=3)
    q = hub.register()

    for i in range(6):
        hub.publish_nowait(bytes([i]) * CHUNK_BYTES)

    status = hub.get_status()
    assert status["listeners"] == 1
    assert status["chunks_forwarded"] == 6
    assert status["dropped_frames"] == 3

    retained = [q.get_nowait()[0] for _ in range(3)]
    assert retained == [3, 4, 5]

    hub.unregister(q)
    assert hub.get_status()["listeners"] == 0


def test_phone_out_page_and_existing_routes_intact(client: TestClient) -> None:
    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"
    assert r_health.json()["tse_loaded"] is True

    r_status = client.get("/api/v1/status")
    assert r_status.status_code == 200
    assert r_status.json()["status"] == "ok"

    r_page = client.get("/phone-out")
    assert r_page.status_code == 200
    assert "text/html" in r_page.headers.get("content-type", "")
    assert "/ws/v1/emergency/phone-out" in r_page.text
    assert "AudioContext" in r_page.text

    r_tap_status = client.get("/api/v1/emergency/phone-out/status")
    assert r_tap_status.status_code == 200
    assert r_tap_status.json()["status"] == "ok"
    assert r_tap_status.json()["listeners"] == 0


def test_esp32_audio_stream_relays_to_phone_listeners(client: TestClient) -> None:
    sample_wav = generate_synthetic_speech_wav(seconds=1.0)
    chunks = [
        sample_wav[44 + i * CHUNK_BYTES : 44 + (i + 1) * CHUNK_BYTES]
        for i in range(3)
    ]
    assert all(len(c) == CHUNK_BYTES for c in chunks)

    # 確保處於 bypass，方便比對回傳與轉發 PCM 位元完全一致
    client.post("/api/v1/mode", json={"mode": "bypass"})

    with client.websocket_connect("/ws/v1/emergency/phone-out") as ws_p1:
        with client.websocket_connect("/ws/v1/emergency/phone-out") as ws_p2:
            assert client.get("/api/v1/emergency/phone-out/status").json()["listeners"] == 2

            with client.websocket_connect("/ws/v1/esp32") as ws_esp:
                for chunk in chunks:
                    ws_esp.send_bytes(chunk)
                    esp_reply = ws_esp.receive_bytes()
                    p1_audio = ws_p1.receive_bytes()
                    p2_audio = ws_p2.receive_bytes()
                    assert esp_reply == chunk
                    assert p1_audio == chunk
                    assert p2_audio == chunk

    st = client.get("/api/v1/emergency/phone-out/status").json()
    assert st["listeners"] == 0
    assert st["chunks_forwarded"] >= 3


def test_slow_listener_does_not_block_esp32(client: TestClient) -> None:
    sample_wav = generate_synthetic_speech_wav(seconds=1.0)
    chunk = sample_wav[44 : 44 + CHUNK_BYTES]
    assert len(chunk) == CHUNK_BYTES

    client.post("/api/v1/mode", json={"mode": "bypass"})
    before = client.get("/api/v1/emergency/phone-out/status").json()["chunks_forwarded"]

    with client.websocket_connect("/ws/v1/emergency/phone-out"):
        with client.websocket_connect("/ws/v1/esp32") as ws_esp:
            # 連續送出 20 幀且手機端刻意不讀取，驗證 ESP32 仍能完整收到所有回覆且不卡死
            for _ in range(20):
                ws_esp.send_bytes(chunk)
                reply = ws_esp.receive_bytes()
                assert reply == chunk

    st = client.get("/api/v1/emergency/phone-out/status").json()
    assert st["listeners"] == 0
    assert st["chunks_forwarded"] >= before + 20
