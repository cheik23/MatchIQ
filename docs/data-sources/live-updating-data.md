# Actualisation des données de MatchIQ

## 1. Source quotidienne sans clé API

Open-Matchday est la source la plus simple pour rafraîchir les données
actuelles des sept championnats sans clé API. Le dépôt upstream actualise ses
fichiers par une tâche quotidienne ; le commit de rafraîchissement du
30 novembre 2026 a été publié à 09:26 UTC. La fréquence amont est quotidienne,
pas en direct.

Pour la saison 2026/27, les fichiers de Premier League, La Liga, Bundesliga,
Serie A, Ligue 1, Eredivisie et Primeira Liga comprennent :
- résultats et scores ;
- calendrier des matchs à venir ;
- événements/buts lorsque le fichier goals est publié ;
- statistiques de match présentes dans les CSV, avec des trous selon la
  compétition et le fournisseur.

Les statistiques disponibles varient par championnat et journée. Le
collecteur conserve les champs bruts et les valeurs manquantes comme absentes,
jamais comme zéro. Cette source ne garantit pas xG, compositions, blessures,
tracking, statistiques événementielles complètes, ni cotes. Elle n'est pas
un flux live.

**Restriction de droits importante :** le dépôt Open-Matchday indique un
usage informatif/non commercial uniquement. Il interdit de vendre, concéder
une licence, sous-licencier ou faire payer l'accès aux données, y compris au
sein d'un produit payant. Les conditions des fournisseurs amont s'appliquent
également. Attribution à conserver : open-matchday et les fournisseurs
concernés. Ne pas utiliser ces données pour un produit MatchIQ commercial
ou un service payant sans autorisation écrite des ayants droit.

Collecte manuelle (staging isolé) :

```bash
python scripts/collect_top_seven_leagues.py \
  --season 2627 --all-seven --acknowledge-noncommercial-terms
```

La collecte télécharge les fichiers résultats, calendrier et buts des sept
compétitions, enregistre les manifestes et conserve les versions différentes
des observations. Les répétitions identiques sont dédupliquées par empreinte
SHA-256. Les manifestes listent les identifiants présents dans chaque
publication, afin de distinguer les fichiers courants des anciens enregistrements
de matchs reportés ou supprimés. L'identifiant source d'un match est stable
lorsque sa date change. La base par défaut est :

`~/.local/state/matchiq/open-matchday-noncommercial-staging.sqlite3`

## 2. Automatisation quotidienne locale

Le script `scripts/refresh_open_matchday_daily.sh` exécute la collecte des
sept championnats avec le Python de `.venv`. Il :
- utilise la même base staging non commerciale ;
- empêche deux collectes simultanées avec `flock` ;
- conserve les journaux dans
  `~/.local/state/matchiq/open-matchday-daily.log` ;
- ne lit aucun secret et ne touche jamais à `backend/matchiq.sqlite3`.

La saison par défaut est 2026/27 (`2627`). Pour changer de saison, définir
`MATCHIQ_OPEN_MATCHDAY_SEASON` dans l'environnement avant de lancer le script.

Après avoir récupéré cette branche et vérifié que le script fonctionne une
première fois, ajoute la tâche cron suivante :

```cron
CRON_TZ=UTC
0 11 * * * bash /home/leanc/MatchIQ/scripts/refresh_open_matchday_daily.sh
```

Elle lancera la collecte tous les jours à 11:00 UTC. Le script interroge
d'abord le manifeste upstream et ne collecte que si la publication du jour
est effectivement disponible pour la saison demandée. Le 30 novembre 2026,
le commit daily upstream a été publié à 09:26 UTC ; l'horaire de 11:00 UTC
laisse une marge, sans supposer que le fournisseur publie toujours à la
même minute. Pour l'installer :

```bash
crontab -e
```

Puis colle les deux lignes cron ci-dessus et enregistre.

Vérification après la première exécution :

```bash
tail -n 80 ~/.local/state/matchiq/open-matchday-daily.log
```

Pour déclencher une première collecte immédiatement, avant de créer le cron :

```bash
cd ~/MatchIQ
git fetch origin
git switch feat/whoscored-data-collector
git pull --ff-only origin feat/whoscored-data-collector
source .venv/bin/activate
python scripts/collect_top_seven_leagues.py \
  --season 2627 --all-seven --acknowledge-noncommercial-terms
```

