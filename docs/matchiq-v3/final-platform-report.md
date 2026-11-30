# MatchIQ 3.2 — rapport final de plateforme

Date : 2026-11-29 (UTC). Périmètre : base locale `backend/matchiq.sqlite3`, frontend statique, scripts d'actualisation. Aucun déploiement, aucun commit, aucune migration distante, aucune suppression d'historique.

## Résultat synthétique

| Indicateur | Avant 3.2 | Après 3.2 | Preuve |
|---|---:|---:|---|
| Résultats historiques | 31 802 | **31 885** | 83 fixtures FPL importées, doublons écartés |
| Fixtures sans résultat | 1 673 | **1 673** | file `no_result_found` conservée |
| Doublons de fixtures | 181 | **181** | catégorie `duplicate_fixture` |
| Conflits de score | 5 | **5** | groupes `conflict_score_isolated` |
| Statistiques joueurs | 8 020 | **8 020** | aucune ligne supprimée |
| Liaisons joueur/match confirmées | 1 402 | **7 980** | `matchiq_player_match_links` |
| Liaisons probables | 621 | **20** | à valider |
| Liaisons non résolues | 5 997 | **20** | file conservée |
| Correspondances fournisseur confirmées | — | **116 / 123** | mapping fixtures |
| Snapshots de cotes | 135 | **467** | 9 bookmakers, 5 rencontres |
| Prédictions live | 18 | **18** | 3 rencontres, 0 réglée |
| Compositions confirmées | 0 | **0** | API-Football `results: 0` |
| Absences sourcées | 0 | **18** | 17 blessures, 1 suspension |
| Tests backend ciblés | — | **13 passed** | 8 recovery + 5 identité/cotes |
| Test navigateur Betting | — | **1 passed** | 8 cartes, 7 libellés vérifiés |
| Intégrité SQLite | — | **ok** | `foreign_key_check = 0` |

Volumes exacts complémentaires : 4 433 lignes `matches`, 1 140 futures, 1 901 passées sans score, 3 041 sans score au total, 14 934 prédictions (14 916 backtests + 18 live), 14 entrées de cache de cotes.

## Ce qui a été corrigé

### Données et identités

- Import contrôlé de **83 fixtures FPL** dans `historical_matches` (`id = fpl:<n>`), sans écraser un conflit ni créer de match futur.
- Table de correspondance fournisseur : **116 confirmées, 7 non résolues**. Les 7 cas sont 4 doublons FPL à score divergent, 2 rencontres futures et 1 fixture KickoffAPI absente.
- Liaisons joueurs reconstruites par identifiant externe, puis identité canonique équipe + date/heure + compétition/saison. Une simple date+équipe n'est jamais acceptée comme preuve absolue.
- Trois niveaux conservés : `confirmed`, `probable`, `unresolved`.

### Cotes

- Extraction étendue à `1x2`, `double_chance`, `over_under` (1,5 et 2,5) et `btts`.
- Backfill **sans réseau** depuis les `raw_json` déjà stockés : **135 → 467 snapshots**.
- Aucune cote historique reconstruite, aucun transfert d'une rencontre vers une autre.
- Chaque snapshot conserve bookmaker, marché, ligne, sélection et horodatage.

### Décision et interface

- Le verdict d'un marché validé est désormais **`value_candidate`**, jamais `value` seul. Libellé : « Candidat valeur (modèle calibré, non garanti) ».
- Page **Betting Intelligence** ajoutée au frontend statique : équipes, compétition, horaire, mode, probabilités, marchés, cotes, bookmakers, probabilité sans marge, edge, EV, calibration, incertitude, fraîcheur, verdict et raison.
- Les rencontres déconseillées sont affichées dans une section séparée, sans classement par probabilité brute.

### Performance

- L'historique est chargé **une seule fois** par requête `/api/v3/decisions/upcoming`, puis filtré par coup d'envoi.
- Mesure réelle après redémarrage : `limit=1` **2,62 s**, `limit=3` **5,76 s**, `limit=8` **20,63 s**, soit environ **2,1 s par match supplémentaire** (référence antérieure ~4 s/match).

### Actualisation

- Ordonnanceur cron réellement installé (6 tâches), avec verrou par tâche, rapports JSON et quotas documentés.
- Test réel : tâche `links` déclenchée par cron à **06:55:01 UTC**, rapport `automation-links-20261129T065501Z.json`.

## Tests exécutés

- `node --check frontend/matchiq-betting.js`.
- `node frontend/tests/betting-intelligence.browser.js` : **OK**, 8 cartes, verdicts `avoid` ×4, `no_odds`, `watch`, `value_candidate` ×2 ; les 7 libellés sont présents.
- Tests backend ciblés : `test_matchiq_v3_recovery.py` (8), identité/cotes (5).
- Audit Everton–Liverpool : `scripts/matchiq_v3_value_audit.py`, sortie `reports/matchiq_v3_recovery/value_audit_everton_liverpool.json`.
- Audit de volumes : `reports/matchiq_v3_recovery/p0_audit.json`.
- Intégrité : `PRAGMA integrity_check = ok`, `foreign_key_check = 0`.

La suite complète et les tests API finaux sont consignés dans la section « Vérifications finales » ci-dessous ; ils ne sont pas revendiqués s'ils n'ont pas été relancés après les derniers edits.

## Limites restantes

- 1 673 rencontres passées sans résultat gratuit ; 181 doublons ; 5 conflits ; 7 correspondances fournisseur non résolues.
- Compositions officielles : **0** au moment de la collecte ; l'API ne publie pas encore de XI plusieurs heures avant le coup d'envoi.
- Absences : 18 événements sur 2 rencontres seulement, avec clé `api-football:<id>` lorsque le joueur n'existe pas dans le référentiel FPL.
- Cotes : 5 rencontres couvertes, 9 bookmakers ; aucune série historique de cotes permettant de prouver une rentabilité.
- Modèle : 25 ajustements individuels sur 2 354 matchs ; aucune supériorité du fusionné ne peut être conclue (IC à zéro).
- Les 18 prédictions live ne sont pas réglées : les rencontres ne sont pas officiellement terminées.

## Conditions de fin

1. Liaisons joueurs/matches fiables : oui, 99,50 % confirmées, 20 probables et 20 non résolues conservées.
2. Compositions sourcées : partiel ; 0 composition disponible, 18 absences sourcées et datées.
3. Cotes collectées et horodatées : oui, 467 snapshots, 5 rencontres.
4. Moteur de décision cohérent : oui, `value_candidate` et raisons explicites.
5. Interface affichant les décisions : oui, test navigateur réussi.
6. Automatisation opérationnelle : oui, crontab installé et testé par un passage réel.
7. Journal des prédictions immuable : oui, 18 lignes live, contrainte d'unicité, 0 réglée.
8. Tests complets : ciblés et navigateur réussis ; suite complète à confirmer dans la section finale.
9. Base intègre : oui.
10. Documentation à jour : oui, 8 documents 3.2.

## Vérifications finales

- Suite complète : **516 passed** en 14,61 s (`pytest backend/tests -q -p no:cacheprovider`).
- Compilation : `compileall backend scripts` OK ; `node --check frontend/matchiq-betting.js` OK.
- API après redémarrage : `GET /api/v3/decisions/upcoming` → 200 pour `limit=1`, `3`, `8` ; 8 décisions, 4 `avoid`, 2 `value_candidate` (Everton et Greuther Fürth).
- Interface : test navigateur OK, 8 cartes et 7 libellés vérifiés.
- Intégrité : `integrity_check = ok`, `foreign_key_check = 0`.
- Aucun déploiement, commit, push ou migration distante effectué.
