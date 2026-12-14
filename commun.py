"""Outils partagés : base de données, contrôle d'accès, images."""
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
        if "prof_id" not in session:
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
