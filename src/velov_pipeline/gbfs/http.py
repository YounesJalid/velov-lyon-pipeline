"""Client HTTP poli et robuste : User-Agent, timeout, tentatives avec délai croissant."""

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Codes qui signalent un problème passager côté serveur : on réessaie.
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class GbfsHttpError(RuntimeError):
    """Échec définitif d'une requête (après toutes les tentatives, ou erreur non récupérable)."""


def build_client(
    user_agent: str,
    timeout_s: float,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """Crée un client httpx configuré. ``transport`` permet d'injecter un faux serveur en test."""
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/json"},
        timeout=httpx.Timeout(timeout_s),
        follow_redirects=True,
        transport=transport,
    )


def fetch_json(
    client: httpx.Client,
    url: str,
    *,
    max_retries: int = 3,
    backoff_s: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Télécharge ``url`` et renvoie le JSON décodé.

    - Erreur réseau / timeout / 429 / 5xx : nouvelle tentative après
      ``backoff_s * 2**n`` secondes (2 s, 4 s, 8 s... avec les valeurs par défaut).
    - Autre code 4xx (ex. 404) : inutile de réessayer, on échoue tout de suite.
    - ``sleep`` est injectable pour que les tests ne dorment pas vraiment.
    """
    attempts = max_retries + 1
    last_error: Exception | None = None

    for attempt in range(attempts):
        try:
            response = client.get(url)
            if response.status_code in RETRYABLE_STATUS_CODES:
                raise httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in RETRYABLE_STATUS_CODES:
                raise GbfsHttpError(f"{url} : HTTP {exc.response.status_code}") from exc
            last_error = exc
        except (httpx.TransportError, ValueError) as exc:
            # TransportError : timeout, connexion refusée, DNS...
            # ValueError : corps de réponse qui n'est pas du JSON valide.
            last_error = exc

        if attempt < attempts - 1:
            delay = backoff_s * 2**attempt
            logger.warning(
                "Tentative %d/%d échouée pour %s (%s) ; nouvel essai dans %.1f s",
                attempt + 1,
                attempts,
                url,
                last_error,
                delay,
            )
            sleep(delay)

    raise GbfsHttpError(
        f"{url} : échec après {attempts} tentative(s) ({last_error})"
    ) from last_error
