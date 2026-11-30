# WhoScored — audit de couverture et connecteur MatchIQ

**Statut :** connecteur prêt pour validation, désactivé par défaut  
**Branche :** `feat/whoscored-data-collector`  
**Fournisseur d'accès documenté :** [API.SH — WhoScored API](https://api.sh/whoscored-api)  
**Base des appels :** `https://api.api.sh/whoscored/v1`

## 1. Décision d'architecture

MatchIQ ne doit pas dépendre exclusivement du connecteur WhoScored de SoccerData. Le connecteur SoccerData couvre déjà les calendriers, absences et événements, mais ne fournit pas à lui seul l'ensemble des tableaux statistiques et pages de profils décrits par WhoScored.

La présente extension ajoute un client HTTP dédié à l'API tierce API.SH. Elle ne réalise pas de scraping direct de `whoscored.com`, ne contourne aucune protection technique et n'intègre aucune donnée dans la base historique.

Le client préserve la réponse JSON du fournisseur dans `data`, y compris le champ `raw` lorsqu'il est fourni. Le travail de rapprochement, de normalisation et d'import dans les tables canoniques reste une étape séparée.

## 2. Inventaire des neuf endpoints

Chaque appel est annoncé à **1 crédit** par API.SH. Les champs et filtres disponibles dépendent de la compétition, de la saison et des données publiées par WhoScored.

| Endpoint | Usage | Données décrites par le fournisseur |
|---|---|---|
| `regions` | Découverte du catalogue | Régions/pays/continents, identifiants, noms, tournois rattachés |
| `tournament` | Saison et compétition | Identifiants de saison/stage, classement général, domicile/extérieur, forme récente, journées, résultats et meilleurs buteurs |
| `livescores` | Résultats par date | Matchs du jour, statut, temps écoulé, équipes, scores, cartons, mi-temps, prolongations et tirs au but |
| `fixtures` | Calendrier d'une saison par mois | Rencontres, dates et résultats d'un stage/saison |
| `match` | Centre de match | Stade, arbitre, affluence, scores, entraîneurs, formations successives, statistiques d'équipe, incidents, compositions, joueurs, notes, statistiques minute par minute et événements avec coordonnées et qualifications |
| `player-stats` | Tableaux statistiques des joueurs | Joueur, équipe, poste, âge, taille, poids, apparitions, minutes, note et statistiques de la catégorie choisie ; filtres saison, équipe, joueur ou match ; pagination `next_page` |
| `team-stats` | Tableaux statistiques des équipes | Catégories `summary`, `defensive`, `offensive`, `xg`, répartition domicile/extérieur, cumuls par match, par 90 minutes ou total |
| `player` | Profil joueur | Nom, photo, équipe actuelle, numéro, âge, date de naissance, taille, nationalité, postes et compétitions/saisons |
| `team` | Profil équipe | Nom, stage courant et identifiants des tournois, régions, saisons et stages |

### 2.1 Filtres importants des statistiques joueurs

`player-stats` expose notamment :

- Sélection : `stage_id`, `team_id`, `player_id`, `match_id`.
- Catégories : `category`, `subcategory` (par exemple zones, situations, précision ou parties du corps pour les tirs ; longueur et type pour les passes).
- Agrégation : `per-game`, `per-90`, `total`.
- Découpage : `overall`, `home`, `away`.
- Tri : statistique, ordre, poste, minimum d'apparitions.
- Pagination : `page`, `limit` (1 à 100), avec `next_page` dans la réponse.

Le client propose `fetch_all_player_stats_pages`, qui suit `next_page` mais impose un plafond explicite de pages. Chaque page supplémentaire consomme un crédit.

### 2.2 Filtres importants des statistiques équipes

`team-stats` accepte notamment `stage_id`, `team_id`, les catégories `summary`, `defensive`, `offensive`, `xg`, les découpages `overall`, `home`, `away` et les agrégations `per-game`, `per-90`, `total`.

### 2.3 Ce que SoccerData + OptaLoader apporte déjà

Le connecteur WhoScored de SoccerData expose `read_schedule()`, `read_missing_players()` et `read_events()`. Pour les événements, `read_events(output_fmt="loader")` peut retourner un `OptaLoader` de `socceraction`. Celui-ci lit les fichiers JSON WhoScored déjà téléchargés et expose `competitions()`, `games()`, `teams()`, `players()` et `events()`.

Cela signifie que SoccerData/OptaLoader sait déjà structurer les identifiants de compétitions, matchs, équipes, joueurs et événements d'un match. Ce n'est pas un collecteur indépendant de tous les classements, tableaux de statistiques saisonnières, filtres statistiques, profils complets ou autres pages WhoScored. Les données du chargeur proviennent des fichiers locaux récoltés par SoccerData : OptaLoader ne télécharge pas lui-même les flux distants.

Attention : la documentation SoccerAction avertit que le scraping direct de WhoScored contrevient à ses conditions d'utilisation. La présente branche n'active donc pas ce scraping direct. API.SH est un accès tiers distinct, dont les conditions doivent être vérifiées séparément.

## 3. Couverture et limites

Le catalogue décrit une large couverture fonctionnelle, mais **ne garantit pas que tous les champs existent pour toutes les compétitions, tous les matchs ni toutes les saisons**. Il faut mesurer les champs nuls et les absences de données pendant un pilote ciblé.

Ne pas prétendre que l'API fournit :

