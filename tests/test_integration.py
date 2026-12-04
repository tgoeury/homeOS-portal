"""
Bout en bout avec un vrai Mosquitto lancé localement : SDK homeos_announce
dans un processus séparé ↔ pont MQTT du portail. Ignoré si le binaire
`mosquitto` est absent.
"""

import asyncio
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.mqtt_bridge import MqttBridge
from app.registry import Registry

pytestmark = pytest.mark.skipif(shutil.which("mosquitto") is None, reason="mosquitto absent")

SDK_DIR = Path(__file__).resolve().parent.parent / "sdk"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def broker(tmp_path):
    port = free_port()
    conf = tmp_path / "mosquitto.conf"
    conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\n")
    proc = subprocess.Popen(["mosquitto", "-c", str(conf)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
            break
        except OSError:
            time.sleep(0.1)
    yield port
    proc.terminate()
    proc.wait(5)


def spawn_service(port: int, sid: str = "demo") -> subprocess.Popen:
    code = textwrap.dedent(f"""
        import sys, time, logging
        sys.path.insert(0, {str(SDK_DIR)!r})
        logging.basicConfig(level=logging.INFO)
        from homeos_announce import announce
        announce({sid!r}, "Demo", port=9999, mqtt_host="127.0.0.1", mqtt_port={port},
                 category="system", version="1.2.3")
        while True:
            time.sleep(0.2)
    """)
    env = {"PATH": "/usr/bin:/bin", "HOMEOS_PUBLIC_HOST": "10.0.0.5", "HOMEOS_HOST_LABEL": "rpi"}
    return subprocess.Popen([sys.executable, "-c", code], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def wait_for(pred, timeout=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def test_announce_stop_crash_and_forget(broker, tmp_path, monkeypatch):
    monkeypatch.setenv("HOMEOS_MQTT_HOST", "127.0.0.1")
    monkeypatch.setenv("HOMEOS_MQTT_PORT", str(broker))
    monkeypatch.setenv("PORTAL_RETAINED_GRACE", "0.5")
    settings = Settings()
    reg = Registry(settings.topic_root, tmp_path / "registry.json")

    def state(sid="demo"):
        e = reg.services.get(sid)
        return e and e.state

    async def scenario():
        bridge = MqttBridge(settings, reg, on_change=lambda: None, on_online=lambda: None)
        task = asyncio.create_task(bridge.run())
        try:
            assert await wait_for(lambda: reg.broker_connected)

            # 1. Annonce
            svc = spawn_service(broker)
            assert await wait_for(lambda: state() == "online")
            info = reg.services["demo"].info
            assert info["health_url"] == "http://10.0.0.5:9999/health"
            assert info["host"] == "rpi" and info["version"] == "1.2.3"

            # 2. Arrêt propre (SIGTERM, comme docker stop) → "stopped"
            svc.send_signal(signal.SIGTERM)
            svc.wait(5)
            assert await wait_for(lambda: state() == "stopped")

            # 3. Redémarrage puis crash (kill -9) → Last Will "offline"
            svc = spawn_service(broker)
            assert await wait_for(lambda: state() == "online")
            svc.kill()
            svc.wait(5)
            assert await wait_for(lambda: state() == "offline")

            # 4. Oubli : les topics retenus sont effacés sur le broker
            await bridge.forget("demo")
            assert await wait_for(lambda: "demo" not in reg.services)
        finally:
            task.cancel()

        # 5. Un nouveau portail ne voit plus rien de « demo »
        reg2 = Registry(settings.topic_root, None)
        bridge2 = MqttBridge(settings, reg2, on_change=lambda: None, on_online=lambda: None)
        task2 = asyncio.create_task(bridge2.run())
        try:
            assert await wait_for(lambda: reg2.broker_connected)
            await asyncio.sleep(0.5)
            assert "demo" not in reg2.services
        finally:
            task2.cancel()

    asyncio.run(scenario())
