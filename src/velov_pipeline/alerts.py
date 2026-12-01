"""Alertes de collecte : prévenir quand la collecte s'arrête, puis quand elle reprend.

Trois briques indépendantes, testables sans réseau :

- ``decide`` : à partir du diagnostic (``monitoring.HealthReport``) et de l'état
  mémorisé au passage précédent, choisit les messages à envoyer. Fonction pure.
- ``AlertState`` : petit fichier JSON (hors Git) qui évite d'envoyer le même
  message toutes les 10 minutes (anti-spam).
- ``Notifier`` : canal d'envoi (console, webhook Discord, bot Telegram).

Règles d'envoi :

- collecte OK -> en panne : un message « ALERTE » ;
- toujours en panne : un rappel au plus toutes les ``reminder`` heures ;
- en panne -> OK : un message « rétabli » ;
- trou refermé entre deux vérifications (panne courte) : un message, une seule fois.

Au tout premier passage (pas d'état), l'historique n'est pas renvoyé : seuls
la panne en cours éventuelle et les trous à venir sont signalés.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

import httpx

from velov_pipeline.config import Settings
from velov_pipeline.monitoring import HealthReport, format_report

PREFIX = "[Vélo'v]"


class AlertError(Exception):
    """Échec d'envoi. Le message ne contient jamais l'URL du webhook ni le jeton."""


# --------------------------------------------------------------------- état
@dataclass(frozen=True)
class AlertState:
    status: str  # "ok" ou "alert"
    last_sent_utc: datetime | None = None  # dernier message ALERTE ou rappel
    last_gap_end_utc: datetime | None = None  # fin du dernier trou déjà signalé

    def to_json(self) -> str:
        def iso(d: datetime | None) -> str | None:
            return None if d is None else d.isoformat()

        return json.dumps(
            {
                "status": self.status,
                "last_sent_utc": iso(self.last_sent_utc),
                "last_gap_end_utc": iso(self.last_gap_end_utc),
            },
            indent=2,
        )


def load_state(path: Path) -> AlertState | None:
    """Relit l'état. Fichier absent ou illisible : ``None`` (traité comme un premier passage)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        status = raw["status"]
        if status not in ("ok", "alert"):
            return None

        def parse(key: str) -> datetime | None:
            value = raw.get(key)
            return None if value is None else datetime.fromisoformat(value)

        return AlertState(status, parse("last_sent_utc"), parse("last_gap_end_utc"))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_state(path: Path, state: AlertState) -> None:
    """Écrit l'état en une étape (fichier temporaire puis remplacement)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(state.to_json(), encoding="utf-8")
    os.replace(tmp, path)


# ----------------------------------------------------------------- décision
def _fmt_duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    return f"{minutes} min" if minutes < 120 else f"{minutes / 60:.1f} h"


def _last_success_text(report: HealthReport) -> str:
    if report.last_success is None:
        return "aucune collecte réussie enregistrée"
    return (
        f"dernière collecte réussie le {report.last_success:%Y-%m-%d %H:%M} UTC "
        f"(il y a {_fmt_duration(report.last_success_age)})"
    )


def decide(
    report: HealthReport,
    previous: AlertState | None,
    max_age: timedelta,
    reminder: timedelta,
) -> tuple[list[str], AlertState]:
    """Renvoie les messages à envoyer et le nouvel état. Ne fait aucune entrée-sortie."""
    now = report.now
    healthy = report.is_healthy(max_age)
    latest_gap_end = max((g.end for g in report.gaps), default=None)
    messages: list[str] = []

    # Premier passage : l'historique sert de point de départ, sans être renvoyé.
    state = AlertState("ok", None, latest_gap_end) if previous is None else previous

    if not healthy:
        error = f"\nDernière erreur : {report.last_error}" if report.last_error else ""
        if state.status != "alert":
            messages.append(
                f"{PREFIX} ALERTE : la collecte semble arrêtée, "
                f"{_last_success_text(report)}.{error}"
            )
            state = replace(state, status="alert", last_sent_utc=now)
        elif state.last_sent_utc is None or now - state.last_sent_utc >= reminder:
            messages.append(
                f"{PREFIX} Rappel : collecte toujours arrêtée, {_last_success_text(report)}.{error}"
            )
            state = replace(state, last_sent_utc=now)
        return messages, state

    if state.status == "alert":
        # La reprise referme le trou : il est couvert par ce message.
        messages.append(f"{PREFIX} Rétabli : la collecte a repris, {_last_success_text(report)}.")
        return messages, AlertState("ok", None, latest_gap_end or state.last_gap_end_utc)

    # Collecte saine : signaler les trous refermés depuis la dernière vérification.
    new_gaps = [
        g for g in report.gaps if state.last_gap_end_utc is None or g.end > state.last_gap_end_utc
    ]
    if new_gaps and previous is not None:
        for gap in new_gaps:
            messages.append(
                f"{PREFIX} Trou de collecte de {_fmt_duration(gap.duration)} : "
                f"du {gap.start:%Y-%m-%d %H:%M} au {gap.end:%H:%M} UTC (rétabli depuis)."
            )
    return messages, AlertState("ok", None, latest_gap_end or state.last_gap_end_utc)


def format_summary(report: HealthReport, max_age: timedelta) -> str:
    """Résumé quotidien : le même diagnostic que ``velov-check``, précédé d'un titre."""
    return f"{PREFIX} Résumé quotidien de la collecte\n{format_report(report, max_age)}"


