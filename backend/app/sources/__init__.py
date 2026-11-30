"""Collecte multi-sources MatchIQ, isolée dans un magasin de staging.

Aucune table de `backend/matchiq.sqlite3` n'est créée ni modifiée ici : chaque
source écrit dans `backend/matchiq_sources.sqlite3` avec sa provenance
complète (source, identifiant externe, dates, empreinte du payload brut).
L'intégration dans la base principale reste une proposition de migration non
appliquée (voir `docs/matchiq-v4/migration-proposal-sources.sql`).
"""
from __future__ import annotations

from backend.app.sources.store import (  # noqa: F401
    DEFAULT_SOURCE_DB,
    SourceError,
    connect,
    coverage,
    init,
    register_default_sources,
    store_path,
)

__all__ = [
    "DEFAULT_SOURCE_DB",
    "SourceError",
    "connect",
    "coverage",
    "init",
    "register_default_sources",
    "store_path",
]
