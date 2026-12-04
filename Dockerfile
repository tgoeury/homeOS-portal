# syntax=docker/dockerfile:1
#
# HomeOS portal — page d'accueil de l'écosystème (registre MQTT + sonde /health).
# Multi-arch : linux/amd64 et linux/arm64 (RPi 3 avec OS 64 bits).
#
#   docker build -t homeos-portal .
#   docker run -d --name homeos-portal -p 80:8000 \
#     -e HOMEOS_MQTT_HOST=192.168.1.19 \
#     -v $(pwd)/portal_data:/app/data homeos-portal
#
# Uvicorn écoute sur 8000 DANS le conteneur, publié sur le port 80 de l'hôte :
# l'application n'a pas besoin de tourner en root pour être servie sur :80.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORTAL_DATA_DIR=/app/data

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY VERSION .
COPY app ./app
# Le SDK est embarqué pour référence ; il n'est pas utilisé par le portail.
COPY sdk ./sdk
COPY README.md .

RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p data \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

# --factory : create_app() lit l'environnement au démarrage, pas à l'import.
# Un seul worker : l'état du registre vit en mémoire.
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-access-log"]
