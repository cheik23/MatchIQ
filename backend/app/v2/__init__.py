"""MatchIQ 2.0 — socle analytique unifié.

Ce paquet ajoute la couche « intelligence sportive » sans modifier les
tables historiques existantes :

    schema.py             migrations additives + backfill du référentiel
    team_registry.py      résolution canonique des équipes (alias sourcés)
    player_registry.py    résolution canonique des joueurs, postes, effectifs
    player_intelligence.py  notes individuelles par 90, forme, régularité
    team_intelligence.py  forces collectives, forme, Elo, avantage terrain
    unified_context.py    fusion joueurs <-> équipes (contexte par match)
    goals_model.py        Dixon-Coles, marchés, incertitude
    journal.py            journal immuable des prédictions et règlement
    inventory.py          inventaire et diagnostic de couverture des données

Règle absolue : aucune statistique n'est inventée. Une donnée absente reste
`None` et alimente un indicateur de couverture.
"""

V2_VERSION = "2.0.0"
