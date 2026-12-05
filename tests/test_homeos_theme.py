"""Charte graphique homeOS : la copie présente dans ce dépôt est intacte et suffit au CSS du projet.

La charte de référence vit hors de ce dépôt (SmartHome/[prod] homeos_theme) ; son sync.py copie
ses fichiers ici et écrit homeos-theme.lock.json. Ces tests refusent une copie retouchée à la
main, et une variable CSS utilisée par le projet que la charte ne définit plus.
"""
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads((ROOT / "homeos-theme.lock.json").read_text())
CHARTE_DIR = ROOT / "app/static/homeos"
TOKENS = CHARTE_DIR / "homeos-tokens.css"
BASE = CHARTE_DIR / "homeos-base.css"
PROJECT_CSS = [ROOT / "app/static/portal.css"]


def test_charte_copy_is_untouched():
    assert LOCK["files"], "verrou vide : relancer sync.py dans la charte homeOS"
    for rel, digest in LOCK["files"].items():
        path = ROOT / rel
        assert path.is_file(), f"{rel} manquant : relancer sync.py dans la charte homeOS"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, (
            f"{rel} a été modifié dans ce dépôt : modifier la charte homeOS puis lancer sync.py"
        )


def test_fonts_declared_by_charte_are_shipped():
    for url in re.findall(r"url\('([^']+)'\)", TOKENS.read_text()):
        assert (TOKENS.parent / url).is_file(), url


def test_project_css_variables_exist():
    """Chaque var(--x) sans valeur de repli est définie par la charte ou par le projet."""
    text = "\n".join(p.read_text() for p in [TOKENS, BASE, *PROJECT_CSS])
    defined = set(re.findall(r"(--[A-Za-z0-9-]+)\s*:", text))
    for css in PROJECT_CSS:
        # var(--x, repli) n'est pas vérifié : la variable peut venir d'un style inline (--accent).
        used = set(re.findall(r"var\((--[A-Za-z0-9-]+)\s*\)", css.read_text()))
        missing = sorted(used - defined)
        assert not missing, f"{css.name} : variables absentes de la charte : {missing}"


def test_index_loads_charte_before_portal_css():
    page = (ROOT / "app/static/index.html").read_text()
    assert (
        page.index("/static/homeos/homeos-tokens.css")
        < page.index("/static/homeos/homeos-base.css")
        < page.index("/static/portal.css")
    )
