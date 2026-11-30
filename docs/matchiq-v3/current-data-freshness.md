# MatchIQ 3.0 — fraîcheur des données actuelles

Date de référence : 2026-11-29 05:10 UTC. Mesures :
`reports/matchiq_v3_p0/inventory.json`.

## 1. Tableau de fraîcheur

| Donnée | Dernière mise à jour | Âge | Fréquence attendue | Statut |
|---|---|---|---|---|
| Résultats (`historical_matches`) | 2026-11-01 20:00 UTC | **27 jours** | quotidienne | **périmé** |
| Calendrier (`matches.updated_at`) | 2026-11-01 22:57 UTC | **654 h** | quotidienne | **périmé** |
| Statistiques joueurs (FPL) | 2026-11-28 22:29 UTC | 6,7 h | 12 h | frais |
| Profils joueurs | 2026-11-28 22:54 UTC | 6,3 h | 12 h | frais |
| Cotes | 2026-10-29 14:22 UTC | **734,8 h** | avant match | **périmé** |
| Compositions | — | jamais | avant match | **absent** |
| Absences | — | jamais | quotidienne | **absent** |
| Classements officiels | — | jamais | quotidienne | **absent** |
| Synchronisation football-data.org | 2026-10-27 21:27 UTC | 30 jours | — | arrêtée |
| Job `results` | 2026-11-28 22:51 UTC | 6,3 h | 6 h | a tourné, mais **sans réseau** |
| Job `player_profiles` | 2026-11-28 22:54 UTC | 6,3 h | 12 h | frais |

## 2. Le trou de novembre

| Indicateur | Valeur |
|---|---:|
| Rencontres dans `matches` | 3 443 |
| · avec score | 417 |
| · sans score | 3 026 |
| · futures (≥ 29/11) | 153 |
| · **passées sans score** | **2 873** |
| Matchs futurs jusqu'au | 2026-11-30 |
| Matchs futurs aujourd'hui | 144 |

Le calendrier importé couvre la fenêtre 2026-10-26 → 2026-11-30. Les résultats
s'arrêtent au 2026-11-01. Tout le mois de novembre est donc « calendrier sans
résultat » : les rencontres existent, les scores non.

Principaux ensembles concernés (libellés fournisseur, non canoniques) :

| Compétition | Fixtures passées sans score |
|---|---:|
| Championship anglais | 71 |
| League One anglaise | 58 |
| Brasileirão | 48 |
| Serie B | 47 |
| Eerste Divisie | 47 |
| MLS | 45 |
| LaLiga 2 | 41 |
| Serie A | 41 |
| J.League | 40 |
| FA Cup | 40 |
| Ligue des champions | 36 |
| Ligue Europa | 36 |

Les cinq grands championnats européens ne sont pas épargnés : 41 fixtures
Serie A, 36 Ligue des champions, 36 Ligue Europa, etc.

## 3. Conséquences directes

1. **Journal live non réglable.** Les 18 prédictions live (3 matchs) n'ont aucun
   résultat : `prediction_outcomes` live = 0. Le système ne peut pas mesurer sa
   performance réelle.
2. **Décisions sans cotes.** Les 7 instantanés exploitables datent de 30 jours et
   ne concernent aucun match futur. Tous les verdicts 3.0 sortent en `no_odds`.
3. **État des compétitions trompeur si affiché sans date.** La route
   `/api/v3/competitions/state` renvoie bien `last_result_at` et
   `days_since_last_result`, mais l'interface ne doit pas présenter ces données
   comme « actuelles ».
4. **Backtest non représentatif de la saison en cours.** Le dernier résultat est
   au 01/11 ; une mesure 3.0 aujourd'hui ignorerait tout novembre.
5. **Calendrier trop court.** 153 matchs futurs seulement, tous avant le
   30/11 : impossible de préparer les décisions de décembre.

## 4. Pourquoi

- `job_results` **ne fait aucun appel réseau** : il copie dans
  `historical_matches` les scores déjà présents dans `matches`. Si `matches` n'a
  pas de score, il ne peut rien consolider.
- Aucun job ne rafraîchit les résultats depuis un fournisseur.
- Aucun ordonnanceur n'est embarqué : les jobs sont lancés par CLI ou `POST`.
- La dernière synchronisation fournisseur (`football-data.org`) date du
  27/10/2026 et couvrait la fenêtre 13/10 → 10/11.
- Le calendrier a été importé avec un horizon de 30 jours le 01/11, puis n'a
  plus été étendu.

## 5. Ce qu'il faut faire en P2 (non exécuté dans cette phase)

1. Rafraîchir les résultats des compétitions couvertes via les fournisseurs
   **déjà branchés** et gratuits (openfootball, OpenLigaDB, football-data.org,
   ESPN), avec cache, quota et idempotence.
2. Étendre le calendrier au-delà du 30/11 (horizon 30–45 jours).
3. Régler les 18 prédictions live dès que les scores existent.
4. Recalculer les profils joueurs après consolidation.
5. Rejouer le backtest 3.0 et la calibration sur des données à jour.
6. Ne saisir des cotes qu'après avoir vérifié l'heure de capture ; la saisie
   manuelle Winamax doit être exposée avec un horodatage obligatoire.

## 6. Règle d'affichage

Aucune mention « en temps réel » ne doit apparaître. L'interface doit afficher,
pour chaque bloc :

- la date de dernière mise à jour ;
- l'âge ;
- la source ;
- l'état (`frais`, `périmé`, `absent`) ;
- le retard éventuel.

Le système ne doit pas calculer une valeur, une confiance ou une recommandation
à partir d'une donnée dont l'âge dépasse la limite de sa catégorie.

## 7. Limites de cette mesure

- L'âge est calculé au 29/11/2026 05:10 UTC ; il augmente avec le temps.
- Les libellés de compétitions proviennent de fournisseurs différents ; les
  compteurs par libellé ne sont pas des compteurs par famille canonique.
- La fraîcheur des stats FPL ne signifie pas que les matchs correspondants sont
  terminés : le flux peut contenir des rencontres à venir avec 0 minute.
