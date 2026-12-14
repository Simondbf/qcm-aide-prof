# QCM aide prof

Site pour aider les profs à faire passer et corriger des QCM :

- **en ligne** : code + QR code, chaque élève a ses questions et ses réponses dans un ordre différent, minuteur, tiers-temps, résultats triés par classe ;
- **sur papier** (en cours) : copies PDF, scan, correction automatique.

## Lancer

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt pytest
.venv\Scripts\python app.py        # http://localhost:5000
.venv\Scripts\python -m pytest -q  # tests
```

Variables d'environnement : `QCM_DATA` (dossier des données), `QCM_HTTPS=1` en ligne,
`BREVO_CLE` / `BREVO_EXPEDITEUR` pour les e-mails (sans clé, ils s'affichent dans la console).
