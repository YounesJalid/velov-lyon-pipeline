"""Point d'entrée de la démo publique (hébergement gratuit Streamlit Community Cloud).

Lancer en local :  streamlit run demo/streamlit_app.py

Il active le mode démo puis exécute le dashboard habituel : aucun code d'affichage
n'est dupliqué. Les données viennent des fichiers Parquet de demo/extract : la démo
ne se connecte jamais à la VM de collecte.
"""

import os
import runpy
import sys
import tempfile
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
EXTRACT_DIR = ROOT / "demo" / "extract"

# Le paquet n'est pas installé chez l'hébergeur : on l'importe depuis src/.
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from velov_pipeline.demo_extract import build_demo_db  # noqa: E402  (après sys.path)

# Une erreur imprévue ne doit pas afficher les chemins du serveur aux visiteurs.
st.set_option("client.showErrorDetails", "none")


@st.cache_resource(show_spinner=False)
def prepare_demo_db() -> str:
    """Reconstruit la base une seule fois par démarrage, pour tous les visiteurs."""
    if not list(EXTRACT_DIR.glob("*.parquet")):
        return str(EXTRACT_DIR / "absent.duckdb")  # le dashboard affiche un message neutre
    work_dir = Path(tempfile.mkdtemp(prefix="velov-demo-"))
    return str(build_demo_db(EXTRACT_DIR, work_dir))


# À poser avant la première lecture des paramètres, qui sont mis en cache.
os.environ["VELOV_DEMO_MODE"] = "1"
if "VELOV_ANALYSIS_DB_PATH" not in os.environ:
    os.environ["VELOV_ANALYSIS_DB_PATH"] = prepare_demo_db()

runpy.run_path(str(ROOT / "src" / "velov_pipeline" / "dashboard" / "app.py"), run_name="__main__")
