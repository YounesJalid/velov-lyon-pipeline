"""Point d'entrée de la démo publique (hébergement gratuit Streamlit Community Cloud).

Lancer en local :  streamlit run demo/streamlit_app.py

Il active le mode démo puis exécute le dashboard habituel : aucun code d'affichage
n'est dupliqué. La démo ne se connecte jamais à la VM de collecte.
"""

import os
import runpy
import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]

# Le paquet n'est pas installé chez l'hébergeur : on l'importe depuis src/.
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

# À poser avant la première lecture des paramètres, qui sont mis en cache.
os.environ["VELOV_DEMO_MODE"] = "1"
os.environ.setdefault("VELOV_ANALYSIS_DB_PATH", str(ROOT / "demo" / "extract_absent.duckdb"))

# Une erreur imprévue ne doit pas afficher les chemins du serveur aux visiteurs.
st.set_option("client.showErrorDetails", "none")

runpy.run_path(str(ROOT / "src" / "velov_pipeline" / "dashboard" / "app.py"), run_name="__main__")
