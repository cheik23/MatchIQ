# MatchIQ 3.0 — tests de régression (P0)

Date : 2026-11-29. Exécution réelle, sortie conservée.

## 1. Résultat

```text
505 passed, 1 warning in 14.35s
```

| Indicateur | Valeur |
|---|---:|
| Tests réussis | **505** |
| Tests échoués | **0** |
| Durée | 14,35 s |
| Avertissements | 1 (`starlette.testclient` : alias `anyio.abc.BlockingPortal` déprécié) |
| Compilation Python (`compileall`) | OK |

La suite 2.0 en comptait 481, puis 504 après l'incrément 3.0. Le test ajouté en
P0 porte à 505.

## 2. Test ajouté

`backend/tests/test_matchiq_v2_refresh.py`

- `test_legacy_null_ids_are_repaired_without_duplication` :
  - crée un résultat consolidé ;
  - force `id = NULL` pour reproduire l'état laissé par l'ancien code ;
  - vérifie que `backfill_history_ids` répare exactement une ligne ;
  - vérifie l'idempotence (deuxième appel : 0 réparation) ;
  - vérifie qu'un nouveau passage de `results` ne crée aucun doublon.

Le test existant `test_results_consolidation_is_idempotent_and_keeps_finished_only`
vérifie désormais que l'identifiant commence par `consolidated:`.

## 3. Ce que ces tests couvrent

- consolidation locale des résultats et idempotence ;
- réparation des identifiants NULL ;
- verrou d'exécution concurrent ;
- dry-run sans écriture ;
- fraîcheur et relance forcée ;
- job inconnu signalé sans crash ;
- moteur de décision 3.0 (22 tests) : devig, Kelly, seuils, verdicts, cotes,
  calibration, état des compétitions, règlement du backtest ;
- couches 2.0 : joueurs, équipes, fusion, journal live, actualisation.

## 4. Ce que ces tests ne couvrent pas

| Élément | Raison |
|---|---|
| Interface web | aucun test frontend automatisé dans cette phase |
| Routes HTTP réelles | les tests utilisent `TestClient`, pas un serveur externe |
| Fournisseurs externes | aucun appel réseau dans la suite |
| Réparation sur la base réelle | exécutée manuellement, sauvegarde + `integrity_check` |
| Script d'inventaire | pas de test dédié ; exécuté sur la base réelle, sortie JSON vérifiée |
| Backtest 3.0 | non rejoué en P0 |
| Calibration live | 0 prédiction live réglée |

## 5. Commandes

```bash
# suite complète
.venv/bin/python -m pytest backend/tests -q -p no:cacheprovider

# tests de la actualisation seulement
.venv/bin/python -m pytest backend/tests/test_matchiq_v2_refresh.py -q -p no:cacheprovider

# tests 3.0 seulement
.venv/bin/python -m pytest backend/tests/test_matchiq_v3_decision.py -q -p no:cacheprovider

# compilation
.venv/bin/python -m compileall -q backend/app/v3 scripts/matchiq_v3_inventory.py backend/app/v2/refresh.py
```

## 6. Limite d'interprétation

505 tests réussis ne prouvent pas que les prédictions sont bonnes, ni que
l'interface fonctionne, ni que les fournisseurs répondent. Ils prouvent que les
comportements testés n'ont pas régressé après la réparation des identifiants et
l'ajout de l'inventaire.
