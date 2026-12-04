"""
HomeOS portal — app/config.py
Réglages lus dans l'environnement. Aucun secret n'est versionné : tout vient
des variables d'env (docker compose) ; les valeurs par défaut visent le RPi.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # Broker MQTT : le même Mosquitto que Zigbee2MQTT et data_broker.
    mqtt_host: str = field(default_factory=lambda: _env("HOMEOS_MQTT_HOST", "localhost"))
    mqtt_port: int = field(default_factory=lambda: int(_env("HOMEOS_MQTT_PORT", "1883")))
    mqtt_username: str = field(default_factory=lambda: _env("HOMEOS_MQTT_USERNAME", ""))
    mqtt_password: str = field(default_factory=lambda: _env("HOMEOS_MQTT_PASSWORD", ""))

    # Racine des topics du registre — hors de homeos/#, que data_broker écoute.
    topic_root: str = field(default_factory=lambda: _env("PORTAL_TOPIC_ROOT", "homeos-registry"))

    # Étiquette de la machine qui sert le portail. Un service annoncé avec le
    # même `host` et sans `url` est lié en http://<hostname du navigateur>:<port>/.
    host_label: str = field(default_factory=lambda: _env("HOMEOS_HOST_LABEL", "rpi"))

    # Sonde HTTP des endpoints /health.
    probe_interval: float = field(default_factory=lambda: float(_env("PORTAL_PROBE_INTERVAL", "15")))
    probe_timeout: float = field(default_factory=lambda: float(_env("PORTAL_PROBE_TIMEOUT", "3")))

    # Après (re)connexion au broker, délai laissé aux messages retenus pour
    # arriver : passé ce délai, une entrée du snapshot que le broker n'a pas
    # confirmée est considérée comme oubliée.
    retained_grace: float = field(default_factory=lambda: float(_env("PORTAL_RETAINED_GRACE", "3")))

    data_dir: Path = field(default_factory=lambda: Path(_env("PORTAL_DATA_DIR", "data")))

    @property
    def snapshot_path(self) -> Path:
        return self.data_dir / "registry.json"
