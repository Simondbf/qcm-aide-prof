"""Étape 2 : épreuves en ligne (code + QR, salle d'attente, timer, tiers-temps, pénalité de sortie, reprise, résultats)."""
import csv
import io
import json
import random
import secrets
import sqlite3
import time
from itertools import groupby

import qrcode
import qrcode.image.svg
from flask import (Blueprint, Response, abort, flash, redirect, render_template, request,
                   session, url_for)
from markupsafe import Markup
from werkzeug.datastructures import MultiDict

from commun import a_moi, cle_fr, connecte, db, intitule
from generateurs import tirer as tirer_generee

bp = Blueprint("epreuves", __name__)
GRACE = 10  # secondes acceptées après la fin du temps (réseau lent, envoi automatique)
MINUTES_MAX = 600
RETOUR_VALABLE = 10 * 60  # « Autoriser à revenir » expire : le code commun finit par être connu de la classe
ECHECS_IP_MAX, ECHECS_IP_DUREE = 300, 10 * 60  # large : toute une école sort par la même adresse IP (300 essais sur 10⁶ codes)
# shortcut: compteur en mémoire, un seul processus ; à doubler par limit_req dans nginx à la mise en ligne.
echecs_ip = {}


def bloque():
    n, depuis = echecs_ip.get(request.remote_addr, (0, 0))
    return n >= ECHECS_IP_MAX and time.time() - depuis < ECHECS_IP_DUREE


def noter_echec():
    n, depuis = echecs_ip.get(request.remote_addr, (0, 0))
    maintenant = time.time()
    if len(echecs_ip) > 10_000:  # mémoire bornée : on oublie les compteurs expirés
        for ip in [ip for ip, (_, d) in echecs_ip.items() if maintenant - d >= ECHECS_IP_DUREE]:
            del echecs_ip[ip]
    echecs_ip[request.remote_addr] = (n + 1, depuis) if maintenant - depuis < ECHECS_IP_DUREE else (1, maintenant)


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
    """Heure (timestamp) à laquelle la copie se ferme, ou None si elle n'a pas encore commencé.
    `fin_perso` (reprise ou rattrapage décidés par le prof) passe avant l'horaire commun."""
    if c["fin_perso"]:
        return c["fin_perso"]
    if e["debut"] is None or c["rattrapage"]:
        return None
    fin = e["debut"] + e["duree"] + (e["duree_tt"] if c["tiers_temps"] else 0)
    return min(fin, e["fin"]) if e["fin"] else fin


def fermee(e, c, maintenant=None):
    fin = limite(e, c)
    return bool(c["rendue"]) or (fin is not None and (maintenant or time.time()) > fin)


def terminee(e):
    if e["fin"]:
        return True
    return e["debut"] is not None and time.time() > e["debut"] + e["duree"] + e["duree_tt"] + GRACE


def lire_reponses(form, contenu):
    reponses = {}
    for i, q in enumerate(contenu):
        coches = sorted({int(v) for v in form.getlist(f"q{i}") if v.isascii() and v.isdigit() and int(v) < len(q["choix"])})
        if coches:
            reponses[str(i)] = coches if q["multiple"] else coches[:1]
    return reponses


def temps_dehors(e, c, maintenant=None):
    """Secondes passées hors de la page, sortie en cours comprise (bornée à la fin de la copie)."""
    total = c["temps_dehors"]
    if c["sortie"]:
        maintenant = maintenant or time.time()
        fin = min(x for x in (limite(e, c), c["rendue"], maintenant) if x)
        total += max(0, fin - c["sortie"])
    return total


def bilan(e, c):
    """Note (pénalité de sortie comprise), total et détail d'une copie."""
    contenu, reponses = json.loads(c["contenu"]), json.loads(c["reponses"])
    detail = [dict(q, coches=reponses.get(str(i), []), obtenu=noter(q, reponses.get(str(i), [])))
              for i, q in enumerate(contenu)]
    brute = round(sum(d["obtenu"] for d in detail), 2)
    dehors = temps_dehors(e, c)
    duree = e["duree"] + (e["duree_tt"] if c["tiers_temps"] else 0)
    # Toute sortie compte, même une notification : les élèves mettent l'appareil en « Ne pas déranger ».
    penalise = bool(e["penalite"]) and not c["penalite_annulee"] and dehors > 0
    # Perte proportionnelle au temps passé hors de la page, rapporté à la durée de l'épreuve.
    note = round(brute * max(0.0, 1 - dehors / duree), 2) if penalise else brute
    note = round(max(0.0, note - c["retrait"]), 2)
    return {"note": note, "brute": brute, "total": round(sum(d["points"] for d in detail), 2),
            "detail": detail, "repondues": len(reponses), "dehors": round(dehors), "penalise": penalise,
            "retrait": c["retrait"]}


