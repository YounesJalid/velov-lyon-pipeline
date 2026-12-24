"""Dashboard Vélo'v Lyon (Streamlit).

Lancer :  velov-dashboard        (ou : streamlit run src/velov_pipeline/dashboard/app.py)

Le dashboard lit la COPIE d'analyse (data/analysis.duckdb), jamais la base de
production : une connexion ouverte sur celle-ci ferait échouer la collecte.
Le bouton « Rafraîchir les données » recopie la base de production.

En mode démo (``VELOV_DEMO_MODE=1``, voir demo/streamlit_app.py), les données sont
figées : pas de bouton, pas de chemin local, et un bandeau donne la période couverte.
"""

import duckdb
import pandas as pd
import pydeck as pdk
import streamlit as st

from velov_pipeline.config import get_settings
from velov_pipeline.dashboard.data import MIN_WEATHER_HOURS, DashboardData
from velov_pipeline.quality import LABELS
from velov_pipeline.snapshot import make_snapshot

STATE_COLORS = {  # RGB
    "vide": [214, 39, 40],
    "pleine": [31, 119, 180],
    "normal": [44, 160, 44],
    "hors_service": [127, 127, 127],
}
STATE_LABELS = {
    "vide": "Vide",
    "pleine": "Pleine",
    "normal": "Normal",
    "hors_service": "Hors service",
}

st.set_page_config(page_title="Vélo'v Lyon", page_icon="🚲", layout="wide")
settings = get_settings()


@st.cache_data(ttl=300, show_spinner=False)
def load(db_path: str, version: float) -> dict:
    """Charge toutes les données d'un coup, puis referme la connexion.

    ``version`` (date de modification du fichier) invalide le cache après un rafraîchissement.
    """
    with duckdb.connect(db_path, read_only=True) as conn:
        data = DashboardData(conn)
        return {
            "overview": data.overview(),
            "map": data.current_map(),
            "ranking_empty": data.ranking(by="vide"),
            "ranking_full": data.ranking(by="pleine"),
            "stations": data.stations(),
            "critical": data.critical_hours(),
            "episodes": data.complete_episodes(),
            "profiles": {sid: data.hourly_profile(sid) for sid in data.stations()["station_id"]},
            "excluded": data.excluded,
            "weather_temp": data.weather_by_temperature(),
            "weather_rain": data.weather_by_rain(),
            "weather_period": data.weather_period(),
            "runs_per_day": data.runs_per_day(),
            "quality": data.quality(),
        }


def describe_source(path) -> str:
    """Âge du fichier source : une source figée doit se voir avant de cliquer."""
    if not path.exists():
        return "introuvable"
    modified = pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC").tz_convert("Europe/Paris")
    return f"modifiée le {modified:%d/%m/%Y %H:%M}"


# ------------------------------------------------------------------ barre latérale
with st.sidebar:
    st.header("Données")
    if settings.demo_mode:
        st.caption("Démo publique : données figées, sans lien avec le serveur de collecte.")
    else:
        source = settings.resolved_analysis_source()
        st.caption(f"Copie d'analyse : `{settings.analysis_db_path}`")
        st.caption(f"Source du rafraîchissement : `{source}` ({describe_source(source)})")
        if st.button("Rafraîchir les données", help="Recopie la base source (lecture seule)"):
            try:
                with st.spinner("Copie de la base source…"):
                    make_snapshot(source, settings.analysis_db_path)
                st.cache_data.clear()
                st.success("Données rafraîchies.")
            except (FileNotFoundError, ValueError, duckdb.Error) as exc:
                st.error(f"Copie impossible : {exc}")

    st.divider()
    st.caption(
        "Sources : Métropole de Lyon / JCDecaux, « Stations Vélo'v – disponibilités temps réel » "
        "(Licence Ouverte v2.0). Weather data by [Open-Meteo.com](https://open-meteo.com/) "
        "(CC BY 4.0)."
    )

st.title("🚲 Vélo'v Lyon – disponibilité des stations")

db_path = settings.analysis_db_path
if not db_path.exists():
    if settings.demo_mode:
        st.error("Les données de démonstration sont indisponibles.")
        st.stop()
    st.info(
        "Aucune copie d'analyse pour l'instant. Cliquer sur « Rafraîchir les données » "
        "(barre latérale) ou lancer `velov-snapshot`."
    )
    st.stop()

d = load(str(db_path), db_path.stat().st_mtime)
o = d["overview"]

if o.last_snapshot_utc is None:
    st.warning("La copie ne contient encore aucun relevé.")
    st.stop()

