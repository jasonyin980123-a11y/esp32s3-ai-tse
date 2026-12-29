"""純 ASGI 外掛式手機應急播音轉發層（零修改既有 `app/` 程式碼）。

運作方式：
- 原封不動包覆既有 FastAPI `app.main:app`（包含完整 lifespan、HTTP 與 WebSocket 路由）。
- 當 ESP32-S3 透過 `/ws/v1/esp32`（或 `/ws/audio`）收到後端回傳的 640B PCM 音訊封包時，
  在 `tapped_send` 送回 ESP32 後，非阻塞複製一份給所有連線至 `/ws/v1/emergency/phone-out`
  的手機瀏覽器聽眾。
- 提供 `/phone-out` 獨立網頁，支援 iPhone Safari / Android Chrome 直接透過 HTTP 區域網播音。
- 若手機網路卡頓造成佇列滿溢，自動丟棄最舊音訊幀（drop-oldest），絕不拖慢或阻塞 ESP32。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from starlette.responses import HTMLResponse, JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

logger = logging.getLogger("tse.emergency_phone_out")

HTML_PATH = Path(__file__).with_name("phone_out.html")


@dataclass(eq=False)
class _ListenerSub:
    queue: asyncio.Queue[bytes]
    loop: asyncio.AbstractEventLoop | None


class AudioTapHub:
    """執行緒與跨事件迴圈安全的非阻塞 PCM 音訊旁路分發器。"""

    def __init__(self, default_queue_size: int = 8) -> None:
        self._default_queue_size = max(1, int(default_queue_size))
        self._lock = threading.Lock()
        self._subs: dict[asyncio.Queue[bytes], _ListenerSub] = {}
        self._chunks_forwarded: int = 0
        self._dropped_frames: int = 0

    def register(self, maxsize: int | None = None) -> asyncio.Queue[bytes]:
        cap = self._default_queue_size if maxsize is None else max(1, int(maxsize))
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=cap)
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._lock:
            self._subs[q] = _ListenerSub(queue=q, loop=loop)
            count = len(self._subs)
        logger.info("應急手機聽眾已連線，目前聽眾數=%d", count)
        return q

    def unregister(self, queue: asyncio.Queue[bytes]) -> None:
        with self._lock:
            removed = self._subs.pop(queue, None)
            count = len(self._subs)
        if removed is not None:
            logger.info("應急手機聽眾已離線，剩餘聽眾數=%d", count)

    def _enqueue_on_loop(self, queue: asyncio.Queue[bytes], pcm_bytes: bytes) -> None:
        dropped = 0
        if queue.full():
            try:
                queue.get_nowait()
                dropped += 1
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(pcm_bytes)
        except asyncio.QueueFull:
            dropped += 1
        if dropped:
            with self._lock:
                self._dropped_frames += dropped

    def publish_nowait(self, pcm_bytes: bytes) -> None:
        """同步非阻塞複製音訊給所有手機聽眾；佇列滿時丟棄最舊幀以維持低延遲。"""
        if not pcm_bytes:
            return

        with self._lock:
            if not self._subs:
                return
            self._chunks_forwarded += 1
            subs = list(self._subs.values())

        try:
            current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        for sub in subs:
            if sub.loop is None or sub.loop is current_loop:
                self._enqueue_on_loop(sub.queue, pcm_bytes)
            else:
                try:
                    sub.loop.call_soon_threadsafe(
                        self._enqueue_on_loop,
                        sub.queue,
                        pcm_bytes,
                    )
                except RuntimeError:
                    # 聽眾事件迴圈正在關閉，略過即可
                    pass

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": "ok",
                "listeners": len(self._subs),
                "chunks_forwarded": self._chunks_forwarded,
                "dropped_frames": self._dropped_frames,
            }


class PhoneOutAsgiWrapper:
    """無侵入包覆 FastAPI ASGI 應用，旁路轉發 ESP32 回傳音訊至 `/phone-out`。"""

    def __init__(self, inner_app: ASGIApp) -> None:
        self.inner_app = inner_app
        self.hub = AudioTapHub()
        self._html = HTML_PATH.read_text(encoding="utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")

        if scope_type == "lifespan":
            await self.inner_app(scope, receive, send)
            return

        if scope_type == "http":
            path = scope.get("path", "")
            if path in ("/phone-out", "/phone-out/"):
                response = HTMLResponse(
                    self._html,
                    headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
                return

            if path == "/api/v1/emergency/phone-out/status":
                response = JSONResponse(
                    self.hub.get_status(),
                    headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
                return

            await self.inner_app(scope, receive, send)
            return

        if scope_type == "websocket":
            path = scope.get("path", "")
            if path == "/ws/v1/emergency/phone-out":
                await self._handle_listener_ws(scope, receive, send)
                return

            if path in ("/ws/v1/esp32", "/ws/audio"):
                async def tapped_send(message: Message) -> None:
                    await send(message)
                    if message.get("type") == "websocket.send":
                        pcm_bytes = message.get("bytes")
                        if pcm_bytes:
                            self.hub.publish_nowait(pcm_bytes)

                await self.inner_app(scope, receive, tapped_send)
                return

            await self.inner_app(scope, receive, send)
            return

        await self.inner_app(scope, receive, send)

    async def _handle_listener_ws(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        ws = WebSocket(scope=scope, receive=receive, send=send)
        await ws.accept()
        queue = self.hub.register()

        async def _sender() -> None:
            while True:
                pcm_bytes = await queue.get()
                await ws.send_bytes(pcm_bytes)

        async def _receiver() -> None:
            while True:
                event = await ws.receive()
                if event.get("type") == "websocket.disconnect":
                    return

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())
        try:
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(exc, WebSocketDisconnect):
                    logger.debug("手機聽眾 WebSocket 結束：%s", exc)
        except Exception as exc:
            logger.debug("手機聽眾 WebSocket 例外：%s", exc)
        finally:
            self.hub.unregister(queue)


def create_phone_out_app(inner_app: ASGIApp | None = None) -> PhoneOutAsgiWrapper:
    if inner_app is None:
        from app.main import app as default_app

        inner_app = default_app
    return PhoneOutAsgiWrapper(inner_app)


app = create_phone_out_app()