def tirer(banque_id, nb):
    """Questions tirées au hasard dans la banque, réponses mélangées : une copie figée pour un élève."""
    qs = db().execute("SELECT * FROM questions WHERE banque_id = ?", (banque_id,)).fetchall()
    contenu = []
    for q in random.sample(qs, min(nb, len(qs))):
        if q["generateur"]:  # nouveaux nombres pour cet élève, figés dans sa copie comme le reste
            g = tirer_generee(q["generateur"])
            if g:
                contenu.append({"image": None, "points": q["points"], "multiple": 0, "partiel": 0, "maths": 1, **g})
            continue
        choix = [{"texte": c["texte"], "correct": c["correct"]} for c in
                 db().execute("SELECT texte, correct FROM choix WHERE question_id = ?", (q["id"],))]
        random.shuffle(choix)
        contenu.append({"enonce": q["enonce"], "image": q["image"], "points": q["points"],
                        "multiple": q["multiple"], "partiel": q["partiel"], "choix": choix})
    return contenu


def questions_dispo(e):
    if e["banque_id"] is None:
        return 0
    return db().execute("SELECT COUNT(*) FROM questions WHERE banque_id = ?", (e["banque_id"],)).fetchone()[0]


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
        "SELECT e.*, (SELECT COUNT(*) FROM copies c WHERE c.epreuve_id = e.id AND c.jeton != '') AS n "
        "FROM epreuves e WHERE e.prof_id = ? ORDER BY e.cree DESC", (session["prof_id"],)).fetchall()
    brouillons = []
    for b in db().execute("SELECT * FROM brouillons WHERE prof_id = ? ORDER BY maj DESC", (session["prof_id"],)):
        v = dict(json.loads(b["valeurs"]))
        brouillons.append({"id": b["id"], "maj": b["maj"],
                           "nom": " · ".join(x for x in (v.get("matiere"), v.get("titre")) if x) or "Épreuve sans titre"})
    return render_template("epreuves.html", epreuves=[e for e in lignes if not e["archivee"]],
                           archives=[e for e in lignes if e["archivee"]], terminee=terminee, brouillons=brouillons)


