"""Étape 2 : épreuves en ligne (code + QR, salle d'attente, timer, tiers-temps, résultats)."""
import json
import random
import secrets
import time
from itertools import groupby

import qrcode
import qrcode.image.svg
from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   session, url_for)
from markupsafe import Markup

from commun import a_moi, cle_fr, connecte, db

bp = Blueprint("epreuves", __name__)
GRACE = 10  # secondes acceptées après la fin du temps (réseau lent, envoi automatique)
MINUTES_MAX = 600


# ---------- Règles (sans base de données, testées à part) ----------
def noter(q, coches):
    """Points obtenus à une question. `coches` : indices des réponses cochées (ordre affiché à l'élève)."""
    justes = {i for i, c in enumerate(q["choix"]) if c["correct"]}
    coches = set(coches)
    if q["multiple"] and q["partiel"]:
        bons, faux = len(coches & justes), len(coches - justes)
        return round(max(0, (bons - faux) / len(justes)) * q["points"], 2)
    return q["points"] if coches == justes else 0


def limite(e, c):
    """Heure (timestamp) à laquelle la copie se ferme, ou None si l'épreuve n'est pas lancée."""
    if e["debut"] is None:
        return None
    fin = e["debut"] + e["duree"] + (e["duree_tt"] if c["tiers_temps"] else 0)
    return min(fin, e["fin"]) if e["fin"] else fin


def terminee(e):
    if e["fin"]:
        return True
    return e["debut"] is not None and time.time() > e["debut"] + e["duree"] + e["duree_tt"] + GRACE


def lire_reponses(form, contenu):
    reponses = {}
    for i, q in enumerate(contenu):
        coches = sorted({int(v) for v in form.getlist(f"q{i}") if v.isdigit() and int(v) < len(q["choix"])})
        if coches:
            reponses[str(i)] = coches if q["multiple"] else coches[:1]
    return reponses


def bilan(c):
    """Note, total et détail d'une copie."""
    contenu, reponses = json.loads(c["contenu"]), json.loads(c["reponses"])
    detail = [dict(q, coches=reponses.get(str(i), []), obtenu=noter(q, reponses.get(str(i), [])))
              for i, q in enumerate(contenu)]
    return {"note": round(sum(d["obtenu"] for d in detail), 2),
            "total": round(sum(d["points"] for d in detail), 2), "detail": detail,
            "repondues": len(reponses)}


def tirer(banque_id, nb):
    """Questions tirées au hasard dans la banque, réponses mélangées : une copie figée pour un élève."""
    qs = db().execute("SELECT * FROM questions WHERE banque_id = ?", (banque_id,)).fetchall()
    contenu = []
    for q in random.sample(qs, min(nb, len(qs))):
        choix = [{"texte": c["texte"], "correct": c["correct"]} for c in
                 db().execute("SELECT texte, correct FROM choix WHERE question_id = ?", (q["id"],))]
        random.shuffle(choix)
        contenu.append({"enonce": q["enonce"], "image": q["image"], "points": q["points"],
                        "multiple": q["multiple"], "partiel": q["partiel"], "choix": choix})
    return contenu


def entier(form, cle, mini, maxi):
    try:
        v = int(form.get(cle, ""))
    except ValueError:
        return None
    return v if mini <= v <= maxi else None


# ---------- Côté prof ----------
@bp.get("/epreuves")
@connecte
def liste():
    lignes = db().execute(
        "SELECT e.*, (SELECT COUNT(*) FROM copies c WHERE c.epreuve_id = e.id) AS n FROM epreuves e "
        "WHERE e.prof_id = ? ORDER BY e.cree DESC", (session["prof_id"],)).fetchall()
    return render_template("epreuves.html", epreuves=lignes, terminee=terminee)


