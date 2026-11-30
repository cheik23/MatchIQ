"""Référentiel canonique des équipes.

Règles de résolution, de la plus fiable à la moins fiable :

1. alias exact dans la compétition du match  (confidence 1.0)
2. alias exact global unique                 (confidence 0.9)
3. nom canonique normalisé déjà connu        (confidence 0.8)
4. sinon : non résolu -> file de revue, jamais de fusion par ressemblance

Aucune similarité floue ne crée automatiquement une équipe : c'est la
protection explicite contre les homonymes (Nacional, Sportivo, réserves).
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from typing import Iterable

from backend.app.v2.schema import normalize_key

# Bruit de dénomination observé dans les sources historiques.
# Ces tokens ne distinguent pas deux clubs d'une même compétition.
_NOISE_TOKENS = {
    "calcio", "football", "futbol", "soccer", "team", "first", "primera",
    "club", "de", "of", "the", "do", "da", "di", "la", "le",
}
_CLUB_PREFIXES = {
    "fc", "cf", "ac", "as", "ss", "us", "ud", "cd", "ca", "rc", "sc", "sv",
    "acf", "ssc", "hsc", "osc", "estac", "bc", "sd", "uc", "rcd", "cfc",
    "afc", "vfl", "vfb", "tsg", "fsv", "bsc", "sco", "ogc",
}

# Mots de type de club, jamais distinctifs à eux seuls.
_CLUB_TYPE_TOKENS = {"olympique", "olympic", "ogc", "sco", "stade", "racing"}

# Tokens qui, ajoutés à un nom déjà présent, ne désignent pas un autre club.
# Utilisés UNIQUEMENT pour consolider un nom strictement contenu dans un autre
# (« leeds » ⊂ « leeds united »), jamais pour fusionner deux noms distincts.
GENERIC_CLUB_TOKENS = {
    "united", "city", "town", "hotspur", "wanderers", "rovers", "athletic",
    "albion", "county", "club", "cfc", "calcio", "balompie", "afc", "fc",
    "cf", "sc", "cd", "ac", "as", "ss", "ssc", "ud", "rcd", "uc", "sv",
    "vfl", "vfb", "tsg", "fsv", "bsc", "deportivo",
}

# Alias vérifiés famille par famille (preuve : libellés réellement observés).
_FAMILY_ALIASES: dict[str, dict[str, str]] = {
    "spain la liga": {
        "deportivo a coruna": "deportivo",
        "deportivo coruna": "deportivo",
        "deportivo alaves": "alaves",
        "espanyol barcelona": "espanyol",
        "rcd espanyol barcelona": "espanyol",
        "real betis balompie": "real betis",
        "rayo vallecano madrid": "rayo vallecano",
        "real santander": "santander",
        "levante ud": "levante",
        "athletic bilbao": "athletic",
        "real oviedo": "oviedo",
    },
    "england premier league": {
        "brighton hove albion": "brighton",
        "coventry city": "coventry",
        "ipswich town": "ipswich",
        "leeds united": "leeds",
        "tottenham hotspur": "tottenham",
        "hull city": "hull",
        "luton town": "luton",
        "wolverhampton wanderers": "wolverhampton",
    },
    "france ligue 1": {
        "es troyes ac": "troyes",
        "estac troyes": "troyes",
        "strasbourg alsace": "strasbourg",
        "rennais": "rennes",
    },
    "italy serie a": {
        "internazionale milano": "inter milan",
        "genoa cfc": "genoa",
        "parma 1913": "parma",
        "salernitana 1919": "salernitana",
        "uc sampdoria": "sampdoria",
        "acf fiorentina": "fiorentina",
        "atalanta bc": "atalanta",
    },
    "germany bundesliga": {
        "koln": "cologne",
        "tsg hoffenheim": "hoffenheim",
        "fsv mainz": "mainz",
        "st pauli 1910": "st pauli",
    },
}

# Alias vérifiés sur des libellés réellement présents dans la base.
_AUDITED_ALIASES = {
    "bayer leverkusen": "bayer leverkusen",
    "bayer 04 leverkusen": "bayer leverkusen",
    "bologna": "bologna",
    "bologna 1909": "bologna",
    "udinese": "udinese",
    "hamburger": "hamburger sv",
    "hamburg": "hamburger sv",
    "inter": "inter milan",
    "internazionale": "inter milan",
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "man utd": "manchester united",
    "man united": "manchester united",
    "man city": "manchester city",
    "ath madrid": "atletico madrid",
    "atletico de madrid": "atletico madrid",
    "sporting lisbon": "sporting cp",
    "spurs": "tottenham",
    "gladbach": "borussia monchengladbach",
    "monchengladbach": "borussia monchengladbach",
    "leverkusen": "bayer leverkusen",
    "lyonnais": "lyon",
}


def _family_slug(competition: str | None) -> str:
    """Même forme que le préfixe des `team_id` : `england-premier-league`."""
    text = normalize_key(competition or "")
    return "-".join(text.split())


def canonical_key(name: object, family: str | None = None) -> str:
    """Clé d'identité d'équipe, insensible au bruit de dénomination.

    Ne fusionne jamais deux noms sur une simple ressemblance : seuls des
    tokens non distinctifs (FC, Calcio, Olympic, année de fondation, préfixes
    de club) sont retirés, puis les alias audités sont appliqués.
    """
    from backend.app.match_identity import ALIASES as _SHARED_ALIASES

    key = normalize_key(name)
    if not key:
        return ""
    key = _SHARED_ALIASES.get(key, key)
    key = _AUDITED_ALIASES.get(key, key)
    if family:
        key = _FAMILY_ALIASES.get(family, {}).get(key, key)
    # « Paris » seul ne désigne PSG que dans le championnat de France ;
    # ailleurs (Ligue 2, coupes) le libellé peut désigner le Paris FC.
    if key == "paris" and family in {"france ligue 1", "france ligue 2"} and family == "france ligue 1":
        key = "paris saint germain"
    tokens = []
    for token in key.split():
        if token in _NOISE_TOKENS or token in _CLUB_TYPE_TOKENS:
            continue
        if token.isdigit() and len(token) <= 4 and int(token) < 1910:
            # « 04 », « 1899 », « 1909 » : année ou numéro de fondation.
            continue
        tokens.append(token)
    while len(tokens) > 1 and tokens[0] in _CLUB_PREFIXES:
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in _CLUB_PREFIXES:
        tokens = tokens[:-1]
    result = " ".join(tokens)
    if family:
        result = _FAMILY_ALIASES.get(family, {}).get(result, result)
    return _AUDITED_ALIASES.get(result, result)


def consolidate_family(keys: set[str]) -> tuple[dict[str, str], list[tuple[str, list[str]]]]:
    """Consolide les variantes d'une même famille de compétition.

    Règle unique : un nom strictement contenu dans un autre, dont les tokens
    supplémentaires sont tous génériques (`united`, `city`, `cfc`, année…),
    est rattaché au nom complet. Si plusieurs candidats existent, aucune
    fusion n'est faite : le cas part en revue humaine.

    Retourne (mapping variante -> clé canonique, cas ambigus).
    """
    mapping: dict[str, str] = {}
    ambiguous: list[tuple[str, list[str]]] = []
    ordered = sorted(keys, key=lambda k: (len(k.split()), k))
    for key in ordered:
        tokens = set(key.split())
        supersets = []
        for other in keys:
            if other == key:
                continue
            other_tokens = set(other.split())
            if tokens < other_tokens and (other_tokens - tokens) <= GENERIC_CLUB_TOKENS:
                supersets.append(other)
        if len(supersets) == 1:
            mapping[key] = supersets[0]
        elif len(supersets) > 1:
            ambiguous.append((key, sorted(supersets)))
    # Résolution transitive (leeds -> leeds united -> ...).
    for key in list(mapping):
        seen = {key}
        target = mapping[key]
        while target in mapping and target not in seen:
            seen.add(target)
            target = mapping[target]
        mapping[key] = target
    return mapping, ambiguous


@dataclass(frozen=True)
class TeamResolution:
    team_id: str | None
    canonical_name: str | None
    method: str
    confidence: float
    competition_id: str | None = None

    @property
    def resolved(self) -> bool:
        return bool(self.team_id)

    def as_dict(self) -> dict:
        return {
            "team_id": self.team_id,
            "canonical_name": self.canonical_name,
            "method": self.method,
            "confidence": self.confidence,
            "competition_id": self.competition_id,
        }


class TeamRegistry:
    """Cache mémoire du référentiel, alimenté depuis la base."""

    def __init__(self) -> None:
        self._by_scope: dict[tuple[str, str], tuple[str, str]] = {}
        self._global: dict[str, tuple[str, str]] = {}
        self._by_id: dict[str, str] = {}
        self.ambiguous_global: set[str] = set()
        self.loaded = False

    @classmethod
    def from_db(cls, conn: sqlite3.Connection) -> "TeamRegistry":
        registry = cls()
        registry.load(conn)
        return registry

    def load(self, conn: sqlite3.Connection) -> "TeamRegistry":
        self._by_scope.clear()
        self._global.clear()
        self._by_id.clear()
        self.ambiguous_global.clear()

        for row in conn.execute(
            "SELECT team_id, canonical_name FROM teams"
        ):
            self._by_id[row["team_id"]] = row["canonical_name"]

        for row in conn.execute(
            "SELECT alias_key, team_id, competition_id FROM team_aliases"
        ):
            key = row["alias_key"]
            team_id = row["team_id"]
            canonical = self._by_id.get(team_id, team_id)
            scope = row["competition_id"] or ""
            if scope:
                self._by_scope.setdefault((scope, key), (team_id, canonical))
            else:
                previous = self._global.get(key)
                if previous and previous[0] != team_id:
                    # Deux équipes prétendent au même alias global : on refuse
                    # l'ambiguïté plutôt que de choisir silencieusement.
                    self.ambiguous_global.add(key)
                self._global.setdefault(key, (team_id, canonical))
        self.loaded = True
        return self

    def by_id(self, team_id: str | None) -> str | None:
        return self._by_id.get(team_id) if team_id else None

    def resolve(self, name: str | None, competition: str | None = None) -> TeamResolution:
        # Les alias sont stockés sous leur forme consolidée : la recherche doit
        # utiliser la même normalisation, sinon « Club Atlético X » ne retrouve
        # jamais « X » alors que l'alias existe.
        key = canonical_key(name, competition)
        if not key:
            return TeamResolution(None, None, "empty_name", 0.0)

        if competition:
            hit = self._by_scope.get((competition, key))
            if hit:
                return TeamResolution(hit[0], hit[1], "alias_in_competition", 1.0, competition)

        # Sans compétition, un nom partagé par plusieurs clubs (Nacional, 
        # Deportivo...) ne doit jamais être tranché silencieusement.
        if not competition:
            same_name = [
                team_id for team_id, canonical in self._by_id.items()
                if canonical_key(canonical, None) == key
            ]
            if len(same_name) > 1:
                return TeamResolution(None, None, "ambiguous_without_competition", 0.0, None)

        if key in self.ambiguous_global:
            return TeamResolution(None, None, "ambiguous_global_alias", 0.0, competition)

        hit = self._global.get(key)
        if hit:
            # Un alias global ne doit jamais faire entrer une équipe d'une autre
            # compétition : « Newcastle » (coupe) n'est pas l'équipe de Premier
            # League. On continue alors la résolution dans la compétition
            # demandée au lieu d'accepter silencieusement l'équipe étrangère.
            team_scope = hit[0].split(":", 1)[0] if ":" in hit[0] else ""
            same_scope = not competition or not team_scope or team_scope == _family_slug(competition)
            if same_scope:
                return TeamResolution(hit[0], hit[1], "alias_global", 0.9, competition)

        # Le nom normalisé peut déjà être l'identifiant d'une équipe connue.
        for team_id, canonical in self._by_id.items():
            if canonical_key(canonical, competition) == key:
                return TeamResolution(team_id, canonical, "canonical_name", 0.8, competition)

        return TeamResolution(None, None, "unresolved", 0.0, competition)

    def resolve_pair(
        self, home: str | None, away: str | None, competition: str | None
    ) -> tuple[TeamResolution, TeamResolution, bool]:
        home_res = self.resolve(home, competition)
        away_res = self.resolve(away, competition)
        ok = (
            home_res.resolved
            and away_res.resolved
            and home_res.team_id != away_res.team_id
        )
        return home_res, away_res, ok

    # ------------------------------------------------------------------
    # Écriture (résolution manuelle / ingestion)
    # ------------------------------------------------------------------
    def add_team(
        self, conn: sqlite3.Connection, team_id: str, canonical_name: str,
        now: str, country: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO teams(team_id, canonical_name, country, created_at, updated_at) "
            "VALUES (?,?,?,?,?)",
            (team_id, canonical_name, country, now, now),
        )
        self._by_id[team_id] = canonical_name

    def add_alias(
        self,
        conn: sqlite3.Connection,
        raw_label: str,
        team_id: str,
        now: str,
        *,
        competition_id: str | None = None,
        evidence: str = "manual",
        confidence: float = 1.0,
    ) -> bool:
        """Ajoute un alias. Refuse un alias global déjà attribué ailleurs."""
        # Même normalisation que la lecture : sinon un alias stocké sous
        # « Club Atlético X » ne serait jamais retrouvé par `canonical_key`.
        key = canonical_key(raw_label, competition_id)
        if not key:
            return False
        scope = competition_id or ""
        if not scope and key in self.ambiguous_global:
            return False
        cursor = conn.execute(
            "INSERT OR IGNORE INTO team_aliases(alias_key, raw_label, team_id, competition_id, "
            "evidence, confidence, created_at) VALUES (?,?,?,?,?,?,?)",
            (key, raw_label, team_id, scope, evidence, confidence, now),
        )
        if cursor.rowcount:
            canonical = self._by_id.get(team_id, team_id)
            if scope:
                self._by_scope[(scope, key)] = (team_id, canonical)
            else:
                self._global[key] = (team_id, canonical)
        return bool(cursor.rowcount)

    def enqueue_unresolved(
        self, conn: sqlite3.Connection, raw_label: str, source: str,
        reason: str, now: str, candidate: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO entity_resolution_queue"
            "(entity_type, raw_label, source, candidate_id, reason, created_at) "
            "VALUES ('team', ?, ?, ?, ?, ?)",
            (raw_label, source, candidate, reason, now),
        )


def resolution_summary(resolutions: Iterable[TeamResolution]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in resolutions:
        counts[item.method] = counts.get(item.method, 0) + 1
    return counts


_REGISTRY_CACHE: dict[tuple[str, str], TeamRegistry] = {}
_REGISTRY_LOCK = threading.Lock()
def input_fingerprint(conn: sqlite3.Connection) -> str:
    """Empreinte des tables qui alimentent réellement le moteur.

    `PRAGMA data_version` seul est trop large : chaque écriture de journal
    (prédiction, contexte) l'incrémente et invaliderait des forces inchangées.
    L'empreinte ne dépend que des données d'entrée et de leurs horodatages.
    """
    try:
        version = int(conn.execute("PRAGMA data_version").fetchone()[0])
    except Exception:
        return "unavailable"
    # Pas de cache par (path, data_version) : `data_version` est propre à
    # chaque connexion et une nouvelle connexion peut annoncer la même
    # version après une écriture externe. L'empreinte sémantique est
    # recalculée ; elle reste peu coûteuse grâce au cache de pages SQLite.
    try:
        row = conn.execute(
            "SELECT "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(updated_at), '') FROM historical_matches), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(updated_at), '') FROM fixtures), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(captured_at), '') FROM player_match_stats), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(updated_at), '') FROM players), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(observed_at), '') FROM player_team_memberships), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(observed_at), '') FROM availability_events), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(observed_at), '') FROM lineups), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(updated_at), '') FROM teams), "
            "(SELECT COUNT(*) || ':' || IFNULL(MAX(created_at), '') FROM team_aliases)"
        ).fetchone()
        token = "|".join(str(value) for value in row)
    except Exception:
        token = f"version:{version}"
    return token


def registry_for(conn: sqlite3.Connection) -> TeamRegistry:
    """Référentiel partagé, reconstruit seulement après une écriture d'entrée.

    Sans ce cache, chaque contexte relisait les 6 560 équipes et 12 163 alias ;
    sous concurrence cette relecture devenait le premier coût de la requête.
    """
    try:
        path = str(conn.execute("PRAGMA database_list").fetchone()[2])
    except Exception:
        return TeamRegistry.from_db(conn)
    key = (path, input_fingerprint(conn))
    with _REGISTRY_LOCK:
        cached = _REGISTRY_CACHE.get(key)
        if cached is not None:
            return cached
        registry = TeamRegistry.from_db(conn)
        if len(_REGISTRY_CACHE) >= 8:
            _REGISTRY_CACHE.clear()
        _REGISTRY_CACHE[key] = registry
        return registry
