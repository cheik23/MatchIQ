# Validation de l'interface Betting Intelligence — MatchIQ 3.2

## Emplacement

- Onglet : `frontend/index.html`, bouton `data-page="betting"`.
- Page : `#page-betting`.
- Style : `frontend/matchiq-betting.css`.
- Logique : `frontend/matchiq-betting.js`.
- Test navigateur : `frontend/tests/betting-intelligence.browser.js`.
- Charge utile de test : `frontend/tests/decisions-sample.json` (8 décisions réelles capturées via l'API, utilisée pour rendre le test déterministe).

## Contenu affiché par rencontre

- Équipes, compétition, horaire.
- État des données et mode (`individual_collective`, `collective_only`, `insufficient_data`).
- Probabilités 1N2.
- Marchés, cotes, bookmakers.
- Probabilité sans marge, edge, EV.
- Calibration, incertitude, fraîcheur.
- Verdict et raison exacte.

Les rencontres déconseillées sont regroupées dans **« Rencontres déconseillées »** ; elles ne sont pas classées par probabilité brute.

## Verdicts couverts

`VALUE CANDIDATE`, `VALUE UNCONFIRMED`, `WATCH`, `NO VALUE`, `NO ODDS`, `STALE ODDS`, `AVOID`, `NO BET`.

Le libellé `value_candidate` est affiché comme **candidat**, jamais comme preuve de rentabilité. `decision.py` renvoie `value_candidate` pour un marché validé.

## Test navigateur

Commande :

```bash
node frontend/tests/betting-intelligence.browser.js
```

Résultat réel :

```json
{
  "status": "ok",
  "cards": 8,
  "verdicts": ["avoid", "no_odds", "watch", "value_candidate", "avoid", "avoid", "value_candidate", "avoid"],
  "avoid_rows": 4,
  "checks": ["VALUE CANDIDATE", "VALUE UNCONFIRMED", "WATCH", "NO VALUE", "NO ODDS", "AVOID", "NO BET"]
}
```

Le test intercepte uniquement `/api/v3/decisions/upcoming` avec la charge utile réelle capturée, afin d'éviter la latence du moteur pendant le test d'interface. L'intégration API réelle a été vérifiée séparément : `GET /api/v3/decisions/upcoming?limit=8` → **200**, 8 décisions, dont Everton `value_candidate` et 4 `avoid`.

## Limites

- Pas de framework de test frontend : le test est un script Playwright autonome.
- Le rendu n'a pas été validé sur tous les navigateurs ; un seul Chromium headless a été utilisé.
- Les compositions et absences ne sont pas encore représentées dans cette page ; elles existent en base.
