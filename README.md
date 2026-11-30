# MatchIQ 4.0

MatchIQ est une plateforme locale d'analyse du football et d'aide à la décision. Le dépôt réunit une interface web, une API Python/FastAPI, des connecteurs de données, des traitements d'identité et de réconciliation des rencontres, des modèles statistiques, des outils de simulation et des garde-fous de décision.

> **État du projet : expérimental / en développement.** Les rapports de validation de novembre 2026 documentent les contrôles réalisés et les limites encore ouvertes. MatchIQ ne garantit ni exactitude prédictive ni rentabilité et ne place aucun pari.

## Fonctionnalités présentes dans le code

- API FastAPI et interface web HTML/CSS/JavaScript.
- Import et normalisation de calendriers, résultats, classements, cotes et informations joueurs via plusieurs adaptateurs.
- Résolution d'identité, déduplication, rapprochement multi-sources et traçabilité.
- Contexte collectif et joueur, modèles de prédiction, simulations et évaluations historiques.
- Moteur de décision et politique de risque avec exécution manuelle uniquement.
- Journal prospectif et mécanismes de collecte / règlement locaux.
- Analyste déterministe et intégration LLM locale expérimentale.

La présence d'un connecteur dans le dépôt ne signifie pas qu'une source est activée, qu'elle fournit des données actuellement, ni que son utilisation est gratuite ou autorisée sans condition. Vérifier les quotas, la couverture et les licences de chaque fournisseur avant activation.

## État scientifique et limites connues

Les rapports de `docs/matchiq-v4/` doivent être lus avant d'interpréter les résultats.

- Le dernier gate scientifique qualifie MatchIQ 4.0 de **partiellement validé**.
- Sur 2 354 rencontres, les comparaisons entre modèle collectif et Elo ne démontrent pas de supériorité statistique générale du collectif.
- L'analyse individuelle historique est limitée par la disponibilité temporelle prouvable des données.
- La fusion de sources et d'identités nécessite encore une revue des conflits et des cas ambigus ; aucune fusion automatique ne doit être faite sur le seul nom ou le score.
- Le suivi prospectif documenté au 30 novembre 2026 ne comporte que 13 rencontres couvertes et aucune rencontre réglée. Il est donc trop tôt pour conclure sur les performances en conditions réelles.
- La CLV et le ROI ne sont pas démontrés ; les cotes exploitables sont insuffisantes.
- L'Analyste LLM reste expérimental : les réponses non étayées doivent être rejetées au profit du mode déterministe.
- Le scheduler documenté fonctionne localement et dépend de la disponibilité de la machine / WSL. Aucun service 24 h/24 n'est fourni par ce dépôt.

## Garde-fous de décision

La politique documentée comprend notamment : Kelly fractionné, plafonds de mise et d'exposition, edge minimal, cotes fraîches, éligibilité explicite et exécution manuelle (`manual_only`). Une probabilité estimée n'est pas une garantie. Ne jamais utiliser un calcul exploratoire comme ordre de mise.

## Architecture

- **Frontend :** `frontend/`
- **Backend :** Python + FastAPI, `backend/app/`
- **Tests :** pytest, `backend/tests/`
- **Automatisation et audits :** `scripts/`
- **Documentation de validation :** `docs/matchiq-v2/`, `docs/matchiq-v3/`, `docs/matchiq-v4/`
- **Schéma relationnel cible :** `database/schema.sql`

La base SQLite de travail, les sauvegardes, les secrets et les données locales ne sont volontairement pas publiés. Un clone GitHub ne contient donc pas l'historique personnel local.

## Démarrage local

### Linux / WSL

Depuis la racine du dépôt :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8001
```

Ouvrir ensuite `frontend/index.html` dans le navigateur. Documentation API : `http://127.0.0.1:8001/docs`.

### Windows

Depuis PowerShell à la racine du dépôt :

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\Start-MatchIQ.ps1
```

Le script lance le frontend et prépare le backend local. L'API est configurée sur le port 8001.

La première installation requiert Internet. Les clés des fournisseurs doivent être configurées localement et ne doivent jamais être ajoutées au code, aux commits ou aux issues publiques.

## Tests

```bash
python -m pytest backend/tests -q
python -m compileall -q backend scripts
```

Les résultats chiffrés des rapports sont datés et limités au périmètre indiqué dans chaque document. La CI vérifie les tests et la compilation sur les changements futurs ; elle ne remplace pas une validation des données réelles ni les tests d'intégration nécessitant des services externes.

## Données, confidentialité et exclusions

Les éléments suivants sont exclus de Git :

- bases SQLite / fichiers DB locaux ;
- fichiers `.env`, clés privées et secrets ;
- environnements virtuels, caches, logs et fichiers temporaires ;
- sauvegardes, archives et rapports locaux de travail ;
- connecteur MatchEnDirect et documents préparatoires associés, hors périmètre du projet.

Préserver les sauvegardes locales indépendamment du dépôt. Ne pas publier de données personnelles, de données de compte, de clés API ni de dumps de base.

## Licence

Aucun fichier de licence n'est défini à ce jour. La visibilité publique du dépôt n'accorde pas automatiquement de droit de réutilisation, redistribution ou exploitation. Les fichiers de données et les éléments provenant de tiers peuvent relever de conditions distinctes.


## Collecte multi-sources — sept championnats européens

Un chantier séparé ajoute des collecteurs de données pour la Premier League,
La Liga, Bundesliga, Serie A, Ligue 1, Eredivisie et Primeira Liga. Il couvre
les calendriers/résultats, statistiques publiées, cotes historiques sous
conditions de licence et un corpus historique d'événements Wyscout.

Lire impérativement la matrice de couverture, les restrictions de droits et
les commandes dans docs/data-sources/top-seven-european-leagues.md avant toute
collecte. Chaque source écrit dans sa propre base SQLite de staging et ne
modifie pas la base MatchIQ ni les tables analytiques canoniques.


## Actualisation de la saison en cours

Le périmètre 2026/27 des sept championnats est disponible via Open-Matchday :
résultats, calendriers, scores à la mi-temps, tirs, tirs cadrés, fautes,
cartons, corners (dont les splits par mi-temps) et minutes de buts selon la
couverture. La source upstream est publiée quotidiennement, pas en direct.
Une tâche locale WSL peut la récupérer vers le staging SQLite dédié, après
vérification que la publication du jour est disponible.

Consulter impérativement
[`docs/data-sources/live-updating-data.md`](docs/data-sources/live-updating-data.md)
pour les statistiques et leur couverture, les restrictions non commerciales,
la commande de première collecte et l'installation de la tâche quotidienne.
Aucun déploiement, scheduler cloud ou import automatique vers la base
analytique principale n'est activé par ce collecteur.
