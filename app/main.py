"""
HomeOS portal — app/main.py
Page d'accueil de l'écosystème : liste les services qui s'annoncent sur MQTT,
fusionne leur état avec une sonde /health, et pousse les changements aux
navigateurs en Server-Sent Events.

Lancement : uvicorn --factory app.main:create_app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .mqtt_bridge import MqttBridge
from .prober import Prober
from .registry import Registry, valid_id

APP_VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
STATIC_DIR = Path(__file__).resolve().parent / "static"
SSE_KEEPALIVE = 20.0

logging.basicConfig(
    level=getattr(logging, os.environ.get("HOMEOS_LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("portal")


class Hub:
    """Diffuse l'instantané du registre à chaque navigateur connecté en SSE."""

    def __init__(self, registry: Registry, settings: Settings):
        self.registry = registry
        self.settings = settings
        self.listeners: set[asyncio.Queue[str]] = set()

    def snapshot(self) -> dict:
        return {
            "version": APP_VERSION,
            "host_label": self.settings.host_label,
            "broker_connected": self.registry.broker_connected,
            "services": self.registry.to_public(),
        }

    def notify(self) -> None:
        if not self.listeners:
            return
        data = json.dumps(self.snapshot())
        for q in self.listeners:
            # Un client lent ne garde que le dernier instantané : c'est l'état
            # complet, les précédents n'ont plus d'intérêt.
            while not q.empty():
                q.get_nowait()
            q.put_nowait(data)


def create_app(settings: Settings | None = None, start_background: bool = True) -> FastAPI:
    settings = settings or Settings()
    registry = Registry(settings.topic_root, settings.snapshot_path)
    loaded = registry.load()
    if loaded:
        log.info("%d service(s) restauré(s) depuis le snapshot", loaded)
    hub = Hub(registry, settings)
    prober = Prober(registry, hub.notify, settings.probe_interval, settings.probe_timeout)
    bridge = MqttBridge(settings, registry, hub.notify, prober.wake)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        if start_background:
            tasks = [asyncio.create_task(bridge.run(), name="mqtt"),
                     asyncio.create_task(prober.run(), name="prober")]
        yield
        for t in tasks:
            t.cancel()

    app = FastAPI(title="HomeOS Portal", version=APP_VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None)
    app.state.registry = registry
    app.state.hub = hub
    app.state.bridge = bridge

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok" if registry.broker_connected else "degraded",
            "detail": "" if registry.broker_connected else "broker MQTT injoignable",
            "version": APP_VERSION,
        }

    @app.get("/api/services")
    async def services() -> dict:
        return hub.snapshot()

    @app.delete("/api/services/{service_id}")
    async def forget(service_id: str) -> JSONResponse:
        if not valid_id(service_id) or service_id not in registry.services:
            raise HTTPException(404, "service inconnu")
        if registry.services[service_id].state == "online":
            raise HTTPException(409, "service en ligne : l'arrêter avant de l'oublier")
        try:
            await bridge.forget(service_id)
        except Exception as exc:
            raise HTTPException(503, f"impossible d'effacer sur le broker : {exc}") from exc
        registry.forget(service_id)
        hub.notify()
        return JSONResponse({"forgotten": service_id})

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        queue: asyncio.Queue[str] = asyncio.Queue()
        queue.put_nowait(json.dumps(hub.snapshot()))
        hub.listeners.add(queue)

        async def stream():
            try:
                yield "retry: 5000\n\n"
                while not await request.is_disconnected():
                    try:
                        data = await asyncio.wait_for(queue.get(), SSE_KEEPALIVE)
                        yield f"event: snapshot\ndata: {data}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                hub.listeners.discard(queue)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app

