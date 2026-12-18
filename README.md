# HomeOS Portal

Page d'accueil de l'écosystème homeOS. Elle liste les services **qui s'annoncent eux-mêmes**, affiche leur état et donne un lien vers chacun. Aucune liste de services n'est codée en dur.

- **Accès** : `http://<rpi>/` (port 80 de l'hôte → 8000 dans le conteneur)
- **Stack** : FastAPI + aiomqtt + httpx. Le front est en JS vanilla, mis à jour en direct par Server-Sent Events.
- **Image** : `ghcr.io/tgoeury/homeos-portal` (amd64 + arm64)

## Fonctionnement

```
 service ──(MQTT, retenu)──▶ Mosquitto ──▶ portail ──(SSE)──▶ navigateur
    ▲                         │ Last Will      │
    └──────── GET /health ◀───┴────────────────┘  (sonde toutes les 15 s)
```

1. Au démarrage, chaque service publie sa **fiche** et l'état `online` en messages retenus. Il déclare aussi un **Last Will** `offline`.
2. Si le service meurt sans se déconnecter proprement (crash, `kill -9`, coupure réseau), **le broker publie lui-même** `offline`.
3. Le portail sonde `/health` pour repérer une application figée dont la connexion MQTT tient encore.

## Protocole du registre — version 1

C'est la **source de vérité**. Tout service, dans n'importe quel langage, peut s'y conformer.

| Topic | Retenu | QoS | Contenu |
|---|---|---|---|
| `homeos-registry/<id>/info` | oui | 1 | Fiche JSON |
| `homeos-registry/<id>/state` | oui | 1 | `online` · `stopped` · `offline` |

La racine `homeos-registry/` est volontairement hors de `homeos/#`, que data_broker écoute.

**`<id>`** : `[a-z0-9][a-z0-9_.-]{0,63}`, stable dans le temps (ex. `main_dashboard`).

**Fiche `info`** (tous les champs sont facultatifs sauf `name`) :

| Champ | Type | Rôle |
|---|---|---|
| `name` | str | Titre de la carte |
| `description` | str | Sous-titre |
| `category` | str | Regroupement : `dashboard`, `data`, `security`, `finance`, `perso`, `system`, `ai`… |
| `icon` | str | `gauge`, `chart`, `database`, `sync`, `wallet`, `shield`, `bot`, `tasks`, `home`, `server` |
| `order` | int | Tri dans la catégorie (petit = en premier) |
| `host` | str | Machine logique (`rpi`, `yoga`, `nas`) |
| `port` | int | Port HTTP de l'interface web |
| `url` | str | Lien complet. S'il est absent et que `host` est la machine du portail, le lien devient `http://<hostname du navigateur>:<port>/` |
| `health_url` | str | Sondé par le portail (doit être joignable **depuis le conteneur du portail**) |
| `version` | str | Affichée sur la carte |
| `started_at` | str | ISO 8601 |

Les champs inconnus sont ignorés. `url` et `health_url` doivent être en `http(s)://`.

### Cycle de vie

| Événement | Le service… | Le portail affiche |
|---|---|---|
| Connexion (**et chaque reconnexion**) | pose le Last Will `offline`, puis publie `info` et `state=online` | 🟢 En ligne |
| `/health` KO, timeout, ou `{"status": "degraded"}` | — | 🟡 Dégradé |
| Arrêt propre (SIGTERM / `docker stop`) | publie `state=stopped`, puis se déconnecte | ⚪ Arrêté |
| Crash, coupure | (le broker publie le Last Will, ~45 s max avec keepalive 30 s ; immédiat si le socket est fermé) | 🔴 Hors ligne |
| Désinstallation | bouton **Oublier** du portail, ou `mosquitto_pub -r -n -t homeos-registry/<id>/info` (puis `/state`) | carte retirée |

### Convention `/health`

- Répondre **HTTP 200** tant que le processus sert des requêtes.
- Corps JSON recommandé : `{"status": "ok" | "degraded", "detail": "...", "version": "..."}`.
- `degraded` sert quand le service tourne mais qu'une dépendance manque (ex. MQTT déconnecté pour data_broker). Le portail l'affiche en jaune, avec le `detail`.

## Annoncer un service Python : `sdk/homeos_announce.py`

Fichier unique (stdlib + `paho-mqtt`), **à copier** dans le service. La version est indiquée en 1re ligne.

```python
from homeos_announce import announce

announce("main_dashboard", "Main Dashboard", port=8050,
         description="Temps réel", category="dashboard", icon="gauge",
         order=10, version=APP_VERSION,
         mqtt_host=CFG.MQTT_BROKER_HOST, mqtt_port=CFG.MQTT_BROKER_PORT)  # replis
```

- **Ne lève jamais** : un broker absent n'empêche pas le service de démarrer. Le SDK se reconnecte tout seul.
- **Arrêt** : il publie `stopped` à l'arrêt via `atexit`. Si personne n'a installé de handler SIGTERM, le SDK en installe un, sinon `docker stop` tuerait Python sans exécuter `atexit`. Pour FastAPI, appeler `homeos_announce.stop_all()` dans le lifespan.
- **gunicorn** : garder `-w 1` et **pas** de `--preload`, sinon il y aurait une annonce par worker, ou aucune.

Variables d'environnement (elles priment sur les arguments) :

| Variable | Défaut | Rôle |
|---|---|---|
| `HOMEOS_ANNOUNCE` | `1` | `0` désactive l'annonce (dev, tests) |
| `HOMEOS_MQTT_HOST` / `_PORT` / `_USERNAME` / `_PASSWORD` | argument, sinon `localhost:1883` | Broker |
| `HOMEOS_PUBLIC_HOST` | IP de l'interface vers le broker | Hôte utilisé pour `health_url` |
| `HOMEOS_HOST_LABEL` | hostname | Champ `host` de la fiche |
| `HOMEOS_PUBLIC_URL` | — | Champ `url` (lien explicite) |

Sur le RPi, mettre `HOMEOS_PUBLIC_HOST=192.168.1.19` et `HOMEOS_HOST_LABEL=rpi`. Sur le PC, mettre son IP LAN et `HOMEOS_HOST_LABEL=yoga`, plus `HOMEOS_PUBLIC_URL` si le service a une interface web.

## Configuration du portail

| Variable | Défaut | Rôle |
|---|---|---|
| `HOMEOS_MQTT_HOST` / `_PORT` / `_USERNAME` / `_PASSWORD` | `localhost:1883` | Broker |
| `HOMEOS_HOST_LABEL` | `rpi` | Machine du portail : liens construits avec le hostname du navigateur |
| `PORTAL_PROBE_INTERVAL` / `PORTAL_PROBE_TIMEOUT` | `15` / `3` s | Sonde `/health` |
| `PORTAL_DATA_DIR` | `/app/data` | Snapshot `registry.json` : derniers états connus si le broker est absent au démarrage |

## API

| Route | Rôle |
|---|---|
| `GET /` | La page |
| `GET /api/services` | Instantané JSON (réutilisable par les topbars des dashboards) |
| `GET /api/events` | Flux SSE (`event: snapshot`) |
| `DELETE /api/services/<id>` | Oublier un service non `online` (efface ses topics retenus) |
| `GET /health` | `degraded` si le broker est injoignable |

## Déploiement sur le RPi

Chaîne : push sur `main` → CI (tests, build amd64 + arm64) → `ghcr.io/tgoeury/homeos-portal:latest` → le Watchtower déjà présent sur le RPi tire la nouvelle image (≤ 10 min) et recrée le conteneur.

Première installation, à faire une seule fois :

```bash
sudo ss -ltnp | grep ':80 '                      # le port 80 doit être libre
mkdir -p ~/homeos/portal/data && cd ~/homeos/portal
sudo chown 1000:1000 data                        # uid de l'utilisateur du conteneur
# copier docker-compose.yml du dépôt ici
docker compose pull && docker compose up -d
curl -s localhost/health                         # {"status":"ok",...} une fois le broker joint
```

Le compose est dédié au portail ; il rejoint le réseau externe `homeos-net` existant.

## Développement

```bash
uv venv -p 3.12 .venv && uv pip install -p .venv -r requirements-dev.txt
.venv/bin/pytest                      # le test d'intégration lance un mosquitto local s'il est installé
HOMEOS_MQTT_HOST=192.168.1.19 PORTAL_DATA_DIR=data \
  .venv/bin/uvicorn --factory app.main:create_app --port 8040 --reload
```
