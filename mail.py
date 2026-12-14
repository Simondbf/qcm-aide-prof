"""Envoi d'e-mails par l'API Brevo (variables BREVO_CLE et BREVO_EXPEDITEUR)."""
import json
import os
import urllib.request


def envoyer(destinataire, sujet, texte):
    """Envoie un e-mail texte. Sans clé Brevo (sur le PC), l'affiche dans la console."""
    cle = os.environ.get("BREVO_CLE")
    if not cle:
        print(f"--- E-mail (non envoyé, pas de BREVO_CLE) à {destinataire} : {sujet}\n{texte}\n---", flush=True)
        return
    corps = {
        "sender": {"name": os.environ.get("BREVO_NOM", "QCM profs"), "email": os.environ["BREVO_EXPEDITEUR"]},
        "to": [{"email": destinataire}],
        "subject": sujet,
        "textContent": texte,
    }
    requete = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email", data=json.dumps(corps).encode(), method="POST",
        headers={"api-key": cle, "content-type": "application/json", "accept": "application/json"})
    with urllib.request.urlopen(requete, timeout=10) as r:
        r.read()
