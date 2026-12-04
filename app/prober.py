"""
HomeOS portal — app/prober.py
Sonde périodiquement le /health des services annoncés online. C'est ce qui
détecte une application figée dont la connexion MQTT, elle, tient encore
(le Last Will ne se déclenche alors jamais).

Convention /health (cf. README) :
    HTTP 2xx                         → OK
    HTTP 2xx + {"status": "degraded"} → dégradé (le service se sait malade)
    autre code, timeout, refus       → dégradé
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

import httpx

from .registry import HealthResult, Registry

log = logging.getLogger("portal.prober")


async def probe_one(client: httpx.AsyncClient, url: str) -> HealthResult:
    t0 = time.monotonic()
    try:
        resp = await client.get(url)
    except httpx.TimeoutException:
        return HealthResult(ok=False, detail="timeout")
    except httpx.HTTPError as exc:
        return HealthResult(ok=False, detail=type(exc).__name__)
    latency = int((time.monotonic() - t0) * 1000)

    if not resp.is_success:
        return HealthResult(ok=False, detail=f"HTTP {resp.status_code}", latency_ms=latency)

    degraded, detail = False, ""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        status = str(body.get("status", "")).lower()
        if status in ("degraded", "error", "down", "ko"):
            degraded = True
            detail = str(body.get("detail") or status)[:200]
    return HealthResult(ok=True, degraded=degraded, detail=detail, latency_ms=latency)


class Prober:
    def __init__(self, registry: Registry, on_change: Callable[[], None],
                 interval: float = 15.0, timeout: float = 3.0):
        self.registry = registry
        self.on_change = on_change
        self.interval = interval
        self.timeout = timeout
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Sonde immédiate (un service vient de passer online)."""
        self._wake.set()

    async def probe_all(self, client: httpx.AsyncClient) -> None:
        targets = self.registry.probe_targets()
        if not targets:
            return
        results = await asyncio.gather(*(probe_one(client, url) for _, url in targets))
        changed = False
        for (sid, _), result in zip(targets, results):
            changed |= self.registry.set_health(sid, result)
        if changed:
            self.on_change()

    async def run(self) -> None:
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            while True:
                self._wake.clear()
                try:
                    await self.probe_all(client)
                except Exception:  # la boucle ne doit jamais mourir
                    log.exception("Sonde en échec")
                try:
                    await asyncio.wait_for(self._wake.wait(), self.interval)
                except asyncio.TimeoutError:
                    pass