last_local = pd.Timestamp(o.last_snapshot_utc).tz_localize("UTC").tz_convert("Europe/Paris")
first_local = pd.Timestamp(o.first_snapshot_utc).tz_localize("UTC").tz_convert("Europe/Paris")
if settings.demo_mode:
    st.info(
        f"**Démo : données figées du {first_local:%d/%m/%Y %H:%M} au "
        f"{last_local:%d/%m/%Y %H:%M}** (heure de Paris), "
        "un relevé toutes les 5 min. Ce n'est pas du temps réel."
    )
st.caption(
    f"Dernier relevé : {last_local:%d/%m/%Y %H:%M} (heure de Paris) · "
    f"{o.n_snapshots} relevés depuis le {first_local:%d/%m/%Y %H:%M} · "
    f"{len(d['excluded'])} stations exclues (fermées, figées ou ateliers)"
)

# ------------------------------------------------------------------ indicateurs
c1, c2, c3, c4 = st.columns(4)
c1.metric("Stations suivies", o.n_stations)
c2.metric("Vélos disponibles", o.bikes_available)
c3.metric("Stations vides", o.n_empty, help="0 vélo, station en service")
c4.metric("Stations pleines", o.n_full, help="0 place libre, station en service")

tab_map, tab_hours, tab_station, tab_ranking, tab_weather = st.tabs(
    ["Carte", "Heures critiques", "Une station", "Classement", "Météo & collecte"]
)

# ------------------------------------------------------------------ carte
with tab_map:
    m = d["map"].copy()
    m["color"] = m["state"].map(STATE_COLORS)
    m["etat"] = m["state"].map(STATE_LABELS)
    m["remplissage"] = (100 * m["fill_rate"]).round(0).astype("Int64").astype(str) + " %"
    layer = pdk.Layer(
        "ScatterplotLayer",
        data=m,
        get_position=["lon", "lat"],
        get_fill_color="color",
        get_radius=60,
        radius_min_pixels=3,
        pickable=True,
    )
    view = pdk.ViewState(latitude=45.76, longitude=4.85, zoom=11.5)
    st.pydeck_chart(
        pdk.Deck(
            layers=[layer],
            initial_view_state=view,
            tooltip={
                "text": "{name}\n{etat} · {num_bikes_available} vélos, "
                "{num_docks_available} places ({remplissage})"
            },
            map_provider="carto",  # fond de carte gratuit, sans clé
            map_style="dark",
        )
    )
    st.caption(
        "Rouge : vide · Bleu : pleine · Vert : normal · Gris : hors service. "
        "Fond de carte © CARTO, © contributeurs OpenStreetMap."
    )

# ------------------------------------------------------------------ heures critiques
with tab_hours:
    crit = d["critical"]
    if crit.empty:
        st.info("Pas encore assez de relevés.")
    else:
        day_type = st.radio("Jours", ["semaine", "weekend"], horizontal=True, key="crit_day")
        sub = crit[crit["day_type"] == day_type].set_index("hour_local")
        if sub.empty:
            st.info(f"Aucun relevé en {day_type} pour l'instant.")
        else:
            chart = (100 * sub[["share_empty", "share_full"]]).rename(
                columns={"share_empty": "% stations vides", "share_full": "% stations pleines"}
            )
            # Côte à côte (pas empilées) : ce sont deux parts distinctes, pas un total.
            st.bar_chart(
                chart,
                x_label="Heure (Paris)",
                y_label="% des stations",
                stack=False,
                color=["#d62728", "#1f77b4"],
            )
            st.caption(
                f"Nombre de jours observés par heure : de {sub['n_days'].min()} à "
                f"{sub['n_days'].max()}. Un profil n'est fiable qu'après plusieurs semaines."
            )

# ------------------------------------------------------------------ une station
with tab_station:
    stations = d["stations"]
    choice = st.selectbox(
        "Station",
        stations["station_id"],
        format_func=lambda sid: stations.set_index("station_id").loc[sid, "name"],
    )
    profile = d["profiles"].get(choice, pd.DataFrame())
    if profile.empty:
        st.info("Aucun relevé en service pour cette station.")
    else:
        wide = profile.pivot(index="hour_local", columns="day_type", values="avg_fill_rate")
        st.line_chart(100 * wide, x_label="Heure (Paris)", y_label="Remplissage moyen (%)")
        st.caption(f"Jours observés par heure : au plus {profile['n_days'].max()}.")
    eps = d["episodes"][d["episodes"]["station_id"] == choice]
    st.subheader("Épisodes vide / pleine observés en entier")
    if eps.empty:
        st.write("Aucun.")
    else:
        st.dataframe(
            eps[["episode_type", "start_utc", "duration_min"]].rename(
                columns={
                    "episode_type": "Type",
                    "start_utc": "Début (UTC)",
                    "duration_min": "Durée (min)",
                }
            ),
            hide_index=True,
        )

