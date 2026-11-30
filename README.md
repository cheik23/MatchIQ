# MatchIQ v0.2 — Analyste IA local et calendriers élargis

MatchIQ est un prototype local personnel d'analyse football. Aucun compte utilisateur ni service payant n'est requis pour exécuter le prototype.

## Démarrage simple sous Windows

1. Télécharge `MatchIQ_AnalysteIA_v0.3.zip` puis **extrais tout son contenu** dans un dossier. Le dossier extrait s’appelle `MatchIQ_v1`.
2. Si Python n'est pas installé, double-clique sur `1_INSTALLER_PYTHON.bat`. Cela ouvre WinGet pour installer le gestionnaire Python officiel et gratuit. Quand c'est fini, ferme la fenêtre.
3. Double-clique sur `2_DEMARRER_MATCHIQ.bat`. Il ouvre le frontend, crée l'environnement local `.venv`, installe les dépendances gratuites et démarre l'API dans une seconde fenêtre PowerShell.
4. La documentation de l'API est disponible à `http://127.0.0.1:8000/docs` tant que la fenêtre du backend reste ouverte.
5. Pour les tests, double-clique sur `3_TESTER_MATCHIQ.bat` après le premier démarrage.

Important : ne lance pas les commandes depuis `C:\Users\leanc` si le projet n'est pas dans ce dossier. Les scripts fournis trouvent automatiquement leur dossier et évitent cette erreur.

## Démarrage manuel (alternative)

Ouvre PowerShell dans le dossier extrait `MatchIQ_v1`, puis exécute :

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

Puis ouvre `frontend\index.html` dans le navigateur. L'adresse `127.0.0.1:8000` ne répondra que lorsque le backend est lancé ; sinon, le navigateur affiche `ERR_CONNECTION_REFUSED`.

## Ce qui fonctionne

- Interface responsive : tableau de bord, calendrier, analyse exploratoire Poisson, comparateur théorique, laboratoire, état des sources et nouvelle section **MatchIQ Analyste IA**.
- API FastAPI locale : `/health`, `/api/matches`, `/api/predictions`, `/api/value`, `/api/analysis/report`, `/api/analyst/chat`, `/api/analyst/health` et `/api/sources/status`.
- L'Analyste IA crée des rapports déterministes, offre un chatbot local facultatif via Ollama et revient automatiquement à un mode sans LLM si le modèle ne répond pas.
- Import du catalogue des compétitions OpenLigaDB : `GET /api/sources/openligadb/leagues?season=2026`.
- Import de matchs à venir sur plusieurs compétitions en une action : `POST /api/sources/openligadb/import-upcoming` (jusqu'à 12 compétitions par demande, fenêtre de 1 à 180 jours).
- Les imports sont idempotents par identifiant du fournisseur : relancer l'import met à jour une rencontre importée au lieu d'en créer un doublon.
- SQLite locale initialisée automatiquement au démarrage ; les données existantes ne sont pas migrées vers PostgreSQL.
- Schéma PostgreSQL cible dans `database/schema.sql` pour une évolution future.
- Tests automatisés dans `backend/tests` ; les nouveaux tests n'appellent pas Internet et utilisent des réponses simulées.

## Ajouter davantage de matchs

1. Lance MatchIQ avec `2_DEMARRER_MATCHIQ.bat`.
2. Dans l'application, ouvre **Matchs** puis clique sur **Découvrir les compétitions**.
3. Choisis la saison de départ, la période future (30, 60, 90 ou 180 jours) et jusqu'à 12 compétitions proposées par le catalogue OpenLigaDB.
4. Clique sur **Importer les matchs à venir**. Le calendrier est enregistré dans la base SQLite locale et réapparaît dans la liste des matchs.
5. Pour ajouter d'autres compétitions, décoche une partie de la sélection puis coche des compétitions différentes et relance l'import.

OpenLigaDB est une source communautaire sans clé API requise. Elle propose des calendriers et résultats dans les compétitions qu'elle couvre ; elle ne garantit pas la couverture de tous les pays ou de toutes les ligues. Respecte les limites et la disponibilité du service, et évite les appels répétitifs inutiles.

**Important :** cette intégration importe des rencontres, pas des cotes bookmaker. MatchIQ n'indique pas qu'un match possède une cote réelle tant qu'aucun fournisseur de cotes n'est connecté. Les statistiques de joueurs, blessures, compositions officielles, xG/xA et tactiques vidéo ne sont pas disponibles grâce à ce seul connecteur.

## Utiliser l'Analyste IA

1. Ouvre **Analyste IA**, choisis un match importé ou de démonstration puis sélectionne **Expert** ou **Maximum**.
2. Choisis **Expliquer et comparer** ou **Classement argumenté**. Ce dernier mode refuse de classer les value bets réelles lorsqu'il n'existe pas de cotes horodatées et de probabilités suffisamment fondées.
3. Clique sur **Générer le rapport** puis pose tes questions dans le chat.
4. Pour l'IA locale, configure `MATCHIQ_OLLAMA_URL` et `MATCHIQ_OLLAMA_MODEL` avant de démarrer le backend. Par défaut, le projet vérifie `http://127.0.0.1:11434` et le modèle `qwen3:8b`. Aucun modèle n'est téléchargé automatiquement.
5. Si Ollama est indisponible, le mode statistique sans LLM reste fonctionnel.

Les rapports font volontairement apparaître les données manquantes au lieu d'inventer des statistiques d'équipe ou de joueurs.

## Limites assumées de cette version

- Les trois rencontres et les cotes montrées dans le frontend sont **fictives et illustratives**.
- OpenLigaDB peut être interrogé sur demande pour importer les matchs des compétitions qu’elle annonce, mais aucune cote bookmaker réelle n’est connectée.
- Le modèle Poisson utilise des paramètres manuels : il n'est ni entraîné ni validé sur des matchs réels.
- MatchIQ ne place aucun pari et ne promet aucun profit.
- Les données live sportives et de bookmakers ne sont pas garanties gratuites. Il faudra vérifier les quotas, les licences et la couverture de chaque fournisseur avant d'activer un connecteur.

## Architecture

- Frontend : HTML/CSS/JavaScript autonome, zéro étape de compilation.
- Backend : Python + FastAPI.
- Base locale : SQLite.
- Schéma relationnel pour l'évolution : PostgreSQL, voir `database/schema.sql`.

## Pour garder un coût logiciel à 0 €

Tout tourne sur le PC et les dépendances du prototype sont gratuites. Aucun hébergement ou abonnement n'est requis. Une connexion Internet est nécessaire lors de la première installation des dépendances. Les données sportives réelles et certains usages des données historiques peuvent être soumis à des restrictions séparées.
