# Limites finales — MatchIQ 3.2

## Données

- **1 673** rencontres passées restent sans résultat gratuit. Elles sont dans la file `no_result_found`, pas supprimées.
- **181** doublons de fixtures et **5** groupes avec conflit de score restent non tranchés.
- **7** correspondances fournisseur non résolues : 4 doublons FPL à score divergent, 2 rencontres futures, 1 fixture KickoffAPI absente.
- **20** liaisons joueur/match non résolues et **20** probables ; elles n'entrent pas dans les modèles.
- **2 660** joueurs n'ont pas d'identité canonique ; cela ne signifie pas que leurs statistiques sont mal liées, mais leur fusion d'identité reste partielle.

## Compositions

- **0** composition officielle ou probable, **0** XI, **0** remplaçant.
- L'API-Football a répondu `results: 0` pour les compositions des deux rencontres testées.
- **18** absences seulement (17 blessures, 1 suspension), sur 2 rencontres.
- Les absences sont stockées mais ne modifient pas encore les probabilités.
- Les clés `api-football:<id>` sans correspondance FPL ne sont pas fusionnées avec une identité canonique.

## Cotes

- **467** snapshots, mais seulement **5 rencontres** et **9 bookmakers**.
- La couverture multi-marchés existe sur ces 5 rencontres ; elle n'est pas générale.
- Aucune série historique de cotes : impossible de calculer une rentabilité rétrospective fiable.
- Une EV positive reste une **arithmétique conditionnelle**, pas une preuve de gain.
- La politique de fraîcheur est de 6 h pour le cache et 72 h pour la saisie manuelle ; au-delà, `stale_odds`.

## Modèle

- 2 354 matchs évalués, mais seulement **48** en mode individuel et **25** ajustements effectifs.
- Aucune supériorité du fusionné ne peut être conclue.
- Les marchés over/under et BTTS restent expérimentaux.
- Les seuils de valeur n'ont pas été abaissés.
- La calibration est globale ; elle ne garantit pas la calibration par compétition.

## Performance

- `decisions/upcoming` mesuré à **2,62 s** pour `limit=1`, **5,76 s** pour `limit=3`, **20,63 s** pour `limit=8` ; environ 2,1 s par match supplémentaire.
- L'historique est mutualisé, mais chaque match reconstruit encore son modèle.
- Aucun cache de prédiction par match n'a été ajouté : une répétition immédiate refait le calcul.

## Interface

- Test navigateur sur un seul Chromium headless.
- La charge utile du test est une capture réelle de l'API, pas un appel live pendant le test ; l'API live a été vérifiée séparément.
- Pas de framework de test frontend.
- Les compositions et absences ne sont pas encore affichées dans Betting Intelligence.

## Ordonnanceur

- Installé dans le cron local WSL, pas dans un service distant.
- Le computer doit rester allumé et WSL actif.
- Validation sur un passage réel, pas sur 24 h ou une semaine.
- Quota API-Football : 100 requêtes/jour, partagé entre cotes et disponibilités.

## Prédictions

- **18** prédictions live conservées, **0** réglée.
- Les rencontres ne sont pas officiellement terminées ; aucun règlement n'a été forcé.
- Les backtests (14 916 lignes) restent séparés des prédictions live (18 lignes).
- Aucune prédiction existante n'a été écrasée.

## Ce qui n'a pas été fait

- Aucun déploiement, commit, push ou migration distante.
- Aucune suppression de donnée historique.
- Aucune composition, cote ou blessure inventée.
- Aucune conclusion de rentabilité.
- Aucune promesse de supériorité du modèle fusionné.