@bp.route("/epreuves/nouvelle", methods=["GET", "POST"])
@connecte
def nouvelle():
    pid = session["prof_id"]
    banques = db().execute("SELECT b.*, COUNT(q.id) AS n FROM banques b JOIN questions q ON q.banque_id = b.id "
                           "WHERE b.prof_id = ? GROUP BY b.id ORDER BY b.nom COLLATE FR", (pid,)).fetchall()
    classes = db().execute("SELECT * FROM classes WHERE prof_id = ? ORDER BY nom COLLATE FR", (pid,)).fetchall()
    prof = db().execute("SELECT tt_defaut FROM profs WHERE id = ?", (pid,)).fetchone()
    if request.method == "POST":
        f = request.form
        banque = next((b for b in banques if str(b["id"]) == f.get("banque")), None)
        choisies = [c["id"] for c in classes if str(c["id"]) in f.getlist("classes")]
        nb = entier(f, "nb_questions", 1, banque["n"]) if banque else None
        duree = entier(f, "duree", 1, MINUTES_MAX)
        tt = f.get("tiers_temps") == "1"
        duree_tt = entier(f, "duree_tt", 1, MINUTES_MAX) if tt else 0
        titre = " ".join(f.get("titre", "").split())[:150]
        erreur = (not titre and "Donne un titre à l'épreuve."
                  or not banque and "Choisis une banque de questions."
                  or nb is None and f"Le nombre de questions doit être entre 1 et {banque['n']} (taille de la banque)."
                  or duree is None and f"La durée doit être entre 1 et {MINUTES_MAX} minutes."
                  or duree_tt is None and "Indique le temps supplémentaire du tiers-temps, en minutes."
                  or not choisies and "Choisis au moins une classe.")
        if erreur:
            flash(erreur)
        else:
            with db():
                if tt and f.get("tt_retenir") == "1":
                    db().execute("UPDATE profs SET tt_defaut = ? WHERE id = ?", (duree_tt, pid))
                while True:  # code à 6 chiffres, unique
                    code = f"{secrets.randbelow(10**6):06d}"
                    if not db().execute("SELECT 1 FROM epreuves WHERE code = ?", (code,)).fetchone():
                        break
                eid = db().execute(
                    "INSERT INTO epreuves (prof_id, banque_id, titre, nb_questions, duree, tiers_temps, duree_tt, "
                    "code, cree) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (pid, banque["id"], titre, nb, duree * 60, int(tt), duree_tt * 60, code, time.time())).lastrowid
                db().executemany("INSERT INTO epreuve_classes VALUES (?, ?)", [(eid, c) for c in choisies])
            return redirect(url_for("epreuves.epreuve", eid=eid))
    return render_template("epreuve_nouvelle.html", banques=banques, classes=classes,
                           tt_defaut=prof["tt_defaut"] or "")


def eleves_epreuve(eid):
    """Élèves des classes de l'épreuve, avec leur copie éventuelle, triés par classe puis nom."""
    lignes = db().execute(
        "SELECT e.id AS eleve_id, e.nom, e.prenom, e.numero, cl.nom AS classe, c.* FROM epreuve_classes ec "
        "JOIN classes cl ON cl.id = ec.classe_id JOIN eleves e ON e.classe_id = cl.id "
        "LEFT JOIN copies c ON c.eleve_id = e.id AND c.epreuve_id = ec.epreuve_id WHERE ec.epreuve_id = ?",
        (eid,)).fetchall()
    return sorted(lignes, key=lambda r: (cle_fr(r["classe"]), cle_fr(r["nom"]), cle_fr(r["prenom"])))


@bp.get("/epreuves/<int:eid>")
@connecte
def epreuve(eid):
    e = a_moi("epreuves", eid)
    lien = url_for("epreuves.eleve", code=e["code"], _external=True)
    svg = qrcode.make(lien, image_factory=qrcode.image.svg.SvgPathImage, box_size=10).to_string(encoding="unicode")
    return render_template("epreuve.html", e=e, lien=lien, qr=Markup(svg), terminee=terminee(e), **suivi_donnees(e))


def suivi_donnees(e):
    maintenant = time.time()
    lignes = []
    for r in eleves_epreuve(e["id"]):
        etat = "absent"
        if r["jeton"]:
            fin = limite(e, r)
            if r["rendue"]:
                etat = "rendue"
            elif fin and maintenant > fin:
                etat = "temps écoulé"
            elif fin:
                etat = "en cours"
            else:
                etat = "connecté"
        lignes.append({"r": r, "etat": etat,
                       "repondues": len(json.loads(r["reponses"])) if r["jeton"] else 0,
                       "nb": len(json.loads(r["contenu"])) if r["jeton"] else 0})
    return {"lignes": lignes, "presents": sum(1 for l in lignes if l["etat"] != "absent")}


@bp.get("/epreuves/<int:eid>/suivi")
@connecte
def suivi(eid):
    e = a_moi("epreuves", eid)
    return render_template("_suivi.html", e=e, terminee=terminee(e), **suivi_donnees(e))


@bp.post("/epreuves/<int:eid>/lancer")
@connecte
def lancer(eid):
    a_moi("epreuves", eid)
    with db():
        db().execute("UPDATE epreuves SET statut = 'en_cours', debut = ? WHERE id = ? AND debut IS NULL",
                     (time.time(), eid))
    return redirect(url_for("epreuves.epreuve", eid=eid))


@bp.post("/epreuves/<int:eid>/terminer")
@connecte
def terminer(eid):
    a_moi("epreuves", eid)
    with db():
        db().execute("UPDATE epreuves SET fin = ? WHERE id = ? AND debut IS NOT NULL AND fin IS NULL",
                     (time.time(), eid))
    flash("Épreuve terminée : les copies sont fermées.")
    return redirect(url_for("epreuves.resultats", eid=eid))


@bp.post("/epreuves/<int:eid>/supprimer")
@connecte
def supprimer(eid):
    a_moi("epreuves", eid)
    with db():
        db().execute("DELETE FROM epreuves WHERE id = ?", (eid,))
    flash("Épreuve supprimée.")
    return redirect(url_for("epreuves.liste"))


@bp.post("/copies/<int:cid>/debloquer")
@connecte
def debloquer(cid):
    c = db().execute("SELECT c.* FROM copies c JOIN epreuves e ON e.id = c.epreuve_id "
                     "WHERE c.id = ? AND e.prof_id = ?", (cid, session["prof_id"])).fetchone()
    if not c:
        abort(404)
    with db():
        db().execute("UPDATE copies SET reconnexion = 1 WHERE id = ?", (cid,))
    flash("L'élève peut se reconnecter en choisissant de nouveau son nom ; ses réponses sont gardées.")
    return redirect(url_for("epreuves.epreuve", eid=c["epreuve_id"]))


@bp.get("/epreuves/<int:eid>/resultats")
@connecte
def resultats(eid):
    e = a_moi("epreuves", eid)
    lignes = [{"r": r, "b": bilan(r) if r["jeton"] else None} for r in eleves_epreuve(eid)]
    groupes = [(cl, list(g)) for cl, g in groupby(lignes, key=lambda l: l["r"]["classe"])]
    return render_template("resultats.html", e=e, groupes=groupes, terminee=terminee(e))


# ---------- Côté élève (sans compte) ----------
@bp.get("/rejoindre")
def rejoindre():
    code = "".join(request.args.get("code", "").split())
    if code:
        return redirect(url_for("epreuves.eleve", code=code))
    return render_template("eleve_rejoindre.html", eleve=True)


def epreuve_par_code(code):
    e = db().execute("SELECT * FROM epreuves WHERE code = ?", (code,)).fetchone()
    if not e:
        flash("Ce code ne correspond à aucune épreuve. Vérifie-le.")
    return e


def ma_copie(e):
    jeton = session.get("copies", {}).get(e["code"])
    return jeton and db().execute("SELECT * FROM copies WHERE epreuve_id = ? AND jeton = ?",
                                  (e["id"], jeton)).fetchone()


@bp.route("/e/<code>", methods=["GET", "POST"])
def eleve(code):
    e = epreuve_par_code(code)
    if not e:
        return redirect(url_for("epreuves.rejoindre"))
    if ma_copie(e):
        return redirect(url_for("epreuves.copie", code=code))
    if terminee(e):
        return render_template("eleve_fin.html", eleve=True, e=e, message="Cette épreuve est terminée.")
    eleves = eleves_epreuve(e["id"])
    if request.method == "POST":
        r = next((r for r in eleves if str(r["eleve_id"]) == request.form.get("eleve")), None)
        if not r:
            flash("Choisis ton nom dans la liste.")
        elif r["jeton"] and not r["reconnexion"]:
            flash("Ce nom est déjà pris. Si c'est bien toi, demande au prof de t'autoriser à te reconnecter.")
        elif e["banque_id"] is None:
            flash("Les questions de cette épreuve ont été supprimées par le prof.")
        else:
            jeton = secrets.token_urlsafe(24)
            tt = int(bool(e["tiers_temps"]) and request.form.get("tiers_temps") == "1")
            with db():
                if r["jeton"]:  # reconnexion autorisée : on garde la copie et ses réponses
                    db().execute("UPDATE copies SET jeton = ?, reconnexion = 0 WHERE id = ?", (jeton, r["id"]))
                else:
                    db().execute("INSERT INTO copies (epreuve_id, eleve_id, jeton, tiers_temps, contenu) "
                                 "VALUES (?, ?, ?, ?, ?)", (e["id"], r["eleve_id"], jeton, tt,
                                                            json.dumps(tirer(e["banque_id"], e["nb_questions"]))))
            session["copies"] = {**session.get("copies", {}), code: jeton}
            return redirect(url_for("epreuves.copie", code=code))
    classes = {}
    for r in eleves:
        classes.setdefault(r["classe"], []).append(r)
    return render_template("eleve_nom.html", eleve=True, e=e, classes=classes)


@bp.get("/e/<code>/copie")
def copie(code):
    e = epreuve_par_code(code)
    c = e and ma_copie(e)
    if not c:
        return redirect(url_for("epreuves.eleve", code=code) if e else url_for("epreuves.rejoindre"))
    fin = limite(e, c)
    if fin is None:
        return render_template("eleve_attente.html", eleve=True, e=e)
    if c["rendue"] or time.time() > fin:
        return render_template("eleve_fin.html", eleve=True, e=e,
                               message="Ta copie est rendue. Tu peux fermer cette page.")
    contenu = json.loads(c["contenu"])
    return render_template("eleve_copie.html", eleve=True, e=e, c=c, questions=contenu,
                           reponses=json.loads(c["reponses"]), restant=int(fin - time.time()),
                           total=round(sum(q["points"] for q in contenu), 2))


def enregistrer(code, rendre):
    e = epreuve_par_code(code)
    c = e and ma_copie(e)
    if not c:
        abort(404)
    fin = limite(e, c)
    ouverte = fin is not None and not c["rendue"] and time.time() <= fin + GRACE
    if ouverte:
        reponses = lire_reponses(request.form, json.loads(c["contenu"]))
        with db():
            db().execute("UPDATE copies SET reponses = ? WHERE id = ?", (json.dumps(reponses), c["id"]))
            if rendre:
                db().execute("UPDATE copies SET rendue = ? WHERE id = ?", (time.time(), c["id"]))
    return ouverte


@bp.post("/e/<code>/enregistrer")
def enregistrer_auto(code):
    return ("", 204) if enregistrer(code, False) else ("Copie fermée", 409)


@bp.post("/e/<code>/rendre")
def rendre(code):
    enregistrer(code, True)
    return redirect(url_for("epreuves.copie", code=code))
