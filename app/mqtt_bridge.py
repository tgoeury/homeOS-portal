"""
HomeOS portal — app/mqtt_bridge.py
Abonnement au registre <root>/+/+ sur Mosquitto, avec reconnexion automatique.
Sert aussi à publier les payloads retenus vides qui « oublient » un service.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Callable

import aiomqtt

from .config import Settings
from .registry import Registry

log = logging.getLogger("portal.mqtt")

RECONNECT_DELAY = 5.0


class MqttBridge:
    def __init__(self, settings: Settings, registry: Registry,
                 on_change: Callable[[], None], on_online: Callable[[], None]):
        self.settings = settings
        self.registry = registry
        self.on_change = on_change
        self.on_online = on_online
        self._client: aiomqtt.Client | None = None

    async def forget(self, service_id: str) -> None:
        """Efface les deux topics retenus du service sur le broker."""
        if self._client is None:
            raise ConnectionError("broker MQTT injoignable")
        root = self.registry.topic_root
        for kind in ("info", "state"):
            await self._client.publish(f"{root}/{service_id}/{kind}", b"", qos=1, retain=True)

    async def run(self) -> None:
        s = self.settings
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=s.mqtt_host,
                    port=s.mqtt_port,
                    username=s.mqtt_username or None,
                    password=s.mqtt_password or None,
                    identifier=f"homeos-portal-{uuid.uuid4().hex[:8]}",
                    keepalive=30,
                ) as client:
                    self._client = client
                    session = self.registry.begin_session()
                    await client.subscribe(f"{self.registry.topic_root}/+/+", qos=1)
                    self.registry.broker_connected = True
                    log.info("Connecté à %s:%s", s.mqtt_host, s.mqtt_port)
                    self.on_change()
                    purge = asyncio.create_task(self._purge_later(session))
                    try:
                        async for msg in client.messages:
                            was_online = self._is_online(str(msg.topic))
                            payload = msg.payload if isinstance(msg.payload, (bytes, bytearray)) else b""
                            if self.registry.handle_message(str(msg.topic), bytes(payload)):
                                self.on_change()
                                if not was_online and self._is_online(str(msg.topic)):
                                    self.on_online()
                    finally:
                        purge.cancel()
            except aiomqtt.MqttError as exc:
                log.warning("Broker %s:%s injoignable (%s) — nouvel essai dans %.0f s",
                            s.mqtt_host, s.mqtt_port, exc, RECONNECT_DELAY)
            self._client = None
            if self.registry.broker_connected:
                self.registry.broker_connected = False
                self.on_change()
            await asyncio.sleep(RECONNECT_DELAY)

    def _is_online(self, topic: str) -> bool:
        parsed = self.registry.parse_topic(topic)
        if parsed is None:
            return False
        entry = self.registry.services.get(parsed[0])
        return entry is not None and entry.state == "online"

    async def _purge_later(self, session: int) -> None:
        await asyncio.sleep(self.settings.retained_grace)
        if self.registry.purge_unconfirmed(session):
            self.on_change()