# ------------------------------------------------------------------- envoi
class Notifier(Protocol):
    name: str

    def send(self, text: str) -> None: ...


class StdoutNotifier:
    name = "stdout"

    def send(self, text: str) -> None:
        print(text)


def _post(client: httpx.Client, url: str, payload: dict, channel: str) -> None:
    try:
        response = client.post(url, json=payload)
    except httpx.HTTPError as exc:
        # str(exc) peut contenir l'URL (donc le secret) : on ne garde que le type d'erreur.
        raise AlertError(f"{channel} : envoi impossible ({type(exc).__name__})") from None
    if response.status_code >= 400:
        raise AlertError(f"{channel} : réponse HTTP {response.status_code}")


class DiscordNotifier:
    name = "discord"
    MAX_LEN = 2000  # limite d'un message Discord

    def __init__(self, webhook_url: str, client: httpx.Client) -> None:
        self._url = webhook_url
        self._client = client

    def send(self, text: str) -> None:
        _post(self._client, self._url, {"content": text[: self.MAX_LEN]}, "Discord")


class TelegramNotifier:
    name = "telegram"
    MAX_LEN = 4096

    def __init__(self, bot_token: str, chat_id: str, client: httpx.Client) -> None:
        self._url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self._chat_id = chat_id
        self._client = client

    def send(self, text: str) -> None:
        payload = {"chat_id": self._chat_id, "text": text[: self.MAX_LEN]}
        _post(self._client, self._url, payload, "Telegram")


def make_notifier(settings: Settings, client: httpx.Client) -> Notifier:
    """Choisit le canal configuré. Configuration incomplète : erreur explicite, sans secret."""
    if settings.alert_channel == "discord":
        if settings.alert_discord_webhook_url is None:
            raise AlertError("VELOV_ALERT_DISCORD_WEBHOOK_URL manquant pour le canal discord")
        return DiscordNotifier(settings.alert_discord_webhook_url.get_secret_value(), client)
    if settings.alert_channel == "telegram":
        if settings.alert_telegram_bot_token is None or not settings.alert_telegram_chat_id:
            raise AlertError(
                "VELOV_ALERT_TELEGRAM_BOT_TOKEN et VELOV_ALERT_TELEGRAM_CHAT_ID "
                "sont requis pour le canal telegram"
            )
        return TelegramNotifier(
            settings.alert_telegram_bot_token.get_secret_value(),
            settings.alert_telegram_chat_id,
            client,
        )
    return StdoutNotifier()
