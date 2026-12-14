"""Site QCM pour profs — étape 1 : comptes, classes, banques de questions."""
import base64
import hashlib
import re
import os
import secrets
import sqlite3
import time
import unicodedata
import uuid
from pathlib import Path

from datetime import timedelta
from urllib.parse import quote

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request,
                   send_from_directory, session, url_for)
from markupsafe import Markup
from werkzeug.datastructures import MultiDict
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import mail
from commun import a_moi, connecte, db, effacer_images, empreinte_mdp, intitule, question_a_moi

DATA = Path(os.environ.get("QCM_DATA", Path(__file__).parent / "data"))
IMAGES = DATA / "images"
# Signatures des formats d'image acceptés (on ne se fie pas à l'extension envoyée).
SIGNATURES = {b"\x89PNG": "png", b"\xff\xd8\xff": "jpg", b"GIF8": "gif", b"RIFF": "webp"}

# Appliqué avant l'affichage (pas de flash blanc en mode sombre forcé) : seul script en ligne, autorisé par son empreinte.
SCRIPT_THEME = ('try{document.querySelector(\'meta[name="color-scheme"]\').content='
                'localStorage.getItem("theme")||"light dark"}catch(e){}')
SCRIPT_THEME_HASH = "sha256-" + base64.b64encode(hashlib.sha256(SCRIPT_THEME.encode()).digest()).decode()

