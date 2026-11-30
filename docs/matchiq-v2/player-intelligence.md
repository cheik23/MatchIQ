# MatchIQ 2.0 — Intelligence individuelle

Modules : `backend/app/v2/player_registry.py`, `player_intelligence.py`.
Aucune statistique n'est inventée : une métrique absente reste `None`.

> **Mise à jour du 28/11/2026 (version `player-v2.1`).** Les statistiques par
> match existent désormais pour **674 joueurs** de Premier League (7 910 lignes,
> source publique FPL) et **461 profils** sont persistés. Le module produit :
> forme 3/5/10 matchs, minutes, titularisations, buts/passes/xG/xA/tirs par 90,
> tacles/interceptions/duels/arrêts/clean sheets par 90, percentile de poste,
> régularité, niveau des adversaires (points/match avant la rencontre),
> fiabilité (lissage bayésien 9–15 matchs) et incertitude. Le percentile n'est
> publié que si la fiabilité atteint 0,40. Les postes FPL `Forward`/`Striker`
> sont maintenant reconnus (attaquants : 6 → 536). Détail :
> `finalization-report.md` §2. Les chiffres du texte ci-dessous décrivent l'état
> antérieur à l'import.
>
## 1. Identité des joueurs

- `players` : 2 766 entités, clé canonique stable (`player_key`).
- Normalisation des postes (`position_group`) : `goalkeeper`, `defender`,
  `midfielder`, `attacker` à partir des codes FPL/API-Football/libellés.
  2 365 joueurs ont une position, 1 782 un groupe normalisé.
- Rattachement à une équipe canonique : **215 joueurs** seulement (membres
  d'effectifs FPL liés via `current_fpl_roster`). Les 2 551 autres n'ont pas
  d'équipe résolue : ils ne sont **pas** affectés arbitrairement.
- Doublons candidats : détectés (`duplicate_candidates`) mais aucune fusion
  automatique sur ressemblance.

## 2. Fenêtres et normalisation par temps de jeu

`build_profile` calcule :

| Fenêtre | Contenu |
|---|---|
| 3 derniers matchs | forme immédiate |
| 5 derniers matchs | forme courte |
| 10 derniers matchs | forme moyenne |
| saison | base |

Règles :

1. Une apparition à **0 minute n'est pas un match** (filtrée).
2. Toutes les métriques sont ramenées **par 90 minutes** quand les minutes sont
   disponibles et strictement positives (`WindowStats.per90`).
3. Les fenêtres sont **pondérées** en minutes : un joueur qui entre 10 minutes
   ne pèse pas comme un titulaire.

## 3. Métriques reconnues

Offensives : buts, passes décisives, tirs, tirs cadrés, xG, xA, passes clés,
passes, précision des tirs (dérivée).
Défensives : tacles, interceptions, duels gagnés, duels aériens, arrêts,
buts encaissés (gardiens), clean sheets.
Discipline : cartons jaunes/rouges, bonus.
Alias de sources acceptés (FPL, API-Football, StatsBomb, libellés français) :
`goals_scored`→`goals`, `passes_decisives`→`assists`, `tirs_cadres`→`shots_on_target`, etc.

## 4. Rôle et poste

Le **lissage bayésien** dépend du poste (`SHRINKAGE`) : 15 matchs pour un gardien
ou un défenseur, 12 pour un milieu, 9 pour un attaquant. Un attaquant à 450
minutes est donc jugé plus vite qu'un défenseur à 450 minutes, car son signal
par 90 minutes est plus bruité mais aussi plus directement lié aux buts.

Contribution en buts/90 (`contribution`) :

- xG + xA si disponibles, sinon buts + passes décisives ;
- moyenne pondérée par minutes, puis **rétrécie** vers le prior du poste ;
- `None` si le joueur n'a aucune statistique exploitable — jamais 0 par défaut.

## 5. Fiabilité et incertitude

`reliability` combine :

- volume de minutes (plus de minutes = plus fiable),
- nombre de matchs,
- part des métriques disponibles (`coverage`).

`uncertainty` = 1 − fiabilité ajustée. Exemples mesurés par les tests :

| Joueur | Minutes | Fiabilité |
|---|---|---|
| 5 matchs × 90 min, 1 but/match | 450 | 0,30–0,45 (< 0,6 vérifié) |
| 5 apparitions à 0 minute | 0 | ≤ 0,1, contribution `None` |

Un joueur à 90 minutes ne peut donc pas recevoir la même influence qu'un
titulaire à 1 800 minutes : c'est une exigence explicite du cahier des charges,
vérifiée par `test_player_profile_excludes_zero_minutes_and_penalises_small_samples`.

## 6. Régularité

`regularity` expose : écart-type des notes par 90, proportion de matchs
« extrêmes » (au-delà de ±1,5σ), pente de progression sur les 10 derniers
matchs, stabilité du temps de jeu (`minutes_stability`). Ces indicateurs ne
remplacent pas la moyenne : ils la qualifient.

## 7. Disponibilité

`availability_events` (additif) porte : `status` ∈ {`out`, `suspended`,
`doubtful`, `available`, `unknown`}, `start_date`, `end_date`, `source`,
`reliability`, `observed_at`. Le profil expose `availability` et
`start_probability` (dérivée des titularisations récentes, `None` si inconnue).

**Anti-fuite** : une absence n'est lue que si `observed_at < as_of`. Un test
dédié vérifie qu'une absence annoncée après le coup d'envoi n'a **aucun** effet
sur les λ.

## 8. Couverture réelle (mesurée)

| Indicateur | Valeur |
|---|---|
| Joueurs avec stats de match | 137 / 2 766 (4,95 %) |
| Lignes de stats de match | 353 |
| Matchs couverts | 78 |
| Joueurs avec xG | 243 lignes |
| Joueurs reliés à une équipe | 215 |
| Profils avec contribution exploitable | quelques dizaines, sur une seule source |

Conséquence : le module est **fonctionnel** (profils, fenêtres, fiabilité,
disponibilité) mais **la matière manque**. Aucun calcul ne compense ce manque :
`team_pool` renvoie les profils disponibles, `_capacity` exige au moins 8
joueurs évaluables, sinon le contexte passe en `collective_only`.

## 9. Pistes d'ingestion (sans dépense)

1. **OpenFootball / football-data.co.uk** : résultats déjà importés ; les
   feuilles de match ne contiennent pas de stats individuelles.
2. **StatsBomb Open Data** (licence ouverte, attribution) : événements
   détaillés pour certains championnats et compétitions internationales —
   meilleur candidat pour les minutes, tirs, xG et compositions.
3. **API-Football** (clé existante dans le projet) : `fixtures/players` donne
   minutes, note, tirs, passes, tacles par match. Quota gratuit limité : à
   ingérer de façon incrémentale, priorité aux compétitions couvertes par le
   backtest.
4. **FBref/StatsBomb via scrape** : conditions d'utilisation restrictives ;
   non implémenté.

L'architecture d'adaptateur (`data_sources`, `player_match_stats.observed_at`,
`fixture_sources`) permet d'ajouter une source sans toucher aux moteurs.
