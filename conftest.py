"""Racine conftest.py — rend importables `app` et `sdk.homeos_announce`."""
import sys
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sdk"))
