"""
Bout en bout avec un vrai Mosquitto : SDK homeos_announce dans un processus
séparé ↔ pont MQTT du portail.

Broker utilisé :
  - PORTAL_TEST_MQTT_PORT défini → broker déjà lancé sur 127.0.0.1:<port>
    (en CI : conteneur eclipse-mosquitto, cf. .github/workflows/docker.yml) ;
  - sinon → binaire `mosquitto` local lancé pour le test (ignoré s'il est absent).
"""

import asyncio
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest

from app.config import Settings
from app.mqtt_bridge import MqttBridge
from app.registry import Registry

EXTERNAL_PORT = os.environ.get("PORTAL_TEST_MQTT_PORT")

pytestmark = pytest.mark.skipif(
    not EXTERNAL_PORT and shutil.which("mosquitto") is None,
    reason="ni PORTAL_TEST_MQTT_PORT ni binaire mosquitto",
)

SDK_DIR = Path(__file__).resolve().parent.parent / "sdk"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


@pytest.fixture
def broker(tmp_path):
    if EXTERNAL_PORT:
        port = int(EXTERNAL_PORT)
        if not wait_port(port):
            pytest.fail(f"aucun broker sur 127.0.0.1:{port} (PORTAL_TEST_MQTT_PORT)")
        yield port
        return

    port = free_port()
    conf = tmp_path / "mosquitto.conf"
    conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\n")
    log = tmp_path / "mosquitto.log"
    with log.open("w") as out:
        proc = subprocess.Popen([shutil.which("mosquitto"), "-c", str(conf)],
                                stdout=out, stderr=subprocess.STDOUT)
    if not wait_port(port):
        proc.kill()
        proc.wait(5)
        # Sans ça, l'échec se lit plus loin comme un « broker_connected » faux,
        # sans la moindre indication de la cause.
        pytest.fail(f"mosquitto n'écoute pas sur {port} (code {proc.returncode}) :\n"
                    f"{log.read_text()}")
    yield port
    proc.terminate()
    proc.wait(5)


def spawn_service(port: int, sid: str, log: Path) -> subprocess.Popen:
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
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "HOMEOS_PUBLIC_HOST": "10.0.0.5", "HOMEOS_HOST_LABEL": "rpi"}
    with log.open("a") as out:
        return subprocess.Popen([sys.executable, "-c", code], env=env,
                                stdout=out, stderr=subprocess.STDOUT)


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
    # Id unique : un broker partagé (CI) peut garder des topics d'un run précédent.
    sid = f"demo-{uuid.uuid4().hex[:6]}"
    svc_log = tmp_path / "service.log"

    def state():
        e = reg.services.get(sid)
        return e and e.state

    def why() -> str:
        return f"état={state()!r}\n--- sortie du service ---\n{svc_log.read_text() if svc_log.exists() else ''}"

    async def scenario():
        bridge = MqttBridge(settings, reg, on_change=lambda: None, on_online=lambda: None)
        task = asyncio.create_task(bridge.run())
        try:
            assert await wait_for(lambda: reg.broker_connected), "portail non connecté au broker"

            # 1. Annonce
            svc = spawn_service(broker, sid, svc_log)
            assert await wait_for(lambda: state() == "online"), why()
            info = reg.services[sid].info
            assert info["health_url"] == "http://10.0.0.5:9999/health"
            assert info["host"] == "rpi" and info["version"] == "1.2.3"

            # 2. Arrêt propre (SIGTERM, comme docker stop) → "stopped"
            svc.send_signal(signal.SIGTERM)
            svc.wait(5)
            assert await wait_for(lambda: state() == "stopped"), why()

            # 3. Redémarrage puis crash (kill -9) → Last Will "offline"
            svc = spawn_service(broker, sid, svc_log)
            assert await wait_for(lambda: state() == "online"), why()
            svc.kill()
            svc.wait(5)
            assert await wait_for(lambda: state() == "offline"), why()

            # 4. Oubli : les topics retenus sont effacés sur le broker
            await bridge.forget(sid)
            assert await wait_for(lambda: sid not in reg.services), why()
        finally:
            task.cancel()

        # 5. Un nouveau portail ne voit plus rien du service oublié
        reg2 = Registry(settings.topic_root, None)
        bridge2 = MqttBridge(settings, reg2, on_change=lambda: None, on_online=lambda: None)
        task2 = asyncio.create_task(bridge2.run())
        try:
            assert await wait_for(lambda: reg2.broker_connected)
            await asyncio.sleep(0.5)
            assert sid not in reg2.services
        finally:
            task2.cancel()

    asyncio.run(scenario())
