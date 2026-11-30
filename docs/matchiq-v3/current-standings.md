# Classements officiels — MatchIQ 3.1

**Source :** football-data.org, API v4  
**Récupéré :** 29 novembre 2026, 05:44 UTC  
**Stockage :** `matchiq_official_standings` (payload JSON complet + date de récupération)

## Classements disponibles

| Code | Compétition | Lignes | Leader | Points |
|---|---|---|---:|---|---:|
| PL | Premier League | 20 | Arsenal FC | 28 |
| SA | Serie A | 20 | SS Lazio | 35 |
| PD | La Liga | 20 | FC Barcelona | 36 |
| BL1 | Bundesliga | 18 | Borussia Dortmund | 24 |
| FL1 | Ligue 1 | 18 | Paris Saint-Germain FC | 29 |

## Top 5

### Premier League

| Pos | Équipe | J | G | N | P | Pts | Diff |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | Arsenal FC | 11 | 9 | 1 | 1 | 28 | +10 |
| 2 | Brighton & Hove Albion FC | 11 | 7 | 1 | 3 | 22 | +17 |
| 3 | Manchester City FC | 11 | 7 | 1 | 3 | 22 | +8 |
| 4 | Liverpool FC | 11 | 6 | 3 | 2 | 21 | +8 |
| 5 | Brentford FC | 12 | 5 | 5 | 2 | 20 | +13 |

### Serie A

| Pos | Équipe | J | Pts |
|---:|---|---:|---:|
| 1 | SS Lazio | 13 | 35 |
| 2 | FC Internazionale Milano | 13 | 32 |
| 3 | AS Roma | 12 | 30 |
| 4 | AC Milan | 12 | 27 |
| 5 | Como 1907 | 12 | 26 |

### La Liga

| Pos | Équipe | J | Pts |
|---:|---|---:|---:|
| 1 | FC Barcelona | 13 | 36 |
| 2 | Club Atlético de Madrid | 14 | 34 |
| 3 | Real Madrid CF | 14 | 33 |
| 4 | Real Betis Balompié | 14 | 27 |
| 5 | Real Sociedad de Fútbol | 13 | 22 |

### Bundesliga

| Pos | Équipe | J | Pts |
|---:|---|---:|---:|
| 1 | Borussia Dortmund | 10 | 24 |
| 2 | FC Bayern München | 11 | 23 |
| 3 | SC Freiburg | 10 | 22 |
| 4 | RB Leipzig | 10 | 21 |
| 5 | Bayer 04 Leverkusen | 10 | 19 |

### Ligue 1

| Pos | Équipe | J | Pts |
|---:|---|---:|---:|
| 1 | Paris Saint-Germain FC | 12 | 29 |
| 2 | Paris FC | 12 | 23 |
| 3 | Stade Brestois 29 | 12 | 21 |
| 4 | Lille OSC | 12 | 21 |
| 5 | Olympique Lyonnais | 11 | 20 |

## Cohérence avec la base

La base historique 2026/27 est **incomplète** : elle ne contient pas tous les matchs déjà joués par ces équipes. Exemples mesurés :

| Équipe | Officiel J / Pts | Base DB J / Pts |
|---|---|---|
| Arsenal | 11 / 28 | 6 / 13 |
| FC Barcelona | 13 / 36 | 8 / 9 |
| Paris Saint-Germain | 12 / 29 | 2 / 6 |
| Borussia Dortmund | 10 / 24 | 5 / 8 |

**Conclusion :** les classements officiels sont stockés et affichables, mais aucun classement de force interne ni aucune forme récente ne doit être recalculé à partir de ces résultats partiels. Les classements internes restent donc explicitement limités.

## Limites

- Seules les cinq compétitions ciblées ont été récupérées.
- Aucun classement officiel pour les compétitions secondaires.
- Les points internes ne sont pas alignés sur l'officiel tant que les résultats manquants ne sont pas récupérés.
- Les classements ne sont pas un classement de force : ne pas les confondre avec le futur rating MatchIQ.
