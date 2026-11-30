"""MatchIQ 3.0 — couche de décision.

Modules :
- `model_inputs` : produit les probabilités du modèle pour un match (réutilise
  le moteur unifié 2.0 sans le dupliquer) ;
- `decision` : confronte ces probabilités aux cotes réelles, retire la marge,
  calcule l'espérance et rend un verdict explicite (valeur, pas de valeur,
  abstention) avec ses raisons ;
- `learning` : calibre les probabilités hors échantillon (Platt) et n'enregistre
  un modèle que s'il améliore réellement le score ;
- `competition_state` : situation actuelle de chaque compétition (saison en
  cours, volume, couverture, prochaines rencontres).
"""
__all__ = ["model_inputs", "decision", "learning", "competition_state"]
