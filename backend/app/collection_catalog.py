"""Catalogue déclaratif de couverture des connecteurs de collecte MatchIQ.

Ce catalogue sert à repérer les champs couverts ou manquants avant une collecte.
Il ne prétend pas qu'une source contient des champs pour toutes les ligues/saisons.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class SourceDescriptor:
    source: str
    label: str
    rights_status: str
    collector_status: str
    datasets: tuple[str, ...]
    fields: frozenset[str]
    limitations: tuple[str, ...]


SOURCES: tuple[SourceDescriptor, ...] = (
    SourceDescriptor(
        source="openligadb",
        label="OpenLigaDB",
        rights_status="odbl_1_0_attribution_share_alike",
        collector_status="implemented",
        datasets=("competitions", "groups", "teams", "fixtures", "standings", "goal_getters", "match_details"),
        fields=frozenset({
            "competition_catalogue", "season_catalogue", "teams", "fixtures",
            "results", "league_tables", "group_tables", "goal_scorers",
            "match_metadata", "last_changed_at",
        }),
        limitations=(
            "Couverture communautaire variable selon les compétitions et saisons.",
            "Pas de flux détaillé d'événements, de xG ou de tracking physique.",
        ),
    ),
    SourceDescriptor(
        source="statsbomb_open_data",
        label="StatsBomb Open Data",
        rights_status="research_terms_attribution_required",
        collector_status="implemented",
        datasets=("competitions", "matches", "events", "lineups", "three_sixty"),
        fields=frozenset({
            "competition_catalogue", "season_catalogue", "fixtures", "results",
            "match_events", "lineups", "player_ids", "team_ids",
            "event_coordinates", "shot_xg", "selected_360_freeze_frames",
            "passes", "shots", "pressures", "duels", "tackles", "carries",
        }),
        limitations=(
            "Seulement les compétitions, saisons et matchs publiés dans le dépôt.",
            "Les données 360 sont disponibles pour une sélection de matchs.",
            "Ce n'est pas un flux permanent de tracking de tous les joueurs.",
            "Conditions de recherche et d'attribution ; pas de licence commerciale générale.",
        ),
    ),
    SourceDescriptor(
        source="whoscored_api_sh",
        label="WhoScored via API.SH (tiers)",
        rights_status="third_party_terms_and_underlying_rights_to_verify",
        collector_status="client_implemented_disabled_by_default",
        datasets=("regions", "tournament", "livescores", "fixtures", "match", "player_stats", "team_stats", "player", "team"),
        fields=frozenset({
            "competition_catalogue", "season_catalogue", "fixtures", "results",
            "standings", "goal_scorers", "match_metadata", "lineups",
            "match_events", "event_coordinates", "player_profiles",
            "team_profiles", "player_season_stats", "team_season_stats",
            "player_match_stats", "team_match_stats", "ratings",
            "some_xg_fields", "absences_as_published",
        }),
        limitations=(
            "Service tiers, non officiel et non gratuit garanti.",
            "Droits de collecte et de réutilisation des contenus WhoScored/Opta à vérifier.",
            "Les champs varient selon ligue, saison et match.",
            "Pas de garantie de tracking physique continu.",
        ),
    ),
    SourceDescriptor(
        source="whoscored_direct",
        label="WhoScored direct",
        rights_status="official_license_required",
        collector_status="not_enabled",
        datasets=("public_pages",),
        fields=frozenset({
            "competition_catalogue", "season_catalogue", "fixtures", "results",
            "standings", "match_events", "event_coordinates", "lineups",
            "player_profiles", "team_profiles", "player_season_stats",
            "team_season_stats", "player_match_stats", "team_match_stats",
            "referee_stats", "ratings", "some_xg_fields",
        }),
        limitations=(
            "Les conditions officielles réservent la copie/téléchargement/réutilisation à une licence.",
            "Aucun téléchargement automatisé sans autorisation écrite.",
        ),
    ),
    SourceDescriptor(
        source="espn",
        label="ESPN",
        rights_status="provider_terms_review_required",
        collector_status="existing_adapter",
        datasets=("scoreboard", "fixtures", "results"),
        fields=frozenset({"fixtures", "results", "live_scores"}),
        limitations=(
            "Couverture par ligue/saison variable.",
            "Ne remplace pas un fournisseur de statistiques détaillées événementielles.",
        ),
    ),
    SourceDescriptor(
        source="openfootball",
        label="OpenFootball",
        rights_status="repository_data_terms_review_required",
        collector_status="existing_imports",
        datasets=("historical_fixtures", "results"),
        fields=frozenset({"fixtures", "results", "season_catalogue"}),
        limitations=("Pas de statistiques individuelles ou événementielles exhaustives.",),
    ),

    SourceDescriptor(
        source="open_matchday",
        label="open-matchday compilation",
        rights_status="noncommercial_only_upstream_terms",
        collector_status="implemented_guarded_cli",
        datasets=("results", "fixtures", "goals", "file_manifests"),
        fields=frozenset({
            "fixtures", "results", "halftime_scores", "shots", "shots_on_target",
            "fouls", "corners", "halftime_corners", "yellow_cards", "red_cards",
            "goal_minutes", "goal_scorers",
        }),
        limitations=(
            "Compilation réservée à l'usage informatif/non commercial ; pas d'usage dans un produit payant.",
            "Les conditions des fournisseurs amont continuent de s'appliquer.",
            "Colonnes et couverture variables selon ligue, saison et fournisseur.",
            "Aucun xG, tracking continu ou statistiques avancées garanties.",
        ),
    ),
    SourceDescriptor(
        source="wyscout_open_data",
        label="Wyscout Open Event Dataset",
        rights_status="cc_by_4_0_attribution_required",
        collector_status="implemented",
        datasets=("match_index", "events", "players", "teams"),
        fields=frozenset({
            "match_events", "event_coordinates", "event_timestamps", "player_ids",
            "team_ids", "passes", "shots", "duels", "crosses", "dribbles",
            "tackles", "interceptions", "fouls", "cards", "set_pieces",
        }),
        limitations=(
            "Corpus historique principalement limité à 2017/18.",
            "Événements publiés pour cinq des sept championnats : Angleterre, Espagne, Allemagne, Italie et France.",
            "Aucun match Eredivisie ou Primeira Liga dans le corpus domestique publié.",
            "Positions aux instants d'événements, pas de tracking continu de tous les joueurs.",
            "Attribution CC BY 4.0 à conserver.",
        ),
    ),


    SourceDescriptor(
        source="football_data_uk",
        label="Football-Data.co.uk",
        rights_status="personal_noncommercial_only_review_required",
        collector_status="implemented_guarded_cli",
        datasets=("historical_results_odds", "file_manifests"),
        fields=frozenset({
            "fixtures", "results", "halftime_scores", "shots", "shots_on_target",
            "fouls", "corners", "yellow_cards", "red_cards", "referees",
            "attendance", "bookmaker_odds", "closing_odds", "pre_match_odds",
            "market_average_odds", "asian_handicap_odds", "over_under_odds",
        }),
        limitations=(
            "Usage restreint à la recherche personnelle/non commerciale ; licence commerciale non accordée.",
            "Disponibilité des cotes et statistiques variable selon ligue, bookmaker et saison.",
            "Les noms des colonnes et bookmakers changent selon les saisons.",
            "Horodatage des cotes limité aux instantanés publiés par la source.",
            "Les conditions des sources amont et droits de bases de données restent applicables.",
        ),
    ),

)


@dataclass(frozen=True)
class CollectionPlan:
    requested_fields: tuple[str, ...]
    eligible_sources: tuple[SourceDescriptor, ...]
    restricted_sources: tuple[SourceDescriptor, ...]
    uncovered_fields: tuple[str, ...]


def plan_sources(
    required_fields: Iterable[str],
    *,
    include_restricted: bool = False,
) -> CollectionPlan:
    """Mappe un besoin aux connecteurs connus et signale les trous de couverture.

    include_restricted ne lance rien et ne confère aucun droit ; il rend
    simplement visibles les sources nécessitant une licence/revue contractuelle.
    """
    required = tuple(sorted({str(field).strip() for field in required_fields if str(field).strip()}))
    required_set = set(required)
    eligible_statuses = {
        "odbl_1_0_attribution_share_alike",
        "research_terms_attribution_required",
        "cc_by_4_0_attribution_required",
    }

    eligible: list[SourceDescriptor] = []
    restricted: list[SourceDescriptor] = []
    covered: set[str] = set()

    for source in SOURCES:
        contributes = bool(source.fields & required_set)
        if not contributes:
            continue
        if source.rights_status in eligible_statuses:
            eligible.append(source)
            covered.update(source.fields & required_set)
        else:
            restricted.append(source)
            if include_restricted:
                covered.update(source.fields & required_set)

    return CollectionPlan(
        requested_fields=required,
        eligible_sources=tuple(eligible),
        restricted_sources=tuple(restricted),
        uncovered_fields=tuple(sorted(required_set - covered)),
    )
