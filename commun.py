"""Outils partagés : base de données, contrôle d'accès, images."""
import hashlib
import time
import re
import sqlite3
import unicodedata
from functools import wraps

from flask import abort, current_app, g, redirect, session, url_for


def db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATA"] / "qcm.db")
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.create_collation("FR", comparer_fr)
    return g.db


def cle_fr(texte):
    """Clé de tri : accents ignorés, majuscules ignorées, nombres dans l'ordre naturel (9A avant 10A)."""
    sans = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode().casefold()
    return [(0, int(m), "") if m.isdigit() else (1, 0, m) for m in re.findall(r"\d+|\D+", sans)]


def comparer_fr(a, b):
    ka, kb = cle_fr(a), cle_fr(b)
    return (ka > kb) - (ka < kb)


def connecte(vue):
    @wraps(vue)
    def f(*a, **k):
        p = "prof_id" in session and db().execute("SELECT mdp FROM profs WHERE id = ?", (session["prof_id"],)).fetchone()
        # Mot de passe changé ailleurs (ou compte supprimé) : la session de cet appareil ne vaut plus.
        if not p or session.get("mdp") != empreinte_mdp(p["mdp"]):
            session.clear()
            return redirect(url_for("connexion"))
        return vue(*a, **k)
    return f


def a_moi(table, id_):
    """Ligne de `table` (nom écrit en dur, jamais venu de l'utilisateur) appartenant au prof connecté, sinon 404."""
    ligne = db().execute(f"SELECT * FROM {table} WHERE id = ? AND prof_id = ?",
                         (id_, session["prof_id"])).fetchone()
    if not ligne:
        abort(404)
    return ligne


def question_a_moi(qid):
    q = db().execute("SELECT q.* FROM questions q JOIN banques b ON b.id = q.banque_id "
                     "WHERE q.id = ? AND b.prof_id = ?", (qid, session["prof_id"])).fetchone()
    if not q:
        abort(404)
    return q


def effacer_images(noms):
    """Efface du disque les images qui ne servent plus ni à une question ni à une copie d'élève."""
    for nom in filter(None, set(noms)):
        sert = db().execute("SELECT 1 FROM questions WHERE image = ? UNION ALL "
                            "SELECT 1 FROM copies WHERE contenu LIKE ? LIMIT 1", (nom, f'%"{nom}"%')).fetchone()
        if not sert:
            (current_app.config["DATA"] / "images" / nom).unlink(missing_ok=True)


def intitule(e):
    """Ce que voient les élèves : « Matière · Thème », ou la date si les deux manquent."""
    texte = " · ".join(x for x in (e["matiere"], e["titre"]) if x)
    return texte or "Épreuve du " + time.strftime("%d/%m/%Y", time.localtime(e["cree"]))


def empreinte_mdp(mdp_hash):
    """Petite empreinte du hash du mot de passe, gardée en session : changer le mot de passe invalide les autres sessions."""
    return hashlib.sha256(mdp_hash.encode()).hexdigest()[:16]


# Épreuve où des élèves composent (horaire commun, ou reprise / rattrapage en cours) : rien ne doit effacer leurs copies.
EN_COURS = ("((e.debut IS NOT NULL AND e.fin IS NULL AND :t < e.debut + e.duree + e.duree_tt + 60) "
            "OR EXISTS (SELECT 1 FROM copies c WHERE c.epreuve_id = e.id AND c.fin_perso > :t))")


def renumeroter(c, cid):
    """Numéros 1, 2, 3… dans l'ordre alphabétique de la classe (nom puis prénom). À appeler dans une transaction."""
    ids = [r[0] for r in c.execute("SELECT id FROM eleves WHERE classe_id = ? ORDER BY nom COLLATE FR, prenom COLLATE FR, id",
                                   (cid,)).fetchall()]
    c.execute("UPDATE eleves SET numero = -id WHERE classe_id = ?", (cid,))  # d'abord hors de 1..N : pas de doublon en route
    c.executemany("UPDATE eleves SET numero = ? WHERE id = ?", [(n, i) for n, i in enumerate(ids, 1)])