AJOUTS = [("epreuves", "note_visible", "INTEGER NOT NULL DEFAULT 1"),
          ("epreuves", "corrige", "INTEGER NOT NULL DEFAULT 0"),
          ("epreuves", "matiere", "TEXT NOT NULL DEFAULT ''"),
          ("profs", "matieres", "TEXT NOT NULL DEFAULT ''"),
          ("profs", "nb_defaut", "INTEGER NOT NULL DEFAULT 20")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS profs (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, nom TEXT NOT NULL,
  mdp TEXT NOT NULL, prochain_numero INTEGER NOT NULL DEFAULT 1,
  tt_defaut INTEGER NOT NULL DEFAULT 0,
  matieres TEXT NOT NULL DEFAULT '', -- une par ligne, choisie à chaque épreuve
  nb_defaut INTEGER NOT NULL DEFAULT 20); -- nombre de questions par élève proposé à chaque nouvelle épreuve
CREATE TABLE IF NOT EXISTS brouillons ( -- épreuve pas encore complète : les champs du formulaire, tels quels
  id INTEGER PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
  valeurs TEXT NOT NULL, maj REAL NOT NULL);
CREATE TABLE IF NOT EXISTS classes (
  id INTEGER PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
  nom TEXT NOT NULL, UNIQUE (prof_id, nom));
CREATE TABLE IF NOT EXISTS eleves (
  id INTEGER PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
  classe_id INTEGER NOT NULL REFERENCES classes ON DELETE CASCADE,
  nom TEXT NOT NULL, prenom TEXT NOT NULL, numero INTEGER NOT NULL,
  UNIQUE (prof_id, numero));
CREATE TABLE IF NOT EXISTS banques (
  id INTEGER PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
  nom TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY, banque_id INTEGER NOT NULL REFERENCES banques ON DELETE CASCADE,
  enonce TEXT NOT NULL, image TEXT, points REAL NOT NULL DEFAULT 1,
  multiple INTEGER NOT NULL DEFAULT 0, partiel INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS choix (
  id INTEGER PRIMARY KEY, question_id INTEGER NOT NULL REFERENCES questions ON DELETE CASCADE,
  texte TEXT NOT NULL, correct INTEGER NOT NULL DEFAULT 0, ordre INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reinitialisations (
  hash TEXT PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
  expire REAL NOT NULL);
CREATE TABLE IF NOT EXISTS epreuves (
  id INTEGER PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
  banque_id INTEGER REFERENCES banques ON DELETE SET NULL, titre TEXT NOT NULL,
  nb_questions INTEGER NOT NULL, duree INTEGER NOT NULL, tiers_temps INTEGER NOT NULL DEFAULT 0,
  duree_tt INTEGER NOT NULL DEFAULT 0, penalite INTEGER NOT NULL DEFAULT 1, code TEXT UNIQUE NOT NULL,
  statut TEXT NOT NULL DEFAULT 'attente', debut REAL, fin REAL, cree REAL NOT NULL,
  code_retour TEXT, -- code à 4 chiffres, le même pour tous les élèves autorisés à revenir
  note_visible INTEGER NOT NULL DEFAULT 1, corrige INTEGER NOT NULL DEFAULT 0,
  matiere TEXT NOT NULL DEFAULT ''); -- titre = thème ou chapitre, facultatif
CREATE TABLE IF NOT EXISTS epreuve_classes (
  epreuve_id INTEGER NOT NULL REFERENCES epreuves ON DELETE CASCADE,
  classe_id INTEGER NOT NULL REFERENCES classes ON DELETE CASCADE, PRIMARY KEY (epreuve_id, classe_id));
CREATE TABLE IF NOT EXISTS copies (
  id INTEGER PRIMARY KEY, epreuve_id INTEGER NOT NULL REFERENCES epreuves ON DELETE CASCADE,
  eleve_id INTEGER NOT NULL REFERENCES eleves ON DELETE CASCADE, jeton TEXT NOT NULL,
  tiers_temps INTEGER NOT NULL DEFAULT 0, contenu TEXT NOT NULL, reponses TEXT NOT NULL DEFAULT '{}',
  rendue REAL, reconnexion INTEGER NOT NULL DEFAULT 0,
  sortie REAL, temps_dehors REAL NOT NULL DEFAULT 0, nb_sorties INTEGER NOT NULL DEFAULT 0,
  penalite_annulee INTEGER NOT NULL DEFAULT 0,
  retrait REAL NOT NULL DEFAULT 0, -- points retirés à la main par le prof (triche…)
  revenu INTEGER NOT NULL DEFAULT 0, -- nombre de retours avec le code de retour
  fin_perso REAL, rattrapage INTEGER, -- reprise / rattrapage décidés par le prof
  UNIQUE (epreuve_id, eleve_id));
"""
FAUX_HASH = generate_password_hash(secrets.token_hex(8))
MAX_CHOIX = 4

# Consigne à copier dans une IA (page d'import) : [SUJET], [NOMBRE] et [NIVEAU] sont remplis par la page.
CONSIGNE_IA = """Écris [NOMBRE] questions de QCM sur [SUJET], niveau [NIVEAU], en français.

Donne ta réponse dans UN SEUL bloc de code (entre ```), sans aucun texte avant ou après : je dois pouvoir la copier telle quelle.

Format exact à respecter :

## Énoncé de la première question
- [x] bonne réponse
- [ ] mauvaise réponse
- [ ] mauvaise réponse
- [ ] mauvaise réponse

## Énoncé de la deuxième question {2 pts}
- [ ] mauvaise réponse
- [x] bonne réponse
- [ ] mauvaise réponse

Règles :
- chaque question commence par "## " suivi de l'énoncé, sur une seule ligne, sans numéro ;
- puis une réponse par ligne : "- [x] " pour une bonne réponse, "- [ ] " pour une mauvaise, et rien d'autre sur la ligne (pas de lettre A, B, C, pas d'explication, pas d'émoji) ;
- 2 à 4 réponses par question, jamais plus de 4, toutes différentes ; une seule bonne réponse en général, pas toujours à la même place ;
- les réponses seront mélangées : pas de « toutes les réponses », « aucune de ces réponses » ni « A et B » ;
- aucune mise en forme : pas de gras, pas d'italique, pas de formule LaTeX ni de $ ; écris les fractions et puissances en texte simple (3/4, x², √2) ;
- une ligne vide entre deux questions ; pas de corrigé ni d'explication à la fin ;
- options facultatives, toutes dans UNE seule paire d'accolades à la fin de l'énoncé, séparées par des virgules : "{2 pts}" pour une question plus difficile, "{plusieurs}" s'il y a plusieurs bonnes réponses, ou les deux : "{2 pts, plusieurs}"."""
ECHECS_MAX, ECHECS_DUREE = 10, 15 * 60  # connexion bloquée 15 min après 10 échecs pour un même email


def lire_matieres(texte):
    """« Maths, Physique » -> ["Maths", "Physique"] (sans doublon, 10 au plus)."""
    vues = {}
    for m in re.split(r"[,;\n]", texte or ""):
        m = " ".join(m.split())[:60]
        if m and m.casefold() not in vues:
            vues[m.casefold()] = m
    return list(vues.values())[:10]


def creer_app(data=DATA):
    app = Flask(__name__)
    # Derrière nginx : les liens des e-mails doivent porter https et le vrai nom du site.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    data = Path(data)
    (data / "images").mkdir(parents=True, exist_ok=True)
    cle = data / "secret_key"
    if not cle.exists():
        cle.write_text(secrets.token_hex(32))
    app.config.update(
        SECRET_KEY=cle.read_text(), DATA=data, MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=os.environ.get("QCM_HTTPS") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=14))
    with sqlite3.connect(data / "qcm.db") as c:
        c.executescript(SCHEMA)
        # Colonnes ajoutées après coup : CREATE TABLE IF NOT EXISTS ne les crée pas dans une base existante.
        for table, col, defn in AJOUTS:
            if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {defn}")

    @app.teardown_appcontext
    def fermer(_):
        if "db" in g:
            g.db.close()

    @app.before_request
    def verifier_csrf():
        jeton = session.get("csrf")
        if request.method == "POST" and (not jeton or request.form.get("csrf") != jeton):
            abort(400, "Formulaire expiré, recharge la page.")

    @app.after_request
    def entetes(r):
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self' '{SCRIPT_THEME_HASH}'; img-src 'self' data:; style-src 'self'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        r.headers["Referrer-Policy"] = "same-origin"  # le lien de réinitialisation ne fuit pas
        return r

    def ouvrir_session(prof_id, nom, mdp_hash):
        session.clear()
        session.permanent = True
        session.update(prof_id=prof_id, prof_nom=nom, mdp=empreinte_mdp(mdp_hash))

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(429)
    @app.errorhandler(500)
    def erreur(err):
        code = getattr(err, "code", 500)
        textes = {400: "Le formulaire a expiré. Reviens en arrière, recharge la page et réessaie.",
                  404: "Cette page n'existe pas (ou plus).",
                  429: "Trop d'essais : attends 10 minutes avant de réessayer.",
                  500: "Une erreur s'est produite de notre côté. Réessaie dans un instant."}
        texte = getattr(err, "description", None) if code == 429 else None
        eleve = request.path.startswith(("/e/", "/rejoindre"))
        return render_template("erreur.html", eleve=eleve, texte=texte or textes.get(code, textes[500])), code

    @app.errorhandler(413)
    def trop_lourd(_):
        flash("Fichier trop lourd (5 Mo maximum). Choisis un fichier plus petit (ou réduis l'image) et réessaie : ce que tu avais tapé n'a pas été gardé.")
        return redirect(request.referrer or url_for("accueil"))

    @app.template_filter("intitule")
    def filtre_intitule(e):
        return intitule(e)

    @app.template_filter("date")
    def filtre_date(ts):
        return time.strftime("%d/%m/%Y", time.localtime(ts))

    @app.template_filter("heure")
    def filtre_heure(ts):
        return time.strftime("%H h %M", time.localtime(ts))

    @app.template_filter("points")
    def filtre_points(n, unite=True):
        texte = f"{n:g}".replace(".", ",")
        return f"{texte} pt{'s' if n >= 2 else ''}" if unite else texte

    @app.context_processor
    def contexte():
        session.setdefault("csrf", secrets.token_hex(16))
        return {"csrf": session["csrf"], "prof_nom": session.get("prof_nom"), "max_choix": MAX_CHOIX,
                "script_theme": Markup(SCRIPT_THEME)}

    import epreuves
    app.register_blueprint(epreuves.bp)

    # ---------- Comptes ----------
    @app.get("/")
    def accueil():
        return tableau() if "prof_id" in session else render_template("accueil.html")

    @connecte
    def tableau():
        pid = session["prof_id"]
        compte = lambda sql: db().execute(sql, (pid,)).fetchone()[0]
        n = {"classes": compte("SELECT COUNT(*) FROM classes WHERE prof_id = ?"),
             "eleves": compte("SELECT COUNT(*) FROM eleves e JOIN classes c ON c.id = e.classe_id WHERE c.prof_id = ?"),
             "banques": compte("SELECT COUNT(*) FROM banques WHERE prof_id = ?"),
             "questions": compte("SELECT COUNT(*) FROM questions q JOIN banques b ON b.id = q.banque_id WHERE b.prof_id = ?"),
             "epreuves": compte("SELECT COUNT(*) FROM epreuves WHERE prof_id = ?")}
        recentes = db().execute("SELECT * FROM epreuves WHERE prof_id = ? ORDER BY cree DESC LIMIT 5", (pid,)).fetchall()
        return render_template("tableau.html", n=n, recentes=recentes, terminee=epreuves.terminee)

    @app.route("/inscription", methods=["GET", "POST"])
    def inscription():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            nom = " ".join(request.form.get("nom", "").split())[:100]
            matieres = lire_matieres(request.form.get("matieres"))
            mdp = request.form.get("mdp", "")
            if "@" not in email or not nom or not matieres or len(mdp) < 8:
                flash("Remplis tous les champs (mot de passe : 8 caractères minimum).")
            else:
                try:
                    with db():
                        cur = db().execute("INSERT INTO profs (email, nom, mdp, matieres) VALUES (?, ?, ?, ?)",
                                           (email, nom, generate_password_hash(mdp), "\n".join(matieres)))
                except sqlite3.IntegrityError:
                    flash("Un compte existe déjà avec cette adresse e-mail.")
                else:
                    ouvrir_session(cur.lastrowid, nom, db().execute("SELECT mdp FROM profs WHERE id = ?", (cur.lastrowid,)).fetchone()[0])
                    return redirect(url_for("accueil"))
        return render_template("inscription.html")

    # shortcut: compteur d'échecs en mémoire (perdu au redémarrage, un seul processus) ; suffisant à cette échelle.
    echecs = {}

    @app.route("/connexion", methods=["GET", "POST"])
    def connexion():
        if session.get("prof_id") and request.method == "GET":
            return redirect(url_for("accueil"))
        if request.method == "POST":
            ident = unicodedata.normalize("NFC", " ".join(request.form.get("email", "").split())).casefold()  # adresse ou nom
            if "@" in ident:
                p = db().execute("SELECT * FROM profs WHERE email = ?", (ident,)).fetchone()
            else:  # par le nom : seulement s'il n'y a qu'un prof qui le porte (comparé en Python : NOCASE ignore les accents)
                memes = [q for q in db().execute("SELECT * FROM profs")
                         if unicodedata.normalize("NFC", " ".join(q["nom"].split())).casefold() == ident]
                p = memes[0] if len(memes) == 1 else None
            email = p["email"] if p else ident  # un seul compteur d'essais par compte, qu'on tape le nom ou l'adresse
            n, depuis = echecs.get(email, (0, 0))
            if n >= ECHECS_MAX and time.time() - depuis < ECHECS_DUREE:
                flash("Trop d'essais : réessaie dans 15 minutes, ou utilise « Mot de passe oublié ».")
                return render_template("connexion.html")
            # Hash factice si l'email est inconnu : même temps de réponse, on ne révèle pas les comptes.
            if check_password_hash(p["mdp"] if p else FAUX_HASH, request.form.get("mdp", "")) and p:
                echecs.pop(email, None)
                ouvrir_session(p["id"], p["nom"], p["mdp"])
                return redirect(url_for("accueil"))
            maintenant = time.time()
            echecs[email] = (n + 1, depuis) if maintenant - depuis < ECHECS_DUREE else (1, maintenant)
            flash("Adresse e-mail, nom ou mot de passe incorrect. Si un autre prof porte le même nom que toi, connecte-toi avec ton adresse e-mail.")
        return render_template("connexion.html")

    @app.route("/mot-de-passe-oublie", methods=["GET", "POST"])
    def mdp_oublie():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            p = db().execute("SELECT id FROM profs WHERE email = ?", (email,)).fetchone()
            recent = p and db().execute("SELECT 1 FROM reinitialisations WHERE prof_id = ? AND expire > ?",
                                        (p["id"], time.time() + 3600 - 120)).fetchone()
            if p and not recent:  # au plus un e-mail toutes les 2 minutes
                jeton = secrets.token_urlsafe(32)
                with db():
                    db().execute("DELETE FROM reinitialisations WHERE expire < ?", (time.time(),))
                    db().execute("INSERT INTO reinitialisations VALUES (?, ?, ?)",
                                 (hacher(jeton), p["id"], time.time() + 3600))
                lien = url_for("reinitialiser", jeton=jeton, _external=True)
                try:
                    mail.envoyer(email, "Nouveau mot de passe — QCM profs",
                                 f"Bonjour,\n\nPour choisir un nouveau mot de passe, ouvre ce lien (valable 1 heure) :\n"
                                 f"{lien}\n\nSi tu n'as rien demandé, ignore ce message.\n\n— QCM profs, {url_for('accueil', _external=True)}")
                except OSError as e:
                    app.logger.error("Envoi Brevo impossible : %s", e)
                    flash("L'e-mail n'a pas pu partir. Réessaie dans quelques minutes.")
                    return render_template("mdp_oublie.html")
            # Même message que le compte existe ou non : on ne révèle pas qui est inscrit.
            flash("Si un compte existe avec cette adresse e-mail, un lien vient d'y être envoyé (regarde aussi dans les courriers indésirables).")
            return redirect(url_for("connexion"))
        return render_template("mdp_oublie.html")

    @app.route("/reinitialiser/<jeton>", methods=["GET", "POST"])
    def reinitialiser(jeton):
        r = db().execute("SELECT * FROM reinitialisations WHERE hash = ? AND expire > ?",
                         (hacher(jeton), time.time())).fetchone()
        if not r:
            flash("Ce lien n'est plus valable : il sert une seule fois et dure 1 heure. Demande un nouveau lien ci-dessous.")
            return redirect(url_for("mdp_oublie"))
        if request.method == "POST":
            mdp = request.form.get("mdp", "")
            if len(mdp) < 8:
                flash("Le mot de passe doit faire au moins 8 caractères.")
            else:
                with db():
                    db().execute("UPDATE profs SET mdp = ? WHERE id = ?", (generate_password_hash(mdp), r["prof_id"]))
                    db().execute("DELETE FROM reinitialisations WHERE prof_id = ?", (r["prof_id"],))
                p = db().execute("SELECT * FROM profs WHERE id = ?", (r["prof_id"],)).fetchone()
                echecs.pop(p["email"], None)
                ouvrir_session(p["id"], p["nom"], p["mdp"])
                flash("Mot de passe changé.")
                return redirect(url_for("accueil"))
        return render_template("reinitialiser.html")

    @app.route("/profil", methods=["GET", "POST"])
    @connecte
    def profil():
        pid = session["prof_id"]
        p = db().execute("SELECT * FROM profs WHERE id = ?", (pid,)).fetchone()
        f = request.form
        if request.method == "POST" and f.get("action") == "infos":
            nom = " ".join(f.get("nom", "").split())[:100]
            matieres = lire_matieres(f.get("matieres"))
            nb = f.get("nb_defaut", str(p["nb_defaut"])).strip()
            if not nom or not matieres:
                flash("Indique ton nom et au moins une matière.")
            elif not (nb.isascii() and nb.isdigit() and 1 <= int(nb) <= 200):
                flash("Le nombre de questions par élève doit être entre 1 et 200.")
            else:
                with db():
                    db().execute("UPDATE profs SET nom = ?, matieres = ?, nb_defaut = ? WHERE id = ?",
                                 (nom, "\n".join(matieres), int(nb), pid))
                session["prof_nom"] = nom
                flash("Profil enregistré.")
                return redirect(url_for("profil"))
        elif request.method == "POST" and f.get("action") == "mdp":
            if not check_password_hash(p["mdp"], f.get("actuel", "")):
                flash("Mot de passe actuel incorrect.")
            elif len(f.get("mdp", "")) < 8:
                flash("Le nouveau mot de passe doit faire au moins 8 caractères.")
            else:
                nouveau = generate_password_hash(f["mdp"])
                with db():
                    db().execute("UPDATE profs SET mdp = ? WHERE id = ?", (nouveau, pid))
                session["mdp"] = empreinte_mdp(nouveau)  # cet appareil reste connecté, les autres non
                flash("Mot de passe changé. Tes autres appareils sont déconnectés.")
                return redirect(url_for("profil"))
        return render_template("profil.html", p=p)

    @app.post("/deconnexion")
    def deconnexion():
        session.clear()
        return redirect(url_for("connexion"))

    # ---------- Classes et élèves ----------
    @app.route("/classes", methods=["GET", "POST"])
    @connecte
    def classes():
        if request.method == "POST":
            nom = " ".join(request.form.get("nom", "").split())[:50]
            if not nom:
                flash("Donne un nom à la classe.")
            else:
                try:
                    with db():
                        cur = db().execute("INSERT INTO classes (prof_id, nom) VALUES (?, ?)",
                                           (session["prof_id"], nom))
                    return redirect(url_for("classe", cid=cur.lastrowid))
                except sqlite3.IntegrityError:
                    flash(f"La classe « {nom} » existe déjà.")
        lignes = db().execute(
            "SELECT c.*, COUNT(e.id) AS n FROM classes c LEFT JOIN eleves e ON e.classe_id = c.id "
            "WHERE c.prof_id = ? GROUP BY c.id ORDER BY c.nom COLLATE FR", (session["prof_id"],)).fetchall()
        return render_template("classes.html", classes=lignes)

    @app.route("/classes/<int:cid>", methods=["GET", "POST"])
    @connecte
    def classe(cid):
        c = a_moi("classes", cid)
        if request.method == "POST":
            eleves, erreurs = lire_liste(request.form.get("liste", ""))
            deja = {(e["nom"].casefold(), e["prenom"].casefold()) for e in
                    db().execute("SELECT nom, prenom FROM eleves WHERE classe_id = ?", (cid,))}
            doublons = [f"{n} {p}" for n, p in eleves if (n.casefold(), p.casefold()) in deja]
            nouveaux = []
            for n, p in eleves:
                if (n.casefold(), p.casefold()) not in deja:
                    deja.add((n.casefold(), p.casefold()))
                    nouveaux.append((n, p))
            eleves = nouveaux
            if not eleves and not erreurs and not doublons:
                flash("Aucun élève trouvé dans le texte collé.")
            if doublons:
                flash("Déjà dans la classe, non ajouté(s) : " + ", ".join(doublons))
            with db():
                for nom, prenom in eleves:
                    numero = db().execute("UPDATE profs SET prochain_numero = prochain_numero + 1 "
                                          "WHERE id = ? RETURNING prochain_numero - 1",
                                          (session["prof_id"],)).fetchone()[0]
                    db().execute("INSERT INTO eleves (prof_id, classe_id, nom, prenom, numero) "
                                 "VALUES (?, ?, ?, ?, ?)", (session["prof_id"], cid, nom, prenom, numero))
            if eleves:
                flash(f"{len(eleves)} élève(s) ajouté(s).")
            if erreurs:
                # On réaffiche les lignes refusées pour que le prof les corrige sans tout recoller.
                flash(f"{len(erreurs)} ligne(s) non ajoutée(s), restée(s) dans la zone de saisie : il manque le prénom, ou on ne sait pas où s'arrête le nom. "
                      "Écris le NOM en capitales (« DE SMET Lucas ») ou mets un point-virgule entre nom et prénom (« De Smet ; Lucas »).")
                return render_template("classe.html", classe=c, eleves=eleves_de(cid), liste="\n".join(erreurs))
            return redirect(url_for("classe", cid=cid))
        return render_template("classe.html", classe=c, eleves=eleves_de(cid))

    def en_cours(cid):
        """Intitulé d'une épreuve lancée et pas finie de cette classe : la supprimer effacerait des copies en train d'être remplies."""
        e = db().execute("SELECT e.* FROM epreuves e JOIN epreuve_classes ec ON ec.epreuve_id = e.id WHERE ec.classe_id = ? "
                         "AND e.debut IS NOT NULL AND e.fin IS NULL AND ? < e.debut + e.duree + e.duree_tt + 60",
                         (cid, time.time())).fetchone()
        return e and intitule(e)

    def eleves_de(cid):
        return db().execute("SELECT * FROM eleves WHERE classe_id = ? ORDER BY nom COLLATE FR, prenom COLLATE FR",
                            (cid,)).fetchall()

    @app.post("/classes/<int:cid>/supprimer")
    @connecte
    def supprimer_classe(cid):
        a_moi("classes", cid)
        if en_cours(cid):
            flash(f"Impossible pendant l'épreuve « {en_cours(cid)} » : attends qu'elle soit terminée.")
            return redirect(url_for("classe", cid=cid))
        with db():
            db().execute("DELETE FROM classes WHERE id = ?", (cid,))
        flash("Classe supprimée.")
        return redirect(url_for("classes"))

    @app.post("/eleves/<int:eid>/supprimer")
    @connecte
    def supprimer_eleve(eid):
        e = a_moi("eleves", eid)
        if en_cours(e["classe_id"]):
            flash(f"Impossible pendant l'épreuve « {en_cours(e['classe_id'])} » : attends qu'elle soit terminée.")
            return redirect(url_for("classe", cid=e["classe_id"]))
        with db():
            db().execute("DELETE FROM eleves WHERE id = ?", (eid,))
        flash("Élève supprimé(e).")
        return redirect(url_for("classe", cid=e["classe_id"]))

    # ---------- Banques et questions ----------
    @app.route("/banques", methods=["GET", "POST"])
    @connecte
    def banques():
        if request.method == "POST" and not request.form.get("nom", "").strip():
            flash("Donne un nom à la banque.")
        elif request.method == "POST":
            with db():
                cur = db().execute("INSERT INTO banques (prof_id, nom) VALUES (?, ?)",
                                   (session["prof_id"], " ".join(request.form["nom"].split())[:100]))
            return redirect(url_for("banque", bid=cur.lastrowid))
        lignes = db().execute(
            "SELECT b.*, COUNT(q.id) AS n, COALESCE(SUM(q.points), 0) AS total FROM banques b "
            "LEFT JOIN questions q ON q.banque_id = b.id WHERE b.prof_id = ? GROUP BY b.id ORDER BY b.nom COLLATE FR",
            (session["prof_id"],)).fetchall()
        return render_template("banques.html", banques=lignes)

    @app.get("/banques/<int:bid>")
    @connecte
    def banque(bid):
        b = a_moi("banques", bid)
        qs = db().execute("SELECT * FROM questions WHERE banque_id = ? ORDER BY id", (bid,)).fetchall()
        choix = {q["id"]: db().execute("SELECT * FROM choix WHERE question_id = ? ORDER BY ordre",
                                       (q["id"],)).fetchall() for q in qs}
        return render_template("banque.html", banque=b, questions=qs, choix=choix)

    @app.get("/banques/<int:bid>/export.md")
    @connecte
    def exporter_banque(bid):
        b = a_moi("banques", bid)
        qs = db().execute("SELECT * FROM questions WHERE banque_id = ? ORDER BY id", (bid,)).fetchall()
        choix = {q["id"]: db().execute("SELECT texte, correct FROM choix WHERE question_id = ? ORDER BY ordre",
                                       (q["id"],)).fetchall() for q in qs}
        texte = ecrire_markdown(b["nom"], qs, choix)
        nom = "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in b["nom"])[:60] or "banque"
        vrai_nom = quote(f"questions-{b['nom']}.md")
        return Response(texte, mimetype="text/markdown", headers={
            "Content-Disposition": f"attachment; filename=\"questions-{nom}.md\"; filename*=UTF-8''{vrai_nom}"})

    @app.post("/banques/<int:bid>/supprimer")
    @connecte
    def supprimer_banque(bid):
        a_moi("banques", bid)
        images = [r[0] for r in db().execute("SELECT image FROM questions WHERE banque_id = ?", (bid,))]
        with db():
            db().execute("DELETE FROM banques WHERE id = ?", (bid,))
        flash("Banque supprimée.")
        effacer_images(images)
        return redirect(url_for("banques"))

    @app.route("/banques/<int:bid>/questions/nouvelle", methods=["GET", "POST"])
    @app.route("/questions/<int:qid>", methods=["GET", "POST"])
    @connecte
    def question(bid=None, qid=None):
        q = question_a_moi(qid) if qid else None
        b = a_moi("banques", q["banque_id"] if q else bid)
        if request.method == "POST":
            erreur, donnees = lire_question(request.form)
            # Réaffichage après erreur : on garde l'image déjà enregistrée et le titre « Modifier ».
            donnees.update(id=qid, image=q["image"] if q else None)
            if erreur:
                if request.files.get("image") and request.files["image"].filename:
                    erreur += " L'image choisie n'a pas été gardée : choisis-la à nouveau."
                flash(erreur)
                return render_template("question.html", banque=b, q=donnees, choix=donnees["choix"])
            image = q["image"] if q else None
            if request.form.get("retirer_image"):
                image = None
            fichier = request.files.get("image")
            if fichier and fichier.filename:
                image = enregistrer_image(fichier, app.config["DATA"] / "images")
                if not image:
                    flash("Image refusée : formats acceptés PNG, JPEG, GIF, WebP.")
                    return render_template("question.html", banque=b, q=donnees, choix=donnees["choix"])
            with db():
                valeurs = (donnees["enonce"], image, donnees["points"], donnees["multiple"], donnees["partiel"])
                if q:
                    db().execute("UPDATE questions SET enonce=?, image=?, points=?, multiple=?, partiel=? "
                                 "WHERE id = ?", (*valeurs, qid))
                    db().execute("DELETE FROM choix WHERE question_id = ?", (qid,))
                else:
                    qid = db().execute("INSERT INTO questions (enonce, image, points, multiple, partiel, "
                                       "banque_id) VALUES (?, ?, ?, ?, ?, ?)", (*valeurs, b["id"])).lastrowid
                db().executemany("INSERT INTO choix (question_id, texte, correct, ordre) VALUES (?, ?, ?, ?)",
                                 [(qid, t, c, i) for i, (t, c) in enumerate(donnees["choix"])])
            if q and q["image"] != image:
                effacer_images([q["image"]])
            flash("Question enregistrée.")
            if request.form.get("suite") == "nouvelle":
                return redirect(url_for("question", bid=b["id"]))
            return redirect(url_for("banque", bid=b["id"]))
        choix = [(c["texte"], c["correct"]) for c in db().execute(
            "SELECT * FROM choix WHERE question_id = ? ORDER BY ordre", (qid,))] if q else []
        return render_template("question.html", banque=b, q=q, choix=choix)

    @app.route("/banques/<int:bid>/importer", methods=["GET", "POST"])
    @connecte
    def importer(bid):
        b = a_moi("banques", bid)
        texte = ""
        nb_defaut = db().execute("SELECT nb_defaut FROM profs WHERE id = ?", (session["prof_id"],)).fetchone()[0]

        def page(texte):
            return render_template("importer.html", banque=b, texte=texte, consigne=CONSIGNE_IA, nb_defaut=nb_defaut)
        if request.method == "POST":
            fichier = request.files.get("fichier")
            texte = request.form.get("texte", "")
            if fichier and fichier.filename:
                try:
                    texte = fichier.read().decode("utf-8-sig")
                except UnicodeDecodeError:
                    flash("Fichier illisible : ouvre-le et copie-colle son contenu dans la zone de texte.")
                    return page("")
            questions, erreurs = lire_markdown(texte)
            if erreurs:  # tout ou rien : le prof corrige et réimporte, sans doublons
                flash("Rien n'a été importé. À corriger : " + " · ".join(erreurs))
            else:
                with db():
                    for q in questions:
                        qid = db().execute("INSERT INTO questions (enonce, points, multiple, partiel, banque_id) "
                                           "VALUES (?, ?, ?, ?, ?)",
                                           (q["enonce"], q["points"], q["multiple"], q["partiel"], bid)).lastrowid
                        db().executemany("INSERT INTO choix (question_id, texte, correct, ordre) VALUES (?, ?, ?, ?)",
                                         [(qid, t, c, i) for i, (t, c) in enumerate(q["choix"])])
                flash(f"{len(questions)} question(s) importée(s).")
                return redirect(url_for("banque", bid=bid))
        return page(texte)

    @app.post("/questions/<int:qid>/supprimer")
    @connecte
    def supprimer_question(qid):
        q = question_a_moi(qid)
        with db():
            db().execute("DELETE FROM questions WHERE id = ?", (qid,))
        flash("Question supprimée.")
        effacer_images([q["image"]])
        return redirect(url_for("banque", bid=q["banque_id"]))

    @app.get("/images/<nom>")
    def image(nom):
        # Noms aléatoires (uuid) : servis sans connexion, les élèves en auront besoin.
        return send_from_directory(app.config["DATA"] / "images", nom)

    return app


def hacher(jeton):
    return hashlib.sha256(jeton.encode()).hexdigest()


def separer_nom(mots):
    """« DUPONT Marie », « Marie DUPONT » (nom en capitales), sinon « Dupont Marie » (nom puis prénom)."""
    if any(c.isdigit() for m in mots for c in m):
        return [" ".join(mots)]  # « DUPONT Marie 2 », « 3A » : à corriger par le prof
    capitales = [m.isupper() and len(m) > 1 for m in mots]
    if 0 < sum(capitales) < len(mots):
        if capitales[0]:  # NOM(S) en tête
            n = capitales.index(False)
            return [" ".join(mots[:n]), " ".join(mots[n:])]
        if capitales[-1]:  # prénom(s) puis NOM(S)
            n = len(mots) - capitales[::-1].index(False)
            return [" ".join(mots[n:]), " ".join(mots[:n])]
    if len(mots) == 2:
        return mots
    return [" ".join(mots)]  # 3 mots sans capitales : impossible de savoir où s'arrête le nom


def lire_liste(texte):
    """Lignes « Nom ; Prénom » ou « Nom<TAB>Prénom » (copier-coller depuis un tableur)."""
    eleves, erreurs = [], []
    for ligne in unicodedata.normalize("NFC", texte).splitlines():  # NFC : accents décomposés d'un copier-coller Mac
        if not ligne.strip():
            continue
        sep = next((s for s in ("\t", ";", ",") if s in ligne), None)
        parts = [" ".join(p.split()) for p in ligne.split(sep)] if sep else separer_nom(ligne.split())
        parts = [p[:100] for p in parts if p]
        if len(parts) == 2 and parts[0].casefold() in ("nom", "noms") and parts[1].casefold() in ("prénom", "prénoms", "prenom", "prenoms"):
            continue  # ligne d'en-tête copiée depuis le tableur
        if len(parts) == 2:
            eleves.append((parts[0], parts[1]))
        else:
            erreurs.append(ligne.strip())
    return eleves, erreurs


def lire_question(form):
    """Valide le formulaire d'une question. Renvoie (erreur ou None, données)."""
    textes = form.getlist("choix")
    justes = set(form.getlist("correct"))
    choix = [(t.strip(), int(str(i) in justes)) for i, t in enumerate(textes) if t.strip()]
    multiple = int(form.get("multiple") == "1")
    donnees = {"enonce": form.get("enonce", "").strip(), "multiple": multiple,
               "partiel": int(multiple and form.get("partiel") == "1"), "choix": choix, "image": None}
    donnees["points_txt"] = form.get("points", "1").strip()
    ok = re.fullmatch(r"[0-9]{1,3}([.,][0-9]{1,2})?", donnees["points_txt"])
    donnees["points"] = float(donnees["points_txt"].replace(",", ".")) if ok else 0
    nb_justes = sum(c for _, c in choix)
    if not donnees["enonce"]:
        return "L'énoncé est vide.", donnees
    if not 0 < donnees["points"] <= 100:
        return "Les points doivent être un nombre entre 0,01 et 100, 2 décimales au plus (ex. 1 ou 0,5).", donnees
    if len(donnees["enonce"]) > 5000 or any(len(t) > 500 for t, _ in choix):
        return "Texte trop long (énoncé : 5000 caractères, réponse : 500).", donnees
    if len(choix) > MAX_CHOIX:
        return f"{MAX_CHOIX} réponses au maximum : retire-en.", donnees
    if len({t.casefold() for t, _ in choix}) < len(choix):
        return "Deux réponses sont identiques.", donnees
    if len(choix) < 2:
        return "Il faut au moins 2 réponses.", donnees
    if nb_justes == 0:
        return "Coche au moins une bonne réponse.", donnees
    if not multiple and nb_justes > 1:
        return "Question à une seule bonne réponse : coche une seule réponse, ou choisis « plusieurs bonnes réponses ».", donnees
    return None, donnees


OPTIONS_MD = re.compile(r"\{\s*((?:\d+(?:[.,]\d+)?\s*(?:pts?|points?)|partiel|plusieurs)"
                        r"(?:\s*,\s*(?:\d+(?:[.,]\d+)?\s*(?:pts?|points?)|partiel|plusieurs))*)\s*\}\s*$", re.I)
CASE_MD = re.compile(r"\s*(?:[-*+]|\d+[.)])\s*\[([ xX]?)\]\s*(.*)")


def nettoyer_md(texte):
    return re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), texte).strip()


def lire_markdown(texte):
    """Questions écrites en Markdown (par exemple par une IA). Renvoie (questions validées, erreurs).

    ## Énoncé de la question {2 pts, partiel}
    Suite de l'énoncé éventuelle.
    - [x] bonne réponse
    - [ ] mauvaise réponse
    """
    blocs = []
    for ligne in texte.replace("\ufeff", "").splitlines():
        if ligne.strip().startswith("```"):
            continue  # l'IA entoure souvent sa réponse d'un bloc de code
        if m := re.match(r"\s*#{1,6}\s+(.*)", ligne):
            blocs.append({"titre": m.group(1).strip(), "lignes": [], "choix": []})
        elif not blocs:
            continue  # texte avant la première question (introduction de l'IA) : ignoré
        elif m := CASE_MD.match(ligne):
            blocs[-1]["choix"].append((nettoyer_md(m.group(2)), m.group(1) in ("x", "X")))
        elif blocs[-1]["choix"]:
            continue  # texte après les réponses (« Réponse : … », « Bonne chance ! ») : jamais montré aux élèves
        else:
            blocs[-1]["lignes"].append(ligne.rstrip())
    # Titres de partie ou de document (« # QCM Révolution », « ## Partie 1 ») : ni réponses ni texte, on les saute.
    blocs = [b for b in blocs if b["choix"] or any(l.strip() for l in b["lignes"])]
    questions, erreurs = [], []
    for n, b in enumerate(blocs, 1):
        # « A) 1789 », « b. 1792 » sur toutes les réponses : lettres retirées, elles n'ont plus de sens une fois mélangées.
        if len(b["choix"]) > 1 and all(re.match(r"[A-Da-d][).]\s+", c) for c, _ in b["choix"]):
            b["choix"] = [(re.sub(r"^[A-Da-d][).]\s+", "", c), ok) for c, ok in b["choix"]]
        lignes = [b["titre"]] + b["lignes"]
        options = ""
        # Options entre accolades à la fin du titre ou de la dernière ligne de l'énoncé.
        for i in (0, *[j for j in range(len(lignes) - 1, 0, -1) if lignes[j].strip()][:1]):
            if m := OPTIONS_MD.search(lignes[i]):
                lignes[i], options = lignes[i][:m.start()].rstrip(), m.group(1).casefold()
        lignes[0] = re.sub(r"^(?:question\s*\d+\s*[:.)-]?|q\d+\s*[:.)-]|\d+\s*[.)]\s)\s*", "", lignes[0], flags=re.I)  # « Question 3 : », « Q1 : », « 1. »
        enonce = nettoyer_md("\n".join(lignes))
        points = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:pts?|points?)", options)
        justes = [str(i) for i, (_, ok) in enumerate(b["choix"]) if ok]
        multiple = "plusieurs" in options or len(justes) > 1
        form = MultiDict([("enonce", enonce), ("points", points.group(1) if points else "1"),
                          ("multiple", "1" if multiple else "0"), ("partiel", "1" if "partiel" in options else "0")]
                         + [("choix", t) for t, _ in b["choix"]] + [("correct", i) for i in justes])
        erreur, donnees = lire_question(form)
        if erreur:
            erreurs.append(f"Question {n} (« {(enonce or '?')[:50]} ») : {erreur}")
        else:
            questions.append(donnees)
    if not blocs:
        erreurs.append("Aucune question trouvée : chaque question doit commencer par une ligne « ## ». Réponse d'une IA : as-tu copié avec le bouton « Copier » de son cadre de code ?")
    return questions, erreurs


def proteger_md(texte):
    """**gras** et __souligné__ sont nettoyés à l'import : on casse les paires (2**3 reste 2**3)."""
    return texte.replace("**", "*\u200b*").replace("__", "_\u200b_")


def ecrire_markdown(nom, questions, choix):
    """Banque -> fichier Markdown au format de l'import (pour l'envoyer à un collègue). Les images ne suivent pas."""
    lignes = [f"Banque « {nom} », exportée le {time.strftime('%d/%m/%Y')}. À importer dans une banque : "
              "« Importer des questions ». Les images ne sont pas incluses.", ""]
    for q in questions:
        options = [f"{q['points']:g} pts"] + (["plusieurs"] if q["multiple"] else []) + (["partiel"] if q["partiel"] else [])
        premiere, *suite = [proteger_md(l) for l in q["enonce"].splitlines() or [""]]
        # Ce que l'import interprète serait mal relu : précédé ou suivi d'un caractère invisible (\u200b, pas un espace).
        if re.match(r"(?i)\s*question\s*\d", premiere):
            premiere = "\u200b" + premiere
        suite = ["\u200b" + l if re.match(r"\s*(?:#|```)|\s*(?:[-*+]|\d+[.)])\s*\[", l) else l for l in suite]
        pleines = [i for i, l in enumerate(suite) if l.strip()]
        if pleines and OPTIONS_MD.search(suite[pleines[-1]]):
            suite[pleines[-1]] += "\u200b"
        lignes += [f"## {premiere} {{{', '.join(options)}}}", *suite]
        lignes += [f"- [{'x' if c['correct'] else ' '}] {proteger_md(c['texte'])}" for c in choix[q["id"]]]
        lignes.append("")
    return "\n".join(lignes)


def enregistrer_image(fichier, dossier):
    debut = fichier.stream.read(12)
    fichier.stream.seek(0)
    ext = next((e for sig, e in SIGNATURES.items() if debut.startswith(sig)), None)
    if ext == "webp" and debut[8:12] != b"WEBP":
        ext = None
    if not ext:
        return None
    nom = f"{uuid.uuid4().hex}.{ext}"
    fichier.save(dossier / nom)
    return nom


if __name__ == "__main__":
    creer_app().run(debug=os.environ.get("QCM_DEBUG") == "1")