# ------------------------------------------------------------------ classement
with tab_ranking:
    by = st.radio("Classer par", ["vide", "pleine"], horizontal=True, key="rank_by")
    r = d["ranking_empty"] if by == "vide" else d["ranking_full"]
    st.dataframe(
        r.assign(
            share_empty=(100 * r["share_empty"]).round(0),
            share_full=(100 * r["share_full"]).round(0),
        ).rename(
            columns={
                "name": "Station",
                "n_snapshots": "Relevés",
                "share_empty": "% du temps vide",
                "share_full": "% du temps pleine",
                "worst_empty_hour": "Heure la plus vide",
                "worst_full_hour": "Heure la plus pleine",
                "n_empty_episodes": "Épisodes vides",
                "n_full_episodes": "Épisodes pleins",
            }
        ),
        hide_index=True,
        column_config={"station_id": None},
    )

# ------------------------------------------------------------------ météo & collecte
with tab_weather:
    start, end, n_hours = d["weather_period"]
    st.subheader("Remplissage des stations selon la météo")
    if start is None:
        st.info("Pas encore de relevés couverts par la météo.")
    else:
        start_l = pd.Timestamp(start).tz_localize("UTC").tz_convert("Europe/Paris")
        end_l = pd.Timestamp(end).tz_localize("UTC").tz_convert("Europe/Paris")
        st.warning(
            f"Lecture descriptive sur {n_hours} heures observées seulement "
            f"(du {start_l:%d/%m %H:%M} au {end_l:%d/%m %H:%M}, heure de Paris). "
            "Corrélation n'est pas causalité : l'heure de la journée et le jour de la semaine "
            "pèsent bien plus que la météo, et ne sont pas neutralisés ici. "
            f"Une tranche n'est affichée qu'avec au moins {MIN_WEATHER_HOURS} heures observées."
        )
        temp = d["weather_temp"]
        shown = temp[temp["enough"]]
        if shown.empty:
            st.info("Aucune tranche de température n'a encore assez d'heures observées.")
        else:
            chart = shown.set_index("label")[["avg_fill_rate", "share_empty"]] * 100
            st.bar_chart(
                chart.rename(
                    columns={
                        "avg_fill_rate": "Remplissage moyen (%)",
                        "share_empty": "% de relevés vides",
                    }
                ),
                x_label="Température (tranches de 2 °C)",
                y_label="%",
                stack=False,
                color=["#2ca02c", "#d62728"],
            )
        hidden = temp[~temp["enough"]]
        if not hidden.empty:
            st.caption(
                "Échantillon insuffisant, non affiché : "
                + ", ".join(f"{r.label} ({r.n_hours} h)" for r in hidden.itertuples())
            )

        rain = d["weather_rain"]
        if len(rain) == 2 and rain["enough"].all():
            st.dataframe(
                rain.assign(
                    avg_fill_rate=(100 * rain["avg_fill_rate"]).round(1),
                    share_empty=(100 * rain["share_empty"]).round(1),
                )[["label", "avg_fill_rate", "share_empty", "n_hours"]].rename(
                    columns={
                        "label": "Météo",
                        "avg_fill_rate": "Remplissage moyen (%)",
                        "share_empty": "% de relevés vides",
                        "n_hours": "Heures observées",
                    }
                ),
                hide_index=True,
            )
        else:
            rainy = rain.loc[rain["grp"].astype(bool), "n_hours"].sum() if not rain.empty else 0
            st.caption(
                f"Pluie / sans pluie : comparaison impossible pour l'instant "
                f"({rainy} heure(s) de pluie observée(s))."
            )
        st.caption("Weather data by Open-Meteo.com (CC BY 4.0), point unique place Bellecour.")

    st.subheader("Santé de la collecte")
    runs = d["runs_per_day"]
    if runs.empty:
        st.info("Aucune collecte enregistrée dans la copie.")
    else:
        st.bar_chart(
            runs.set_index("day")[["successes", "errors"]].rename(
                columns={"successes": "Réussies", "errors": "En échec"}
            ),
            x_label="Jour (UTC)",
            y_label="Collectes",
            color=["#2ca02c", "#d62728"],
        )
        st.caption("Attendu : 288 collectes par jour complet (une toutes les 5 minutes).")
    report = d["quality"]
    if report is not None:
        ref_l = pd.Timestamp(report.now).tz_localize("UTC").tz_convert("Europe/Paris")
        st.write(
            f"Contrôles de qualité sur les 24 h précédant la dernière collecte de la copie "
            f"({ref_l:%d/%m %H:%M}, heure de Paris) :"
        )
        st.dataframe(
            pd.DataFrame(
                [
                    {"Contrôle": c.name, "Résultat": LABELS[c.severity], "Détail": c.message}
                    for c in report.checks
                ]
            ),
            hide_index=True,
        )
        for line in report.info:
            st.caption(line)
