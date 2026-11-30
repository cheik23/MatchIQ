# Actualisation des données de MatchIQ

## Objectif et limites

MatchIQ distingue les archives des collectes de saison en cours. Les sources
historiques Wyscout et Football-Data.co.uk ne sont pas un flux temps réel.

Pour une actualisation gratuite des sept championnats ciblés, le connecteur
football-data.org v4 couvre PL, PD, BL1, SA, FL1, DED et PPL dans le Free Tier.
Ce plan fournit calendriers, horaires retardés, scores retardés et classements,
avec une limite annoncée de 10 appels par minute. Il ne comprend pas les
scores live ni les statistiques avancées (tirs, corners, possession, fautes,
cartons, etc.). Voir les pages officielles Pricing et Coverage.

Le plan gratuit nécessite un jeton et est soumis aux conditions d'utilisation
du fournisseur. Il est destiné à un usage gratuit/personnel ; ne pas
l'intégrer à un produit commercial sans licence écrite. Conserver l'attribution.

OpenLigaDB reste un complément communautaire, particulièrement pertinent
pour certaines compétitions allemandes. Sa couverture des sept ligues n'est
pas garantie. Football-Data.co.uk demeure une source de statistiques et de
cotes historiques/non commerciales ; ne pas l'utiliser comme source
d'actualisation continue sans autorisation explicite.

## Connecteur current-season

Définir le jeton dans l'environnement sans le committer :

```bash
export FOOTBALL_DATA_TOKEN='...'
```

Collecte des sept championnats :

```bash
python scripts/collect_football_data_org.py --all-seven \
  --acknowledge-personal-noncommercial-terms
```

Collecte ciblée :

```bash
python scripts/collect_football_data_org.py --competition PL \
  --acknowledge-personal-noncommercial-terms
```

Base de staging par défaut :

`~/.local/state/matchiq/football-data-org-current-staging.sqlite3`

Le programme utilise deux appels par compétition lorsqu'il collecte les
classements. Il attend au moins 6,1 secondes entre les appels (10/minute
maximum) et s'arrête sur HTTP 429. Une passe complète de sept compétitions
fait donc 14 appels et dure au moins environ 80 secondes.

Chaque match est conservé comme observation brute versionnée par empreinte
SHA-256. Une collecte identique ne crée pas de doublons ; une modification
de score, statut ou date crée une nouvelle version. Le jeton n'est jamais
stocké dans les observations. Aucune écriture n'est faite dans la base
analytique principale.

## Fréquence conseillée

- Calendriers et classements : une collecte toutes les 6 heures.
- Journée de match : une collecte toutes les 30 à 60 minutes peut réduire
  le délai de détection, mais les scores du Free Tier restent retardés par
  le fournisseur et ne deviennent pas du live.
- Archives Football-Data.co.uk : contrôle 2 fois par semaine, uniquement
  quand les fichiers sont publiés et dans le respect des conditions.
- Wyscout Open Event Dataset : collecte ponctuelle du corpus historique ;
  aucune actualisation de saison courante.

Ne pas lancer une collecte chaque minute : cela consommerait la limite
gratuite, sans rendre les données plus fraîches que la source.

## Automatisation et disponibilité permanente

Une tâche cron/systemd locale ne fonctionne que lorsque le PC/WSL est actif.
Pour fonctionner PC éteint, l'orchestrateur doit tourner sur un service
distant autorisé (ex. un worker hébergé avec stockage PostgreSQL persistant),
avec le jeton stocké dans un gestionnaire de secrets. L'activation d'un
scheduler distant, d'une base distante ou d'un déploiement ne fait pas partie
de cette modification : elle nécessite de choisir/confirmer la cible
d'hébergement et ses conditions de gratuité.

## Données absentes

Le connecteur gratuit ne doit pas fabriquer de valeurs pour xG, tirs, tirs
cadrés, corners, possession, pressions, compositions, blessures ou cotes.
Ces champs restent absents jusqu'à intégration d'une source autorisée qui
les publie. Les données de la source demeurent isolées jusqu'à validation
du crosswalk, du schéma canonique et de la qualité.