@bp.route("/epreuves/nouvelle", methods=["GET", "POST"])
@connecte
def nouvelle():
    pid = session["prof_id"]
    banques = db().execute("SELECT b.*, COUNT(q.id) AS n FROM banques b JOIN questions q ON q.banque_id = b.id "
                           "WHERE b.prof_id = ? GROUP BY b.id ORDER BY b.nom COLLATE FR", (pid,)).fetchall()
    classes = db().execute("SELECT c.*, COUNT(el.id) AS n FROM classes c LEFT JOIN eleves el ON el.classe_id = c.id "
                           "WHERE c.prof_id = ? GROUP BY c.id ORDER BY c.nom COLLATE FR", (pid,)).fetchall()
    prof = db().execute("SELECT tt_defaut, matieres, nb_defaut FROM profs WHERE id = ?", (pid,)).fetchone()
    matieres = prof["matieres"].split("\n") if prof["matieres"] else []
    brouillon = request.values.get("brouillon", "")
    brouillon = brouillon.isascii() and brouillon.isdigit() and len(brouillon) < 10 and db().execute("SELECT * FROM brouillons WHERE id = ? AND prof_id = ?",
                                                     (int(brouillon), pid)).fetchone()
    if request.method == "POST" and request.form.get("action") == "brouillon":
        # Brouillon : on garde les champs tels quels, sans rien vérifier.
        valeurs = json.dumps([(k, v[:200]) for k, v in request.form.items(multi=True) if k not in ("csrf", "action", "brouillon")][:200])
        with db():
            if brouillon:
                db().execute("UPDATE brouillons SET valeurs = ?, maj = ? WHERE id = ?", (valeurs, time.time(), brouillon["id"]))
            else:
                db().execute("INSERT INTO brouillons (prof_id, valeurs, maj) VALUES (?, ?, ?)", (pid, valeurs, time.time()))
        flash("Brouillon enregistré : tu le retrouves dans « Épreuves ».")
        return redirect(url_for("epreuves.liste"))
    if request.method == "POST":
        f = request.form
        banque = next((b for b in banques if str(b["id"]) == f.get("banque")), None)
        choisies = [c["id"] for c in classes if str(c["id"]) in f.getlist("classes")]
        vides = [c["nom"] for c in classes if c["id"] in choisies and not c["n"]]
        nb = entier(f, "nb_questions", 1, banque["n"]) if banque else None
        duree = entier(f, "duree", 1, MINUTES_MAX)
        tt = f.get("tiers_temps") == "1"
        duree_tt = entier(f, "duree_tt", 1, MINUTES_MAX) if tt else 0
        titre = " ".join(f.get("titre", "").split())[:150]
        matiere = f.get("matiere") if f.get("matiere") in matieres else None
        erreur = (not matiere and "Choisis la matière."
                  or not banque and "Choisis une banque de questions."
                  or nb is None and f"La banque choisie n'a que {banque['n']} question{'s' if banque['n'] > 1 else ''} : mets {banque['n']} au plus."
                  or duree is None and f"La durée doit être entre 1 et {MINUTES_MAX} minutes."
                  or duree_tt is None and "Indique le temps supplémentaire du tiers-temps, en minutes."
                  or not choisies and "Choisis au moins une classe."
                  or vides and f"La classe « {vides[0]} » n'a aucun élève : ajoute la liste d'abord.")
        if erreur:
            flash(erreur)
        else:
            with db():
                if tt and f.get("tt_retenir") == "1":
                    db().execute("UPDATE profs SET tt_defaut = ? WHERE id = ?", (duree_tt, pid))
                code = nouveau_code_epreuve()
                eid = db().execute(
                    "INSERT INTO epreuves (prof_id, banque_id, matiere, titre, nb_questions, duree, tiers_temps, duree_tt, "
                    "penalite, code, cree) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (pid, banque["id"], matiere, titre, nb, duree * 60, int(tt), duree_tt * 60,
                     int(f.get("penalite") == "1"), code, time.time())).lastrowid
                db().executemany("INSERT INTO epreuve_classes VALUES (?, ?)", [(eid, c) for c in choisies])
                if brouillon:
                    db().execute("DELETE FROM brouillons WHERE id = ?", (brouillon["id"],))
            return redirect(url_for("epreuves.epreuve", eid=eid))
    valeurs = None
    if request.method == "GET" and brouillon:
        valeurs = MultiDict(json.loads(brouillon["valeurs"]))
    elif request.method == "GET" and (d := request.args.get("depuis", "")).isascii() and d.isdigit() and len(d) < 10:
        # « Dupliquer » : formulaire pré-rempli avec les réglages d'une épreuve, que le prof ajuste (classes, durée…).
        e = a_moi("epreuves", int(request.args["depuis"]))
        classes_e = [str(r[0]) for r in db().execute("SELECT classe_id FROM epreuve_classes WHERE epreuve_id = ?", (e["id"],))]
        valeurs = MultiDict([("matiere", e["matiere"]), ("titre", e["titre"]), ("banque", str(e["banque_id"] or "")),
                             ("nb_questions", str(e["nb_questions"])), ("duree", str(e["duree"] // 60)),
                             ("duree_tt", str(e["duree_tt"] // 60 or "")), ("tiers_temps", "1" if e["tiers_temps"] else ""),
                             ("penalite", "1" if e["penalite"] else "")] + [("classes", c) for c in classes_e])
    return render_template("epreuve_nouvelle.html", banques=banques, classes=classes, matieres=matieres, valeurs=valeurs,
                           tt_defaut=prof["tt_defaut"] or "", nb_defaut=prof["nb_defaut"], brouillon=brouillon)


@bp.post("/brouillons/<int:bid>/supprimer")
@connecte
def supprimer_brouillon(bid):
    with db():
        db().execute("DELETE FROM brouillons WHERE id = ? AND prof_id = ?", (bid, session["prof_id"]))
    flash("Brouillon supprimé.")
    return redirect(url_for("epreuves.liste"))


def eleves_epreuve(eid):
    """Élèves des classes de l'épreuve, avec leur copie éventuelle, triés par classe puis nom."""
    lignes = db().execute(
        "SELECT e.id AS eleve_id, e.nom, e.prenom, e.numero, cl.nom AS classe, c.* FROM epreuve_classes ec "
        "JOIN classes cl ON cl.id = ec.classe_id JOIN eleves e ON e.classe_id = cl.id "
        "LEFT JOIN copies c ON c.eleve_id = e.id AND c.epreuve_id = ec.epreuve_id WHERE ec.epreuve_id = ?",
        (eid,)).fetchall()
    return sorted(lignes, key=lambda r: (cle_fr(r["classe"]), cle_fr(r["nom"]), cle_fr(r["prenom"])))


def etat_eleve(e, r, maintenant):
    if not r["id"]:
        return "absent" if terminee(e) else "pas encore entré"
    if not r["jeton"]:
        return "rattrapage ouvert"
    if fermee(e, r, maintenant):
        return "rendue" if r["rendue"] else "temps écoulé"
    if limite(e, r) is None:
        return "connecté"
    return "hors de la page" if r["sortie"] else "en cours"


def suivi_donnees(e):
    maintenant = time.time()
    lignes = []
    for r in eleves_epreuve(e["id"]):
        lignes.append({"r": r, "etat": etat_eleve(e, r, maintenant),
                       "repondues": len(json.loads(r["reponses"])) if r["id"] else 0,
                       "nb": len(json.loads(r["contenu"])) if r["id"] else 0,
                       "dehors": round(temps_dehors(e, r, maintenant)) if r["id"] else 0,
                       "b": bilan(e, r) if r["jeton"] and fermee(e, r, maintenant) else None,
                       # Autorisation de retour encore valable : jusqu'à quelle heure.
                       "retour_jusqu": r["reconnexion"] + RETOUR_VALABLE
                       if r["jeton"] and r["reconnexion"] and maintenant - r["reconnexion"] < RETOUR_VALABLE else None})
    return {"lignes": lignes, "presents": sum(1 for l in lignes if l["r"]["jeton"])}


@bp.get("/epreuves/<int:eid>")
@connecte
def epreuve(eid):
    e = a_moi("epreuves", eid)
    lien = url_for("epreuves.eleve", code=e["code"], _external=True)
    svg = qrcode.make(lien, image_factory=qrcode.image.svg.SvgPathImage, box_size=10).to_string(encoding="unicode")
    ouvertes = reprises_en_cours(eid)
    a_ouvrir = db().execute("SELECT COUNT(*) FROM copies WHERE epreuve_id = ? AND (reconnexion > ? OR (jeton = '' AND reconnexion > 0))",
                            (eid, time.time() - RETOUR_VALABLE)).fetchone()[0]
    fini = terminee(e)
    return render_template("epreuve.html", e=e, lien=lien, qr=Markup(svg), terminee=fini,
                           reprises_ouvertes=ouvertes, montrer_code=(e["ouverte"] or e["debut"]) and (not fini or a_ouvrir or ouvertes),
                           manque=not fini and questions_dispo(e) < e["nb_questions"], **suivi_donnees(e))


@bp.get("/epreuves/<int:eid>/suivi")
@connecte
def suivi(eid):
    e = a_moi("epreuves", eid)
    return render_template("_suivi.html", e=e, terminee=terminee(e), **suivi_donnees(e))


@bp.post("/epreuves/<int:eid>/lancer")
@connecte
def lancer(eid):
    e = a_moi("epreuves", eid)
    if not e["ouverte"]:  # deux temps : d'abord la salle d'attente, puis le chrono
        flash("Ouvre d'abord l'épreuve aux élèves, puis lance-la quand ils sont tous entrés.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    with db():
        db().execute("UPDATE epreuves SET statut = 'en_cours', debut = ? WHERE id = ? AND debut IS NULL",
                     (time.time(), eid))
    return redirect(url_for("epreuves.epreuve", eid=eid))


@bp.post("/epreuves/<int:eid>/ouvrir-aux-eleves")
@connecte
def ouvrir_salle(eid):
    """Jour J, 1er clic : le code et le QR deviennent valables, les élèves entrent en salle d'attente."""
    e = a_moi("epreuves", eid)
    if e["archivee"]:
        flash("Cette épreuve est archivée : sors-la des archives d'abord.")
    else:
        with db():
            db().execute("UPDATE epreuves SET ouverte = 1 WHERE id = ?", (eid,))
    return redirect(url_for("epreuves.epreuve", eid=eid))


@bp.post("/epreuves/<int:eid>/terminer")
@connecte
def terminer(eid):
    a_moi("epreuves", eid)
    maintenant = time.time()
    with db():
        db().execute("UPDATE epreuves SET fin = ? WHERE id = ? AND debut IS NOT NULL AND fin IS NULL",
                     (maintenant, eid))
        # « Terminer » ferme aussi les reprises en cours (pas les rattrapages pas encore commencés).
        db().execute("UPDATE copies SET fin_perso = ? WHERE epreuve_id = ? AND fin_perso > ?",
                     (maintenant, eid, maintenant))
    flash("Épreuve terminée : les copies sont fermées.")
    return redirect(url_for("epreuves.resultats", eid=eid))


@bp.post("/epreuves/<int:eid>/basculer/<champ>")
@connecte
def basculer(eid, champ):
    """Note visible par les élèves, corrigé ouvert : le prof allume ou éteint."""
    if champ not in ("note_visible", "corrige"):
        abort(404)
    a_moi("epreuves", eid)
    with db():
        db().execute(f"UPDATE epreuves SET {champ} = 1 - {champ} WHERE id = ?", (eid,))
    return redirect(url_for("epreuves.epreuve", eid=eid) + "#reglages-eleves")


@bp.post("/epreuves/<int:eid>/ouvrir")
@connecte
def ouvrir(eid):
    """Reprise (copie existante, réponses gardées) ou rattrapage (élève absent, le temps part à son arrivée)."""
    e = a_moi("epreuves", eid)
    minutes = entier(request.form, "minutes", 1, MINUTES_MAX)
    lignes = eleves_epreuve(eid)
    # « Tous » = tous ceux qui ont une copie ; un rattrapage d'absent se décide élève par élève.
    choisis = [r for r in lignes if (request.form.get("tous") == "1" and r["jeton"])
               or str(r["eleve_id"]) in request.form.getlist("eleves")]
    if not minutes or not choisis:
        flash(f"Coche au moins un élève et indique une durée entre 1 et {MINUTES_MAX} minutes.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    if e["debut"] is None:
        flash("Lance d'abord l'épreuve.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    if e["corrige"]:
        # Un élève a peut-être lu le corrigé : il pourrait changer ses réponses, ou le passer à un absent.
        flash("Ferme d'abord le corrigé : un élève pourrait s'en servir. Ne laisse pas reprendre ceux qui l'ont déjà vu.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    if any(not r["id"] for r in choisis) and questions_dispo(e) < e["nb_questions"]:
        flash(f"La banque n'a plus assez de questions (il en faut {e['nb_questions']}) : ajoutes-en pour ouvrir un rattrapage.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    with db():
        for r in choisis:
            if r["id"] and r["jeton"]:
                # Le nom n'est PAS libéré (sinon un camarade pourrait prendre la copie) : l'élève revient avec sa session,
                # ou avec le code de retour si le prof l'a autorisé (« Autoriser à revenir »).
                # sortie = NULL : la panne ne compte pas comme temps passé hors de la page.
                # Tiers-temps : même proportion de temps en plus ; jamais moins que le temps qui restait.
                duree = minutes * 60 * ((e["duree"] + e["duree_tt"]) / e["duree"] if r["tiers_temps"] else 1)
                fin = max(limite(e, r) or 0, time.time() + duree)
                db().execute("UPDATE copies SET rendue = NULL, fin_perso = ?, rattrapage = NULL, sortie = NULL "
                             "WHERE id = ?", (fin, r["id"]))
            elif r["id"]:
                db().execute("UPDATE copies SET rattrapage = ? WHERE id = ?", (minutes * 60, r["id"]))
            else:
                db().execute("INSERT INTO copies (epreuve_id, eleve_id, jeton, contenu, reconnexion, rattrapage) "
                             "VALUES (?, ?, '', ?, 1, ?)",
                             (eid, r["eleve_id"], json.dumps(tirer(e["banque_id"], e["nb_questions"])), minutes * 60))
    flash(f"Rouvert pour {len(choisis)} élève{'s' if len(choisis) > 1 else ''}, {minutes} min. Les réponses déjà données sont gardées.")
    return redirect(url_for("epreuves.epreuve", eid=eid))


def nouveau_code_epreuve():
    while True:  # code à 6 chiffres, unique
        code = f"{secrets.randbelow(10**6):06d}"
        if not db().execute("SELECT 1 FROM epreuves WHERE code = ?", (code,)).fetchone():
            return code


@bp.post("/epreuves/<int:eid>/nouveau-code")
@connecte
def nouveau_code(eid):
    """Code divulgué ou noms pris par quelqu'un d'autre avant le cours : nouveau code, et avant le lancement,
    on repart de zéro (aucune copie n'a encore de réponse)."""
    e = a_moi("epreuves", eid)
    if e["debut"] is not None:
        # Après le lancement, les élèves perdraient leur copie (elle est liée au code dans leur session).
        flash("L'épreuve est lancée : le code ne peut plus changer.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    with db():
        db().execute("UPDATE epreuves SET code = ? WHERE id = ?", (nouveau_code_epreuve(), eid))
        db().execute("DELETE FROM copies WHERE epreuve_id = ?", (eid,))
    flash("Nouveau code créé : l'ancien ne marche plus, les élèves déjà entrés doivent entrer à nouveau.")
    return redirect(url_for("epreuves.epreuve", eid=eid))


@bp.post("/epreuves/<int:eid>/archiver")
@connecte
def archiver(eid):
    """On n'efface pas une épreuve (notes, copies) : on la range dans les archives, d'où on peut la ressortir."""
    e = a_moi("epreuves", eid)
    if not e["archivee"] and ((e["debut"] and not terminee(e)) or reprises_en_cours(eid)):
        flash("Des élèves composent encore : attends la fin avant d'archiver l'épreuve.")
        return redirect(url_for("epreuves.epreuve", eid=eid))
    with db():
        if not e["archivee"]:
            # Plus personne n'entre : salle d'attente vidée (rien n'est encore répondu avant le lancement),
            # rattrapages pas commencés et autorisations de retour annulés.
            if not e["debut"]:
                db().execute("DELETE FROM copies WHERE epreuve_id = ?", (eid,))
            db().execute("DELETE FROM copies WHERE epreuve_id = ? AND jeton = ''", (eid,))
            db().execute("UPDATE copies SET reconnexion = 0 WHERE epreuve_id = ?", (eid,))
        db().execute("UPDATE epreuves SET archivee = 1 - archivee, ouverte = 0 WHERE id = ?", (eid,))
    flash("Épreuve sortie des archives." if e["archivee"] else
          "Épreuve archivée : tu la retrouves dans « Archives », en bas de la liste des épreuves.")
    return redirect(url_for("epreuves.liste"))


def reprises_en_cours(eid):
    return db().execute("SELECT COUNT(*) FROM copies WHERE epreuve_id = ? AND fin_perso > ?", (eid, time.time())).fetchone()[0]


def copie_du_prof(cid):
    c = db().execute("SELECT c.* FROM copies c JOIN epreuves e ON e.id = c.epreuve_id "
                     "WHERE c.id = ? AND e.prof_id = ?", (cid, session["prof_id"])).fetchone()
    if not c:
        abort(404)
    return c


@bp.post("/copies/<int:cid>/debloquer")
@connecte
def debloquer(cid):
    """L'élève peut revenir (autre appareil, onglet fermé) avec le code de retour, le même pour toute l'épreuve.
    Seuls les élèves autorisés peuvent s'en servir : un camarade qui le connaît ne peut pas prendre une autre copie."""
    c = copie_du_prof(cid)
    with db():
        db().execute("UPDATE epreuves SET code_retour = ? WHERE id = ? AND code_retour IS NULL",
                     (f"{secrets.randbelow(10**4):04d}", c["epreuve_id"]))
        db().execute("UPDATE copies SET reconnexion = ? WHERE id = ?", (time.time(), cid))
    return redirect(url_for("epreuves.epreuve", eid=c["epreuve_id"]))


def lire_points(texte):
    try:
        v = float(texte.strip().replace(",", "."))
    except ValueError:
        return None
    return v if 0 <= v <= 1000 else None


@bp.post("/copies/<int:cid>/retrait")
@connecte
def retirer(cid):
    """Points retirés à la main (triche…) ; « Mettre 0 » retire tout."""
    c = copie_du_prof(cid)
    if request.form.get("zero") == "1":
        retrait = round(sum(q["points"] for q in json.loads(c["contenu"])), 2)
    else:
        retrait = lire_points(request.form.get("retrait", "").strip() or "0")
    if retrait is None:
        flash("Points à retirer : un nombre positif, par exemple 2 ou 1,5.")
        return redirect(url_for("epreuves.resultats", eid=c["epreuve_id"]))
    else:
        with db():
            db().execute("UPDATE copies SET retrait = ? WHERE id = ?", (retrait, cid))
    return redirect(url_for("epreuves.resultats", eid=c["epreuve_id"], _anchor=f"eleve-{c['eleve_id']}"))


@bp.post("/copies/<int:cid>/penalite")
@connecte
def basculer_penalite(cid):
    c = copie_du_prof(cid)
    with db():
        db().execute("UPDATE copies SET penalite_annulee = 1 - penalite_annulee WHERE id = ?", (cid,))
    return redirect(url_for("epreuves.resultats", eid=c["epreuve_id"], _anchor=f"eleve-{c['eleve_id']}"))


@bp.get("/epreuves/<int:eid>/resultats")
@connecte
def resultats(eid):
    e = a_moi("epreuves", eid)
    maintenant = time.time()
    # Une copie n'apparaît qu'une fois rendue ou son temps écoulé.
    lignes = [{"r": r, "etat": etat_eleve(e, r, maintenant),
               "b": bilan(e, r) if r["jeton"] and fermee(e, r, maintenant) else None}
              for r in eleves_epreuve(eid)]
    groupes = [(cl, list(g)) for cl, g in groupby(lignes, key=lambda l: l["r"]["classe"])]
    return render_template("resultats.html", e=e, groupes=groupes, terminee=terminee(e))


@bp.get("/epreuves/<int:eid>/notes.csv")
@connecte
def exporter(eid):
    """Notes pour le logiciel de l'école : CSV point-virgule + virgule décimale, ouvrable tel quel dans Excel."""
    e = a_moi("epreuves", eid)
    maintenant = time.time()
    sortie = io.StringIO()
    w = csv.writer(sortie, delimiter=";")
    # Un nom commençant par = + - @ serait lu comme une formule par Excel.
    sur = lambda t: "'" + t if t[:1] in ("=", "+", "-", "@", "\t", "\r") else t
    w.writerow(["Classe", "Nom", "Prénom", "Numéro", "Note", "Total", "Sur 20", "Remarque"])
    nombre = lambda x: f"{x:g}".replace(".", ",")
    for r in eleves_epreuve(eid):
        b = bilan(e, r) if r["jeton"] and fermee(e, r, maintenant) else None
        if b:
            sur20 = nombre(round(b["note"] / b["total"] * 20, 1)) if b["total"] else ""
            w.writerow([sur(r["classe"]), sur(r["nom"]), sur(r["prenom"]), r["numero"], nombre(b["note"]),
                        nombre(b["total"]), sur20, ""])
        else:
            w.writerow([sur(r["classe"]), sur(r["nom"]), sur(r["prenom"]), r["numero"], "", "", "",
                        etat_eleve(e, r, maintenant)])
    # En-têtes HTTP en latin-1 : nom de fichier en ASCII seulement.
    nom = "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in intitule(e))[:60] or "notes"
    return Response("\ufeff" + sortie.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{nom}.csv"'})


# ---------- Côté élève (sans compte) ----------
@bp.get("/rejoindre")
def rejoindre():
    code = "".join(request.args.get("code", "").split())
    if code:
        return redirect(url_for("epreuves.eleve", code=code))
    return render_template("eleve_rejoindre.html", eleve=True)


def epreuve_par_code(code, humain=False):
    """humain : un code tapé par l'élève. Les appels automatiques (enregistrement, attente) ne comptent pas
    comme essais : sinon une épreuve supprimée bloquerait toute la classe (même adresse IP)."""
    if humain and bloque():
        abort(429, "Trop d'essais : attends 10 minutes.")
    e = db().execute("SELECT * FROM epreuves WHERE code = ?", (code,)).fetchone()
    if not e and humain:
        noter_echec()
        flash("Ce code ne correspond à aucune épreuve. Vérifie-le.")
    return e


def retour_valide(r):
    """Copie rouvrable : rattrapage pas commencé, ou « Autoriser à revenir » de moins de 10 minutes."""
    return bool(r["reconnexion"]) and (not r["jeton"] or time.time() - r["reconnexion"] < RETOUR_VALABLE)


def ma_copie(e):
    jeton = session.get("copies", {}).get(e["code"])
    return jeton and db().execute("SELECT * FROM copies WHERE epreuve_id = ? AND jeton = ?",
                                  (e["id"], jeton)).fetchone()


@bp.route("/e/<code>", methods=["GET", "POST"])
def eleve(code):
    e = epreuve_par_code(code, humain=True)
    if not e:
        return redirect(url_for("epreuves.rejoindre"))
    c = ma_copie(e)
    if c:  # un appareil par élève : il retrouve sa copie, ou sa page de fin (note, corrigé)
        return redirect(url_for("epreuves.copie", code=code))
    if e["archivee"]:
        return render_template("eleve_fin.html", eleve=True, e=e, message="Cette épreuve est terminée.")
    if not (e["ouverte"] or e["debut"]):
        flash("Le prof n'a pas encore ouvert cette épreuve. Attends son signal, puis réessaie.")
        return redirect(url_for("epreuves.rejoindre"))
    eleves = eleves_epreuve(e["id"])
    if terminee(e) and not any(retour_valide(r) for r in eleves):
        return render_template("eleve_fin.html", eleve=True, e=e, message="Cette épreuve est terminée.")
    if request.method == "POST":
        r = next((r for r in eleves if str(r["eleve_id"]) == request.form.get("eleve")), None)
        if not r:
            flash("Choisis ton nom dans la liste.")
        elif r["id"] and not retour_valide(r):
            flash("Ce nom est déjà pris. Si c'est bien toi, demande au prof de t'autoriser à revenir.")
        elif r["jeton"] and request.form.get("code_retour", "").strip() != e["code_retour"]:
            noter_echec()
            flash("Pour revenir dans ta copie, tape le code de retour donné par le prof.")
        elif not r["id"] and terminee(e):
            flash("Cette épreuve est terminée. Demande au prof de t'ouvrir un rattrapage.")
        elif not r["id"] and questions_dispo(e) < e["nb_questions"]:
            flash("Il manque des questions dans cette épreuve : préviens le prof.")
        elif (not r["id"] and e["debut"] and time.time() > e["debut"] + e["duree"]
              and not (e["tiers_temps"] and request.form.get("tiers_temps") == "1")):
            flash("Le temps de l'épreuve est écoulé. Demande au prof de t'ouvrir un rattrapage.")
        else:
            jeton = secrets.token_urlsafe(24)
            demande_tt = int(bool(e["tiers_temps"]) and request.form.get("tiers_temps") == "1")
            try:
              with db():
                if r["id"]:  # reconnexion autorisée ou rattrapage : on garde la copie et ses réponses
                    # Un élève qui revient garde son tiers-temps tel quel (il ne peut pas se l'ajouter).
                    tt = r["tiers_temps"] if r["jeton"] else (r["tiers_temps"] or demande_tt)
                    fin_perso = r["fin_perso"]
                    if r["rattrapage"] and not r["jeton"]:  # rattrapage : le temps part maintenant
                        fin_perso = time.time() + r["rattrapage"] + (e["duree_tt"] if tt else 0)
                    # sortie = NULL : le temps passé à changer d'appareil n'est pas du temps hors de la page.
                    db().execute("UPDATE copies SET jeton = ?, reconnexion = 0, tiers_temps = ?, fin_perso = ?, "
                                 "revenu = revenu + ?, sortie = NULL WHERE id = ?", (jeton, tt, fin_perso, int(bool(r["jeton"])), r["id"]))
                else:
                    db().execute("INSERT INTO copies (epreuve_id, eleve_id, jeton, tiers_temps, contenu) "
                                 "VALUES (?, ?, ?, ?, ?)", (e["id"], r["eleve_id"], jeton, demande_tt,
                                                            json.dumps(tirer(e["banque_id"], e["nb_questions"]))))
            except sqlite3.IntegrityError:  # deux tablettes ont choisi ce nom au même instant
                flash("Ce nom vient d'être pris. Si c'est bien toi, appelle le prof.")
                return redirect(url_for("epreuves.eleve", code=code))
            # 10 dernières épreuves seulement : le cookie déborderait (4 Ko) sur une tablette gardée toute l'année.
            copies = {k: v for k, v in session.get("copies", {}).items() if k != code}
            session["copies"] = dict(list(copies.items())[-9:]) | {code: jeton}
            return redirect(url_for("epreuves.copie", code=code))
    fini = terminee(e)
    classes = {}
    for r in eleves:
        r_libre = retour_valide(r) if (r["id"] or fini) else True
        classes.setdefault(r["classe"], []).append((r, r_libre))
    return render_template("eleve_nom.html", eleve=True, e=e, classes=classes)


@bp.get("/e/<code>/copie")
def copie(code):
    e = epreuve_par_code(code)
    c = e and ma_copie(e)
    if not c:
        return redirect(url_for("epreuves.eleve", code=code) if e else url_for("epreuves.rejoindre"))
    if fermee(e, c):
        # Pas de corrigé pendant la marge où la copie accepte encore des réponses.
        corrige = e["corrige"] and (c["rendue"] or time.time() > limite(e, c) + GRACE)
        return render_template("eleve_fin.html", eleve=True, e=e, b=bilan(e, c), corrige=corrige,
                               message="Ta copie est rendue.")
    fin = limite(e, c)
    el = db().execute("SELECT nom, prenom FROM eleves WHERE id = ?", (c["eleve_id"],)).fetchone()
    moi = f"{el['prenom']} {el['nom']}"
    if fin is None:
        return render_template("eleve_attente.html", eleve=True, e=e, c=c, moi=moi)
    contenu = json.loads(c["contenu"])
    return render_template("eleve_copie.html", eleve=True, e=e, c=c, questions=contenu,
                           reponses=json.loads(c["reponses"]), restant=int(fin - time.time()),
                           total=round(sum(q["points"] for q in contenu), 2), moi=moi,
                           dehors=round(temps_dehors(e, c)))


def copie_ouverte_ou_404(code):
    e = epreuve_par_code(code)
    c = e and ma_copie(e)
    if not c:
        abort(404)
    fin = limite(e, c)
    return e, c, fin is not None and not c["rendue"] and time.time() <= fin + GRACE


def enregistrer(code, rendre):
    e, c, ouverte = copie_ouverte_ou_404(code)
    if not ouverte:
        return False
    with db():
        db().execute("BEGIN IMMEDIATE")  # relue sous verrou : deux clics rapprochés ne s'écrasent plus
        c = db().execute("SELECT * FROM copies WHERE id = ?", (c["id"],)).fetchone()
        if request.form.get("sans_reponses") != "1":
            reponses = lire_reponses(request.form, json.loads(c["contenu"]))
            if "questions" in request.form:
                # Seulement les questions modifiées : un vieil onglet ne peut pas effacer les autres réponses.
                modifiees = {v for v in request.form.getlist("questions") if v.isascii() and v.isdigit()}
                anciennes = json.loads(c["reponses"])
                for i in modifiees:
                    anciennes.pop(i, None)
                reponses = anciennes | {i: v for i, v in reponses.items() if i in modifiees}
            db().execute("UPDATE copies SET reponses = ? WHERE id = ?", (json.dumps(reponses), c["id"]))
        if rendre:
            db().execute("UPDATE copies SET rendue = ? WHERE id = ?", (time.time(), c["id"]))
    return True


@bp.post("/e/<code>/enregistrer")
def enregistrer_auto(code):
    return ("", 204) if enregistrer(code, False) else ("Copie fermée", 409)


@bp.post("/e/<code>/rendre")
def rendre(code):
    enregistrer(code, True)
    return redirect(url_for("epreuves.copie", code=code))


@bp.get("/e/<code>/etat")
def etat(code):
    """Page d'attente : l'épreuve a-t-elle commencé pour cet élève ?"""
    e, c, ouverte = copie_ouverte_ou_404(code)
    return {"commencee": limite(e, c) is not None}


@bp.post("/e/<code>/sortie")
def sortie(code):
    """L'élève quitte la page (autre onglet, autre logiciel) : l'heure vient du serveur, pas du navigateur."""
    e, c, ouverte = copie_ouverte_ou_404(code)
    if ouverte and not c["sortie"]:
        with db():
            db().execute("UPDATE copies SET sortie = ? WHERE id = ? AND sortie IS NULL", (time.time(), c["id"]))
    return "", 204


@bp.post("/e/<code>/retour")
def retour(code):
    e, c, _ = copie_ouverte_ou_404(code)
    if c["sortie"]:
        absence = min(x for x in (limite(e, c), c["rendue"], time.time()) if x) - c["sortie"]
        with db():
            if absence < 1:  # page rechargée : la sortie et le retour se suivent, ce n'est pas une sortie
                db().execute("UPDATE copies SET sortie = NULL WHERE id = ? AND sortie = ?", (c["id"], c["sortie"]))
            else:  # « AND sortie = ? » : deux retours simultanés ne comptent l'absence qu'une fois
                db().execute("UPDATE copies SET temps_dehors = temps_dehors + ?, nb_sorties = nb_sorties + 1, sortie = NULL "
                             "WHERE id = ? AND sortie = ?", (absence, c["id"], c["sortie"]))
    return "", 204
