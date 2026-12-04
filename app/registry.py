"""
HomeOS portal — app/registry.py
État en mémoire des services annoncés sur MQTT, sans aucune E/S réseau :
le pont MQTT (mqtt_bridge.py) et la sonde HTTP (prober.py) l'alimentent,
l'API le lit. Tout est testable sans broker.

Protocole (cf. README) :
    <root>/<id>/info   retenu  fiche JSON du service
    <root>/<id>/state  retenu  "online" | "stopped" | "offline" (Last Will)
Un payload vide efface le topic retenu : quand info ET state sont vides, le
service est oublié.

Statut affiché = fusion de l'état MQTT et du résultat de la sonde /health :
    offline  : le broker a publié le Last Will (crash, coupure réseau)
    stopped  : arrêt propre annoncé par le service
    degraded : annoncé online mais /health en échec ou status "degraded"
    online   : annoncé online et /health OK (ou pas de health_url)
    unknown  : fiche reçue sans état
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("portal.registry")

STATES = {"online", "stopped", "offline"}
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")

# Champs de la fiche transmis tels quels au navigateur ; le reste est ignoré
# pour qu'un service ne puisse pas injecter n'importe quoi dans la page.
_INFO_FIELDS = {
    "id": str, "name": str, "description": str, "category": str, "icon": str,
    "order": int, "host": str, "port": int, "url": str, "health_url": str,
    "version": str, "started_at": str,
}


def valid_id(service_id: str) -> bool:
    return bool(_ID_RE.match(service_id))


def sanitize_info(service_id: str, raw: Any) -> dict | None:
    """Garde les champs connus, au bon type. None si la fiche est inutilisable."""
    if not isinstance(raw, dict):
        return None
    info: dict[str, Any] = {}
    for key, typ in _INFO_FIELDS.items():
        value = raw.get(key)
        if value is None:
            continue
        if typ is int:
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                continue
            try:
                value = int(value)
            except ValueError:
                continue
        elif not isinstance(value, str):
            continue
        info[key] = value
    # Les liens doivent être http(s) : un `javascript:` dans une carte serait
    # exécuté au clic.
    for key in ("url", "health_url"):
        if key in info and not re.match(r"^https?://", info[key], re.I):
            del info[key]
    info["id"] = service_id
    info.setdefault("name", service_id)
    return info


@dataclass
class HealthResult:
    ok: bool
    degraded: bool = False
    detail: str = ""
    latency_ms: int | None = None
    checked_at: float = field(default_factory=time.time)


@dataclass
class ServiceEntry:
    id: str
    info: dict | None = None
    state: str | None = None
    state_since: float | None = None
    last_online: float | None = None
    health: HealthResult | None = None
    # Session MQTT dans laquelle le broker a confirmé l'entrée (cf. purge_unconfirmed).
    confirmed_session: int = -1

    @property
    def status(self) -> str:
        if self.state == "offline":
            return "offline"
        if self.state == "stopped":
            return "stopped"
        if self.state == "online":
            if self.health is not None and (not self.health.ok or self.health.degraded):
                return "degraded"
            return "online"
        return "unknown"

    @property
    def health_url(self) -> str | None:
        return (self.info or {}).get("health_url")

    def to_public(self) -> dict:
        h = self.health
        return {
            "id": self.id,
            "info": self.info or {"id": self.id, "name": self.id},
            "state": self.state,
            "status": self.status,
            "state_since": self.state_since,
            "last_online": self.last_online,
            "health": None if h is None else {
                "ok": h.ok, "degraded": h.degraded, "detail": h.detail,
                "latency_ms": h.latency_ms, "checked_at": h.checked_at,
            },
        }


class Registry:
    def __init__(self, topic_root: str = "homeos-registry", snapshot_path: Path | None = None):
        self.topic_root = topic_root.strip("/")
        self.snapshot_path = snapshot_path
        self.services: dict[str, ServiceEntry] = {}
        self.broker_connected = False
        self.session = 0

    # ── Messages MQTT ─────────────────────────────────────────────────────────

    def parse_topic(self, topic: str) -> tuple[str, str] | None:
        parts = topic.split("/")
        if len(parts) != 3 or parts[0] != self.topic_root:
            return None
        service_id, kind = parts[1], parts[2]
        if kind not in ("info", "state") or not valid_id(service_id):
            return None
        return service_id, kind

    def handle_message(self, topic: str, payload: bytes, now: float | None = None) -> bool:
        """Applique un message du registre. Retourne True si l'état visible a changé."""
        parsed = self.parse_topic(topic)
        if parsed is None:
            return False
        service_id, kind = parsed
        now = time.time() if now is None else now
        before = self._fingerprint(service_id)
        entry = self.services.get(service_id)

        if not payload:  # topic retenu effacé
            if entry is None:
                return False
            if kind == "info":
                entry.info = None
            else:
                entry.state = None
            if entry.info is None and entry.state is None:
                del self.services[service_id]
                self.save()
                return True
            entry.confirmed_session = self.session
            changed = before != self._fingerprint(service_id)
            if changed:
                self.save()
            return changed

        # Valider AVANT de créer l'entrée : un message invalide ne doit pas
        # faire apparaître de carte vide.
        if kind == "info":
            try:
                info = sanitize_info(service_id, json.loads(payload.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError):
                info = None
            if info is None:
                log.warning("Fiche illisible pour %s", service_id)
                return False
        else:
            state = payload.decode("utf-8", "replace").strip().lower()
            if state not in STATES:
                log.warning("État inconnu %r pour %s", state, service_id)
                return False

        if entry is None:
            entry = self.services[service_id] = ServiceEntry(id=service_id)
        entry.confirmed_session = self.session

        if kind == "info":
            if info != entry.info:
                # Nouvelle fiche = peut-être nouvelle health_url : l'ancien
                # résultat de sonde ne vaut plus.
                if (entry.info or {}).get("health_url") != info.get("health_url"):
                    entry.health = None
                entry.info = info
        else:
            if state != entry.state:
                entry.state = state
                entry.state_since = now
                # Résultat de sonde périmé dès que le service change d'état.
                entry.health = None
            if state == "online":
                entry.last_online = now

        changed = before != self._fingerprint(service_id)
        if changed:
            self.save()
        return changed

    def begin_session(self) -> int:
        """À appeler à chaque (re)connexion au broker, avant l'abonnement."""
        self.session += 1
        return self.session

    def purge_unconfirmed(self, session: int) -> list[str]:
        """Supprime les entrées du snapshot que le broker n'a pas re-livrées dans
        la session donnée : elles ont été oubliées pendant que le portail était
        déconnecté. Sans effet si une nouvelle session a déjà commencé."""
        if session != self.session:
            return []
        gone = [sid for sid, e in self.services.items() if e.confirmed_session != session]
        for sid in gone:
            del self.services[sid]
        if gone:
            log.info("Services oubliés pendant la déconnexion : %s", ", ".join(gone))
            self.save()
        return gone

    # ── Sonde HTTP ────────────────────────────────────────────────────────────

    def probe_targets(self) -> list[tuple[str, str]]:
        """(id, health_url) des services annoncés online qui exposent /health."""
        return [
            (sid, e.health_url) for sid, e in self.services.items()
            if e.state == "online" and e.health_url
        ]

    def set_health(self, service_id: str, result: HealthResult) -> bool:
        entry = self.services.get(service_id)
        if entry is None or entry.state != "online":
            return False  # l'état a changé pendant la sonde
        before = self._fingerprint(service_id)
        entry.health = result
        return before != self._fingerprint(service_id)

    # ── Oubli manuel ──────────────────────────────────────────────────────────

    def forget(self, service_id: str) -> bool:
        if self.services.pop(service_id, None) is None:
            return False
        self.save()
        return True

    # ── Lecture ───────────────────────────────────────────────────────────────

    def to_public(self) -> list[dict]:
        def key(e: ServiceEntry):
            info = e.info or {}
            return (info.get("category", "~"), info.get("order", 1000), info.get("name", e.id).lower())
        return [e.to_public() for e in sorted(self.services.values(), key=key)]

    def _fingerprint(self, service_id: str) -> tuple | None:
        """Ce qui, s'il change, mérite d'être poussé aux navigateurs."""
        e = self.services.get(service_id)
        if e is None:
            return None
        h = e.health
        return (
            json.dumps(e.info, sort_keys=True), e.state, e.status,
            None if h is None else (h.ok, h.degraded, h.detail),
        )

    # ── Snapshot disque ───────────────────────────────────────────────────────
    # Permet d'afficher le dernier état connu si le portail redémarre alors que
    # le broker est injoignable. Seuls fiche et état MQTT sont persistés ; la
    # sonde est refaite. Écrit uniquement sur changement (carte SD du RPi).

    def save(self) -> None:
        if self.snapshot_path is None:
            return
        data = {
            sid: {"info": e.info, "state": e.state, "state_since": e.state_since,
                  "last_online": e.last_online}
            for sid, e in self.services.items()
        }
        try:
            self.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.snapshot_path.parent, suffix=".tmp")
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, self.snapshot_path)
        except OSError as exc:
            log.warning("Snapshot non écrit : %s", exc)

    def load(self) -> int:
        if self.snapshot_path is None or not self.snapshot_path.exists():
            return 0
        try:
            data = json.loads(self.snapshot_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Snapshot illisible, ignoré : %s", exc)
            return 0
        for sid, d in data.items():
            if not valid_id(sid) or not isinstance(d, dict):
                continue
            state = d.get("state")
            self.services[sid] = ServiceEntry(
                id=sid,
                info=sanitize_info(sid, d.get("info")) if d.get("info") else None,
                state=state if state in STATES else None,
                state_since=d.get("state_since"),
                last_online=d.get("last_online"),
            )
        return len(self.services)
