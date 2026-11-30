"""Client HTTP commun aux connecteurs : cache, quota, respect des refus.

Règles :
- aucun contournement : un 401/403/429 arrête la source et l'erreur est enregistrée ;
- le quota journalier local est vérifié *avant* l'appel réseau ;
- un intervalle minimal entre deux appels est respecté par source ;
- chaque réponse est archivée brute (empreinte SHA-256) pour la provenance ;
- le cache disque évite de rappeler une URL déjà vue dans la fenêtre de TTL.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from backend.app.sources import store

USER_AGENT = "MatchIQ-local/0.4 (personal football research; +https://github.com/matchiq)"


@dataclass
class SourceClient:
    source_id: str
    base_url: str
    conn: Any
    timeout: float = 20.0
    max_retries: int = 2
    _last_call: float = field(default=0.0, init=False)
    _cache: dict[str, tuple[float, Any]] = field(default_factory=dict, init=False)
    requests_made: int = field(default=0, init=False)

    # ------------------------------------------------------------------ utils
    def _registry(self) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM source_registry WHERE source_id=?", (self.source_id,)
        ).fetchone()
        if row is None:
            store.register_default_sources(self.conn)
            row = self.conn.execute(
                "SELECT * FROM source_registry WHERE source_id=?", (self.source_id,)
            ).fetchone()
        if row is None:
            raise store.SourceError(f"Source inconnue : {self.source_id}")
        return dict(row)

    def remaining(self) -> int | None:
        return store.budget_remaining(self.conn, self.source_id)

    # ------------------------------------------------------------------- GET
    def get_json(self, path: str, params: dict[str, Any] | None = None, *,
                 cache_ttl: float = 300.0, allow_network: bool = True) -> tuple[Any, dict[str, Any]]:
        """Retourne (payload, méta) ; méta indique cache, statut HTTP et empreinte."""
        meta = self._registry()
        if not meta["enabled"]:
            raise store.SourceError(f"Source désactivée : {self.source_id}")
        url = f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"
        query = urlencode({k: v for k, v in (params or {}).items() if v is not None})
        full = f"{url}?{query}" if query else url
        key = hashlib.sha256(full.encode()).hexdigest()

        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < cache_ttl:
            return cached[1], {"cached": True, "http_status": 200, "url": full}

        if not allow_network:
            raise store.SourceError("Réseau désactivé (--dry-run) et aucune réponse en cache.")

        remaining = self.remaining()
        if remaining is not None and remaining <= 0:
            raise store.QuotaExceeded(
                f"Quota journalier local atteint pour {self.source_id} ({meta['daily_quota']})."
            )

        interval = float(meta.get("min_interval_seconds") or 0)
        wait = interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)

        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        attempt = 0
        last_error: Exception | None = None
        while attempt <= self.max_retries:
            try:
                response = httpx.get(full, headers=headers, timeout=self.timeout,
                                     follow_redirects=True)
            except httpx.HTTPError as exc:
                last_error = exc
                attempt += 1
                time.sleep(min(2 ** attempt, 8))
                continue
            self._last_call = time.monotonic()
            self.requests_made += 1
            status = response.status_code
            store.save_payload(self.conn, self.source_id, path, params or {}, status, response.text)

            if status in (401, 403):
                raise store.SourceBlocked(
                    f"{self.source_id} refuse l'accès (HTTP {status}) : aucune tentative de contournement."
                )
            if status == 429:
                retry_after = response.headers.get("Retry-After", "inconnu")
                raise store.SourceBlocked(
                    f"{self.source_id} limite le débit (HTTP 429, Retry-After={retry_after})."
                )
            if status >= 500:
                attempt += 1
                time.sleep(min(2 ** attempt, 8))
                last_error = store.SourceError(f"HTTP {status} sur {path}")
                continue
            if status >= 400:
                body = response.text[:300]
                raise store.SourceError(f"HTTP {status} sur {path} : {body}")
            try:
                payload = response.json()
            except ValueError as exc:
                raise store.SourceError(f"Réponse non JSON sur {path}") from exc
            self._cache[key] = (time.monotonic(), payload)
            return payload, {"cached": False, "http_status": status, "url": full,
                             "sha256": hashlib.sha256(response.content).hexdigest()}

        raise store.SourceError(
            f"{self.source_id} indisponible après {self.max_retries + 1} tentatives ({last_error})."
        )

    def get_text(self, url: str, *, allow_network: bool = True) -> str:
        """Téléchargement direct (datasets statiques), sans quota d'API."""
        if not allow_network:
            raise store.SourceError("Réseau désactivé (--dry-run).")
        response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=120.0,
                             follow_redirects=True)
        self.requests_made += 1
        store.save_payload(self.conn, self.source_id, url, {}, response.status_code,
                           f"[texte {len(response.content)} octets]")
        if response.status_code >= 400:
            raise store.SourceError(f"HTTP {response.status_code} sur {url}")
        return response.text


def probe_headers(url: str, *, timeout: float = 15.0) -> dict[str, Any]:
    """Lit les en-têtes utiles (quota, tier) sans exploiter les données."""
    response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout,
                         follow_redirects=True)
    keys = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-window",
            "x-odds-tier", "x-odds-delay", "content-type", "retry-after")
    return {
        "status": response.status_code,
        "bytes": len(response.content),
        "headers": {k: response.headers.get(k) for k in keys if response.headers.get(k)},
        "json": _safe_json(response),
    }


def _safe_json(response: httpx.Response) -> Any:
    if "json" not in (response.headers.get("content-type") or ""):
        return None
    try:
        return response.json()
    except ValueError:
        return None


def dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