- un tracking continu de la position de chaque joueur et du ballon à chaque image ;
- un flux GPS/physique complet (vitesse, accélération, distance) pour chaque joueur ;
- des cotes de bookmakers ;
- un historique complet et garanti de toutes les blessures et suspensions ;
- tous les champs propriétaires bruts d'Opta ou une couverture historique illimitée.

Les notes, coordonnées d'événements et statistiques minute par minute d'un match sont des données d'événements/performance ; elles ne sont pas un tracking continu.

## 4. Sécurité, coût et configuration

Le connecteur est **désactivé par défaut**. Aucun appel réseau n'est effectué sans les trois conditions suivantes :

1. `MATCHIQ_WHOSCORED_ENABLED=true`
2. `MATCHIQ_WHOSCORED_API_KEY` renseignée localement
3. `MATCHIQ_WHOSCORED_MONTHLY_CREDITS` strictement positif

Configuration recommandée pour un essai à coût nul :

```dotenv
MATCHIQ_WHOSCORED_ENABLED=true
MATCHIQ_WHOSCORED_API_KEY=<clé_locale_non_commitée>
MATCHIQ_WHOSCORED_MONTHLY_CREDITS=1000
MATCHIQ_WHOSCORED_LEDGER_PATH=~/.matchiq-state/whoscored-usage.sqlite3
```

Ne pas ajouter la clé au dépôt, aux issues, aux captures d'écran ou aux journaux. Le budget à `1000` est une limite technique locale, pas une promesse contractuelle de gratuité : confirmer les conditions de l'offre gratuite sur le compte API.SH avant toute activation. Le budget reste à **0** si la variable n'est pas configurée.

Le registre des crédits est dans un fichier SQLite distinct, hors de la base MatchIQ, et conserve les réservations/consommations par mois UTC. Il protège aussi les appels concurrents via une transaction SQLite. Les erreurs HTTP et les erreurs de décodage libèrent la réservation ; aucune relance automatique n'est exécutée, afin d'éviter les appels et crédits inattendus.

Le client n'accepte qu'une liste fermée de neuf endpoints et leurs paramètres documentés, refuse les URL de base non autorisées, utilise HTTPS et n'autorise pas les redirections. Il ne journalise jamais la clé.

## 5. Exemple d'utilisation contrôlée

```python
from backend.app.whoscored_provider import create_whoscored_client

with create_whoscored_client() as provider:
    catalogue = provider.fetch_regions()
    print(catalogue["data"])

    # Après sélection explicite d'une compétition et d'un stage :
    # table = provider.fetch_all_player_stats_pages(
    #     stage_id="IDENTIFIANT_STAGE",
    #     category="offensive",
    #     accumulation="per-90",
    #     max_pages=5,
    #     limit=100,
    # )
```

Autres méthodes : `fetch_tournament`, `fetch_livescores`, `fetch_fixtures`, `fetch_match`, `fetch_player_stats`, `fetch_team_stats`, `fetch_player`, `fetch_team`.

Le client retourne une enveloppe contenant la source, l'endpoint, la date de requête, le statut de cache, les crédits annoncés et la réponse complète dans `data`. Il ne normalise pas arbitrairement les valeurs ; les données brutes restent disponibles pour audit.

## 6. Intégration dans MatchIQ — ordre obligatoire

1. Obtenir une clé API.SH et vérifier ses conditions, sa gratuité, ses règles de conservation et les droits de réutilisation/redistribution des données WhoScored/Opta.
2. Exécuter un pilote manuel limité à une seule compétition et une seule saison.
3. Mesurer : champs reçus, valeurs nulles, couverture des matchs, pagination, coût réel, temps de réponse et cache.
4. Comparer les enregistrements à MatchIQ sans aucune écriture dans la base principale.
5. Construire les tables de staging et les crosswalks d'identifiants seulement après validation du pilote.
6. Revoir les collisions et contradictions ; aucune fusion automatique sur les seuls noms ou scores.
7. N'autoriser une ingestion canonique qu'après tests et validation séparée.

## 7. Tests

`backend/tests/test_whoscored_provider.py` teste le comportement hors ligne avec un transport HTTP simulé : désactivation par défaut, clé obligatoire, budget nul, consommation et persistance des crédits, libération après erreur, validation des paramètres, garde-fou de pagination et configuration.

Ces tests ne contactent pas WhoScored ni API.SH et ne démontrent donc pas la disponibilité réelle du fournisseur. Un test réel ne doit être lancé qu'après configuration explicite d'une clé et d'un budget accepté.

## 8. Références techniques

- [Présentation API.SH WhoScored](https://api.sh/whoscored-api)
- [Regions](https://api.sh/docs/whoscored-regions)
- [Tournament](https://api.sh/docs/whoscored-tournament)
- [Livescores](https://api.sh/docs/whoscored-livescores)
- [Fixtures](https://api.sh/docs/whoscored-fixtures)
- [Match centre](https://api.sh/docs/whoscored-match)
- [Player statistics](https://api.sh/docs/whoscored-player-stats)
- [Team statistics](https://api.sh/docs/whoscored-team-stats)
- [Player profile](https://api.sh/docs/whoscored-player)
- [Team profile](https://api.sh/docs/whoscored-team)

API.SH est un fournisseur tiers, pas une API officielle de WhoScored. Sa documentation décrit des données provenant de pages publiques WhoScored. La présence d'un endpoint ou l'accessibilité technique d'une donnée ne confère pas automatiquement les droits de réutilisation, d'entraînement, d'exploitation commerciale ou de redistribution.