Le collecteur conserve dans les CSV bruts les colonnes statistiques présentes
dans les résultats : scores FT/HT, tirs, tirs cadrés, fautes, cartons, corners,
corners par mi-temps et minutes de buts. Au snapshot upstream du 30 novembre
2026 (matchs terminés jusqu'au 29 novembre), les 7 CSV contenaient 824
résultats et 1 540 rencontres à venir. Les statistiques HT/tirs/tirs cadrés/
fautes/cartons étaient renseignées sur 814 des 824 résultats ; les corners
étaient présents sur les 824. La chronologie des minutes de buts figurait sur
538 lignes de résultats. La couverture précise par ligue :

| Championnat | Résultats | Calendrier | HT/tirs/fautes/cartons | Corners | Minutes de buts |
|---|---:|---:|---:|---:|---:|
| Premier League | 120 | 260 | 110 | 120 | 109 |
| La Liga | 138 | 242 | 138 | 138 | 120 |
| Bundesliga | 99 | 207 | 99 | 99 | 91 |
| Serie A | 128 | 252 | 128 | 128 | 121 |
| Ligue 1 | 108 | 198 | 108 | 108 | 97 |
| Eredivisie | 126 | 180 | 126 | 126 | 0 |
| Primeira Liga | 105 | 201 | 105 | 105 | 0 |
| **Total** | **824** | **1 540** | **814** | **824** | **538** |

Ces chiffres sont le snapshot upstream inspecté le 30 novembre 2026, pas une
garantie permanente : ils changent à chaque publication. Les buts détaillés
par joueur/minute dans `goals_2627.csv` ne sont pas publiés pour toutes les
ligues.

Le dépôt upstream expose aussi, dans certains dossiers, des fichiers
`odds_1x2`, `odds_fixtures`, `odds_markets` et `over25`. Ils ne sont pas
décrits dans son README, son dictionnaire de données ni sa table de provenance
au moment de la vérification. Ils sont donc volontairement exclus du collecteur
Open-Matchday : ne pas les intégrer au modèle de paris sans connaître leur
fournisseur exact, leurs horodatages et leurs droits de réutilisation.

**Limite de fonctionnement :** cron dans WSL ne s'exécute que si la machine
Windows et WSL sont démarrés et que le service cron tourne. Cette solution
n'actualise donc pas les données lorsque le PC est éteint. Il faudra
démarrer/activer le service cron après le lancement de WSL, selon la
configuration de cette distribution.

Pour une actualisation 24 h/24, PC éteint, un worker hébergé et une base
persistante distincte dédiés à MatchIQ seront nécessaires. Aucun projet
Neon, aucune base distante, aucun déploiement et aucun scheduler cloud ne
sont créés par ce changement.

## 3. football-data.org : alternative API pour les scores retardés

Le connecteur `backend/app/football_data_org_collector.py` et le CLI
`scripts/collect_football_data_org.py` prennent en charge les sept codes
PL, PD, BL1, SA, FL1, DED et PPL.

Le Free Tier fournit les données de base : calendriers, résultats et
classements. Les horaires/scores sont retardés ; pas de scores live ni de
statistiques avancées. La limite annoncée est de 10 appels par minute.
Une passe complète avec classements utilise 14 appels, car le collecteur
effectue un appel matchs et un appel classement par compétition.

Références officielles consultées le 30 novembre 2026 :
- https://www.football-data.org/pricing
- https://www.football-data.org/coverage
- https://www.football-data.org/client/register
- https://docs.football-data.org/general/v4/policies.html

Les conditions affichées lors de l'inscription indiquent notamment :
- une clé API est destinée à une seule application ;
- la clé doit rester confidentielle et ne doit pas être stockée dans un dépôt
  open source ;
- l'application ou le site doit afficher l'attribution exacte :
  "Football data provided by the Football-Data.org API" ;
- après résiliation de l'abonnement, le client ne peut plus référencer les
  données Football-Data sur son propre site ou service.

La page de conditions consultée ne mentionne pas d'interdiction explicite
d'usage commercial pour le Free Tier ; cela ne remplace pas une vérification
des conditions applicables à l'application MatchIQ. Ne pas utiliser cette
source tant que l'inscription et l'usage de la clé pour MatchIQ n'ont pas
été acceptés par le titulaire du compte. Prévoir l'attribution visible dans
l'application avant toute exposition des données.

Le collecteur conserve les matchs et classements dans une base de staging
séparée, avec provenance, attribution et empreintes. Le jeton est lu depuis
`FOOTBALL_DATA_TOKEN`, jamais écrit dans le staging ou le dépôt.

Configuration du jeton et collecte manuelle :

```bash
read -rsp "football-data.org token: " FOOTBALL_DATA_TOKEN
export FOOTBALL_DATA_TOKEN
echo
python scripts/collect_football_data_org.py --all-seven --acknowledge-terms
unset FOOTBALL_DATA_TOKEN
```

Base par défaut :

`~/.local/state/matchiq/football-data-org-current-staging.sqlite3`

## 4. OpenLigaDB : complément communautaire

OpenLigaDB est une API communautaire sous ODbL 1.0, particulièrement utile
pour certaines compétitions allemandes. Le collecteur compare les dates de
modification des journées via `getlastchangedate` et ne recharge que les
journées qui ont changé. Sa couverture des sept ligues n'est pas garantie ;
elle ne remplace donc pas une source de résultats homogène sur tout le
périmètre.

## 5. Archives : ne pas confondre avec l'actualisation

- **Wyscout Open Event Dataset** : corpus historique de 1 826 matchs de
  2017/18 pour cinq championnats, soit 3 071 395 événements individuels
  dans le staging local actuellement vérifié. Ce n'est pas une source de
  saison courante.
- **Football-Data.co.uk** : statistiques et cotes historiques ; ses fichiers
  2026/27 sont mis à jour selon leur calendrier de publication, mais ne
  forment pas un flux temps réel. Collecte séparée possible pour le périmètre
  des sept ligues :
  `python scripts/collect_football_data_odds.py --all-seven --season 2627
  --acknowledge-personal-noncommercial-terms`. Les données restent dans un
  staging distinct, en usage personnel/non commercial uniquement, avec les
  droits amont à respecter.
- **StatsBomb Open Data** : publications de recherche limitées ; pas de
  licence commerciale générale.

## 6. Architecture et sécurité

- Les sources restent dans des bases de staging séparées.
- Les charges brutes, identifiants fournisseur, URL, licence, attribution,
  horodatages, empreintes SHA-256 et exécutions sont conservés.
- Les changements de score/statut/date créent une nouvelle version ; les
  anciennes ne sont pas supprimées automatiquement.
- Aucun collecteur n'écrit dans `backend/matchiq.sqlite3`.
- Aucun merge automatique dans les tables canoniques, aucune fusion floue
  entre équipes/joueurs/matchs, aucune écriture de prédictions.
- HTTP 429 arrête le collecteur ; aucun retry agressif.
- Les champs absents restent absents/null, jamais transformés en zéro.
- WhoScored direct reste non activé sans licence officielle ; API.SH reste
  désactivé avec budget zéro et droits sous-jacents non vérifiés.
- La collecte ne place aucun pari.

## 7. Calibration quotidienne du journal live

L'automate `scripts.matchiq_v3_automation` expose également la tâche
`calibrate`. Elle :
- lit uniquement les prédictions live (`is_backtest=0`) déjà réglées ;
- n'effectue aucun appel réseau et ne consomme aucun quota fournisseur ;
- exige au moins 300 observations d'entraînement et 100 observations
  d'évaluation chronologique par marché ;
- conserve les probabilités brutes et n'active une transformation Platt que
  si Brier et log loss s'améliorent hors échantillon ;
- réutilise le résultat si la même fenêtre et les mêmes observations sont
  présentes ; une modification de prédiction, de score ou d'identité force
  une nouvelle évaluation ;
- conserve les calibrations live séparées des calibrations de backtest.

Test manuel sans écriture ni réseau :

```bash
cd ~/MatchIQ
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task calibrate
```

Exécution réelle après le règlement quotidien :

```bash
cd ~/MatchIQ
PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task calibrate --apply
```

Pour l'ajouter au crontab existant, après la ligne `settle` de 06:15 (heure
locale du service cron), ajouter :

```cron
20 6 * * * cd /home/leanc/MatchIQ && mkdir -p .matchiq-state && PYTHONPATH=. .venv/bin/python -m scripts.matchiq_v3_automation --task calibrate --apply >> /home/leanc/MatchIQ/.matchiq-state/calibration.log 2>&1
```

Le journal d'exécution est `~/.local` n'est pas utilisé ici ; le chemin réel
est `/home/leanc/MatchIQ/.matchiq-state/calibration.log`. Si le volume
minimum n'est pas atteint, la tâche renvoie `insufficient_settled` et
n'enregistre aucun calibrateur.

## 8. Ce qui manque pour une vraie analyse en direct

Le flux quotidien gratuit ne remplace pas une API live et autorisée. Pour
obtenir des événements en direct, compositions officielles, blessures,
statistiques avancées homogènes (xG, xA, tirs, tirs cadrés, corners,
possession, pressions), tracking et cotes pré-match/live, il faudra une ou
plusieurs sources sous licence adaptée à MatchIQ. Ne pas combler ces champs
par des estimations non sourcées.
