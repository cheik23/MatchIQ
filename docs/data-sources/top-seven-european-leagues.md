# Couverture MatchIQ — sept grands championnats européens

## Périmètre

| Code interne | Code Football-Data | Championnat | Pays |
|---|---|---|---|
| ENG1 | E0 | Premier League | Angleterre |
| ESP1 | SP1 | La Liga | Espagne |
| GER1 | D1 | Bundesliga | Allemagne |
| ITA1 | I1 | Serie A | Italie |
| FRA1 | F1 | Ligue 1 | France |
| NED1 | N1 | Eredivisie | Pays-Bas |
| POR1 | P1 | Primeira Liga | Portugal |

Les identifiants des fournisseurs ne sont pas interchangeables. Les codes
internes servent au périmètre de collecte ; les identifiants externes restent
attachés à la source dans les observations brutes.

## 1. Open-Matchday — résultats, calendrier et statistiques publiées

Fichiers CSV results, fixtures et goals pour les sept compétitions. Le dépôt
documente notamment les scores finaux et mi-temps, tirs, tirs cadrés, fautes,
corners, cartons et minutes de buts. Les buts détaillés sont publiés
uniquement pour certaines compétitions/saisons. Les champs vides restent
indisponibles : ils ne deviennent jamais zéro.

Restriction : la compilation open-matchday accorde un usage informatif et
non commercial seulement. Les droits des fournisseurs amont continuent de
s'appliquer. Ne pas utiliser cette compilation dans un produit payant ni la
redistribuer sans autorisation des titulaires de droits.

Commande de collecte 2026/27 :
python scripts/collect_top_seven_leagues.py --season 2627 --all-seven --acknowledge-noncommercial-terms

Base SQLite isolée :
~/.local/state/matchiq/open-matchday-noncommercial-staging.sqlite3

## 2. Football-Data.co.uk — historique, statistiques et cotes

Un CSV par pays/ligue et saison, avec des colonnes variables selon la période.
Selon la saison et le fournisseur, les fichiers contiennent scores finaux et
mi-temps, tirs, tirs cadrés, corners, fautes, cartons, arbitre et affluence,
ainsi que des cotes bookmaker 1X2, moyennes/maxima de marché, clôture,
Over/Under et Asian Handicap.

Les colonnes d'odds sont conservées telles quelles. Les suffixes et noms de
bookmakers varient selon les saisons ; aucune conversion ni cote manquante
n'est inventée. Les prix sont des instantanés historiques, pas un flux temps
réel. Les saisons absentes sont consignées comme non publiées.

Restriction : le connecteur est classé usage personnel/non commercial et
attend une vérification des conditions des fournisseurs amont. Il ne donne
pas une licence commerciale MatchIQ et n'autorise aucune redistribution.

Saison 2026/27 :
python scripts/collect_football_data_odds.py --all-seven --season 2627 --acknowledge-personal-noncommercial-terms

Essayer les saisons 1993/94 à 2026/27 :
python scripts/collect_football_data_odds.py --all-seven --all-seasons --acknowledge-personal-noncommercial-terms

Base SQLite isolée :
~/.local/state/matchiq/football-data-personal-noncommercial-staging.sqlite3

## 3. Wyscout Open Event Dataset — événements historiques

Le dépôt publie des événements horodatés avec type d'action, joueur, équipe,
période, coordonnées initiales/finales, tags et temps écoulé. Il contient
1 826 matchs domestiques de 2017/18 pour cinq championnats :
- Premier League : 380 ;
- La Liga : 380 ;
- Bundesliga : 306 ;
- Serie A : 380 ;
- Ligue 1 : 380.

Le jeu de données publié ne comprend pas de matchs Eredivisie ou Primeira
Liga. Il contient aussi 64 matchs de Coupe du monde 2018 et 51 matchs de
l'Euro 2016. Ces positions décrivent les événements, pas le déplacement
continu de chaque joueur à chaque instant.

Le dépôt indique une licence CC BY 4.0 ; conserver l'attribution Pappalardo /
Massucco et le DOI de la collection Figshare.

Lister la couverture :
python scripts/collect_wyscout_open_data.py --list

Pilote de trois matchs de Ligue 1 :
python scripts/collect_wyscout_open_data.py --league FRA1 --limit 3

Pilote multi-ligues :
python scripts/collect_wyscout_open_data.py --all-seven --limit 10

Base SQLite isolée :
~/.local/state/matchiq/wyscout-research-staging.sqlite3

Le collecteur ignore les matchs déjà présents, sauf avec --refresh.

## 4. StatsBomb Open Data

Données de recherche pour certaines compétitions/saisons : matches,
événements, lineups et fichiers 360 sélectionnés. La disponibilité réelle
doit être lue dans le catalogue StatsBomb, pas supposée pour les sept ligues.
Le dépôt n'accorde pas une licence commerciale générale ; l'usage de
recherche et l'attribution restent requis.

## 5. OpenLigaDB

API communautaire sous ODbL 1.0, particulièrement utile aux championnats
allemands et aux compétitions qu'elle expose. Elle donne catalogue, équipes,
journées, résultats, classement, buteurs et métadonnées. Elle ne constitue
pas une couverture homogène des sept ligues ni une source de tracking/xG.

## Architecture et règles de sûreté

- Chaque source a une base de staging indépendante.
- Les charges brutes, empreintes SHA-256, URL, licence, attribution et runs
  sont conservés.
- Les mises à jour créent de nouvelles observations ; elles ne détruisent pas
  l'historique déjà collecté.
- Aucun collecteur n'écrit dans backend/matchiq.sqlite3.
- Aucun merge automatique dans les tables canoniques, aucune fusion floue de
  joueurs/équipes/matchs et aucune écriture de prédictions.
- Les collisions inter-fournisseurs doivent être résolues dans un chantier de
  crosswalk dédié, avec provenance et score de confiance.
- Une absence de donnée ne devient jamais zéro.
- HTTP 429 stoppe le collecteur ; aucun retry agressif.
- WhoScored direct reste non activé sans licence officielle. API.SH reste
  désactivé par défaut avec budget zéro et droits sous-jacents non vérifiés.
- La collecte de données ne place aucun pari.

## Lacunes connues

Les collecteurs ne fournissent pas, pour les sept ligues et toutes les saisons :
xG et xA homogènes, pressions complètes, cartes de tirs uniformes, positions
de chaque joueur en continu, tracking GPS, vitesse, accélérations, charge
physique, données médicales, compositions et absences historiques exhaustives,
arbitrage complet ou historique exhaustif des cotes tick-by-tick. Ces champs
doivent rester absents lorsque la source ne les publie pas.
