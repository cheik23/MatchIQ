# Collecte des cotes — MatchIQ 3.1

## État

- Clé API-Football : **configurée** via le mécanisme local existant (aucune clé affichée).
- Forfait gratuit : **100 requêtes/jour**, **10 requêtes/minute** annoncées.
- Cotes pré-match 1N2 : **disponibles** sur les rencontres testées.
- Snapshots détaillés : **135** pour **5 rencontres**.
- Cache de décision : **12 `ok`**, **2 `no_odds`**.
- Rencontres futures avec cotes : **5**.

## Rencontres collectées le 29 novembre 2026

| Match | Fixture API | Snapshots | Meilleures cotes 1/N/2 |
|---|---:|---:|---|
| Udinese – Fiorentina | 1550215 | 27 | 3,25 / 3,81 / 2,30 |
| Everton – Liverpool | 1557480 | 27 | 4,69 / 4,36 / 1,80 |
| Eintracht Braunschweig – Wolfsburg | 1576243 | 27 | 3,90 / 4,19 / 1,91 |
| Greuther Fürth – Arminia Bielefeld | 1576244 | 27 | 3,29 / 3,60 / 2,25 |
| Valencia – Osasuna | 1570472 | 27 | 2,25 / 3,45 / 3,80 |

Les cotes proviennent de plusieurs bookmakers (Betfair, 1xBet, Pinnacle, Bet365, Betano, Dafabet). La « meilleure cote » est le maximum par issue ; elle ne provient pas nécessairement du même bookmaker.

## Stockage

Nouvelle table additive `matchiq_odds_snapshots` :

- `fixture_id`, `match_id` ;
- `bookmaker`, `market`, `line`, `selection`, `odd` ;
- `published_at`, `captured_at` ;
- `kind = pre_match`, `source = api_football` ;
- `raw_json` de l'événement.

La clé unique `(fixture_id, bookmaker, market, line, selection, captured_at)` empêche les doublons sans écraser les captures antérieures.

Le cache `matchiq_odds_cache` reste utilisé par le moteur de décision ; il est mis à jour avec la meilleure cote, sans supprimer les snapshots.

## Ce qui n'a pas été fait

- Aucune cote historique n'a été reconstituée.
- Aucune cote Winamax manuelle n'existe (`matchiq_manual_odds = 0`) ; la comparaison manuelle/automatique est donc vide, mais le connecteur la préserve.
- Pas de collecte sur toutes les compétitions : le forfait gratuit ne couvre pas tous les matchs, et le quota local est limité.
- Les marchés autres que 1N2 (over/under, BTTS, handicaps) ne sont pas collectés.
- Les cotes des matchs sans identifiant API-Football ne sont pas interrogeables.

## Quotas et précautions

- 9 appels API-Football étaient déjà consommés avant la collecte des cotes.
- 5 appels de cotes supplémentaires ont été effectués, avec espacement de 6,15 s.
- Le script `scripts/matchiq_v3_odds.py` limite à 5 rencontres par exécution (`--max`).
- Aucun appel réseau n'est déclenché à l'ouverture de l'interface.

## Conclusion

La collecte de cotes futures est **opérationnelle** pour les rencontres disposant d'un identifiant API-Football. Elle reste partielle et doit être planifiée dans la fenêtre 1–14 jours avant les matchs, avec un plafond quotidien.
