import json
import re
import time

import pytest

from epreuves import limite, lire_reponses, noter
from tests.test_etape1 import Form, csrf, inscrire
from app import creer_app


def q(multiple=0, partiel=0, justes=(0,), n=4, points=2):
    return {"points": points, "multiple": multiple, "partiel": partiel,
            "choix": [{"texte": str(i), "correct": int(i in justes)} for i in range(n)]}


def test_noter():
    assert noter(q(), [0]) == 2 and noter(q(), [1]) == 0 and noter(q(), []) == 0
    m = q(multiple=1, justes=(0, 1))
    assert noter(m, [0, 1]) == 2 and noter(m, [0]) == 0 and noter(m, [0, 1, 2]) == 0
    p = q(multiple=1, partiel=1, justes=(0, 1))
    assert noter(p, [0, 1]) == 2 and noter(p, [0]) == 1 and noter(p, [0, 2]) == 0 and noter(p, [2, 3]) == 0


def test_limite():
    e = {"debut": 1000, "duree": 600, "duree_tt": 200, "fin": None}
    c = {"tiers_temps": 0, "fin_perso": None, "rattrapage": None}
    assert limite(e, c) == 1600 and limite(e, c | {"tiers_temps": 1}) == 1800
    assert limite(e | {"fin": 1500}, c | {"tiers_temps": 1}) == 1500
    assert limite(e | {"debut": None}, c) is None
    assert limite(e | {"fin": 1500}, c | {"fin_perso": 9999}) == 9999  # reprise : passe avant la fin commune
    assert limite(e, c | {"rattrapage": 300}) is None  # rattrapage pas encore commencé


def test_lire_reponses_ignore_les_valeurs_bidon():
    contenu = [q(), q(multiple=1, justes=(0, 1))]
    f = Form({"q0": ["1", "2"], "q1": ["0", "3", "9", "x"]})
    assert lire_reponses(f, contenu) == {"0": [1], "1": [0, 3]}


@pytest.fixture
def prof(tmp_path):
    app = creer_app(tmp_path)
    c = app.test_client()
    inscrire(c, "p@ecole.be")
    t = csrf(c, "/classes")
    cid = c.post("/classes", data={"csrf": t, "nom": "3e B"}).headers["Location"].rsplit("/", 1)[1]
    c.post(f"/classes/{cid}", data={"csrf": t, "liste": "Zola ; Émile\nAdam ; Léa"})
    bid = c.post("/banques", data={"csrf": t, "nom": "Maths"}).headers["Location"].rsplit("/", 1)[1]
    for i in range(5):
        c.post(f"/banques/{bid}/questions/nouvelle", data={"csrf": t, "enonce": f"Q{i}", "points": "2",
               "multiple": "0", "choix": ["juste", "faux1", "faux2"], "correct": ["0"]})
    r = c.post("/epreuves/nouvelle", data={"csrf": t, "matiere": "Maths", "titre": "Contrôle", "banque": bid, "nb_questions": "3",
               "duree": "10", "classes": [cid], "tiers_temps": "1", "duree_tt": "5", "tt_retenir": "1",
               "penalite": "1"})
    eid = r.headers["Location"].rsplit("/", 1)[1]
    assert 'class="code"' not in c.get(f"/epreuves/{eid}").get_data(as_text=True)  # préparée : pas encore de code
    c.post(f"/epreuves/{eid}/ouvrir-aux-eleves", data={"csrf": t})
    code = re.search(r'class="code">(\d{3}) (\d{3})', c.get(f"/epreuves/{eid}").get_data(as_text=True))
    return app, c, t, eid, code.group(1) + code.group(2)


def entrer(app, code, nom, tt=False, reprise=None):
    el = app.test_client()
    page = el.get(f"/e/{code}").get_data(as_text=True)
    eid = re.search(rf'<option value="(\d+)" >{nom}', page).group(1)
    t = re.search(r'name="csrf" value="(\w+)"', page).group(1)
    r = el.post(f"/e/{code}", data={"csrf": t, "eleve": eid, **({"tiers_temps": "1"} if tt else {}),
                                    **({"code_retour": reprise} if reprise else {})})
    return el, t, r


def test_parcours_complet(prof):
    app, c, t, eid, code = prof
    adam, ta, r = entrer(app, code, "Adam Léa", tt=True)
    assert r.headers["Location"].endswith(f"/e/{code}/copie")
    assert "commence quand le prof" in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    # nom déjà pris
    autre = app.test_client()
    page = autre.get(f"/e/{code}").get_data(as_text=True)
    assert re.search(r'<option value="\d+" disabled>Adam Léa', page)

    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    page = adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert page.count('class="bareme">2 pts') == 3  # barème affiché
    with app.app_context():
        from commun import db
        copie = db().execute("SELECT * FROM copies").fetchone()
        contenu = json.loads(copie["contenu"])
        assert copie["tiers_temps"] == 1 and len(contenu) == 3
    juste = [ch["correct"] for ch in contenu[0]["choix"]].index(1)
    assert adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "q0": str(juste)}).status_code == 204
    adam.post(f"/e/{code}/rendre", data={"csrf": ta, "q0": str(juste)})
    assert "copie est rendue" in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "q1": "0"}).status_code == 409

    # Arrivée après le lancement, puis fin forcée par le prof.
    zola, tz, _ = entrer(app, code, "Zola Émile")
    assert "Temps restant" in zola.get(f"/e/{code}/copie").get_data(as_text=True)
    c.post(f"/epreuves/{eid}/terminer", data={"csrf": t})
    assert zola.post(f"/e/{code}/enregistrer", data={"csrf": tz, "q0": "0"}).status_code == 204  # délai de grâce
    assert "Ta note" in adam.get(f"/e/{code}/copie").get_data(as_text=True)  # l'élève voit sa note
    res = c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)
    assert res.index("Adam") < res.index("Zola")
    assert "2 / 6" in res  # Adam : 1 bonne réponse sur 3 questions à 2 pts
    # Le tiers-temps par défaut est retenu.
    assert 'value="5"' in c.get("/epreuves/nouvelle").get_data(as_text=True)


def test_reconnexion(prof):
    app, c, t, eid, code = prof
    entrer(app, code, "Adam Léa")
    with app.app_context():
        from commun import db
        cid = db().execute("SELECT id FROM copies").fetchone()[0]
    c.post(f"/copies/{cid}/debloquer", data={"csrf": t})
    reprise = code_retour(app)
    # Sans le code, un camarade ne peut pas prendre la copie.
    _, _, r = entrer(app, code, "Adam Léa", reprise="0000" if reprise != "0000" else "1111")
    assert r.status_code == 200
    nouveau, _, r = entrer(app, code, "Adam Léa", reprise=reprise)
    assert r.headers["Location"].endswith("/copie")
    assert copie_db(app, "Adam")["revenu"] == 1
    assert "revenu" in c.get(f"/epreuves/{eid}/suivi").get_data(as_text=True)
    # Le code est le même pour tous, mais ne sert qu'aux élèves autorisés.
    entrer(app, code, "Zola Émile")
    c.post(f"/copies/{copie_db(app, 'Zola')['id']}/debloquer", data={"csrf": t})
    assert code_retour(app) == reprise


def code_retour(app):
    from commun import db
    with app.app_context():
        return db().execute("SELECT code_retour FROM epreuves").fetchone()[0]


def test_epreuve_d_un_autre_prof(prof):
    app, c, t, eid, code = prof
    autre = app.test_client()
    inscrire(autre, "x@ecole.be")
    assert autre.get(f"/epreuves/{eid}").status_code == 404
    assert autre.get(f"/epreuves/{eid}/resultats").status_code == 404
    assert autre.post(f"/epreuves/{eid}/lancer", data={"csrf": csrf(autre, "/banques")}).status_code == 404


def test_eleve_hors_classe_refuse(prof):
    app, c, t, eid, code = prof
    el = app.test_client()
    tok = re.search(r'name="csrf" value="(\w+)"', el.get(f"/e/{code}").get_data(as_text=True)).group(1)
    r = el.post(f"/e/{code}", data={"csrf": tok, "eleve": "999"})
    assert "Choisis ton nom" in el.get(f"/e/{code}").get_data(as_text=True) or r.status_code == 200


def copie_db(app, nom):
    from commun import db
    with app.app_context():
        return db().execute("SELECT c.* FROM copies c JOIN eleves e ON e.id = c.eleve_id WHERE e.nom = ?",
                            (nom,)).fetchone()


def test_resultats_seulement_copies_fermees(prof):
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    res = c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)
    assert "/ 6" not in res and "la note apparaîtra" in res
    adam.post(f"/e/{code}/rendre", data={"csrf": ta})
    assert "0 / 6" in c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)


def test_penalite_sortie(prof, monkeypatch):
    import epreuves
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    contenu = json.loads(copie_db(app, "Adam")["contenu"])
    justes = {f"q{i}": str([ch["correct"] for ch in q["choix"]].index(1)) for i, q in enumerate(contenu)}
    adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, **justes})  # 6 / 6
    maintenant = time.time()
    monkeypatch.setattr(epreuves.time, "time", lambda: maintenant)
    adam.post(f"/e/{code}/sortie", data={"csrf": ta})
    assert "hors de la page" in c.get(f"/epreuves/{eid}/suivi").get_data(as_text=True)
    monkeypatch.setattr(epreuves.time, "time", lambda: maintenant + 150)  # 150 s sur 600 = -25 %
    adam.post(f"/e/{code}/retour", data={"csrf": ta})
    adam.post(f"/e/{code}/rendre", data={"csrf": ta, **justes})
    res = c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)
    assert "4,5 / 6" in res and "150 s hors de la page" in res
    cid = copie_db(app, "Adam")["id"]
    c.post(f"/copies/{cid}/penalite", data={"csrf": t})
    assert "6 / 6" in c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)
    # Même une sortie courte (notification) compte.
    zola, tz, _ = entrer(app, code, "Zola Émile")
    zola.post(f"/e/{code}/sortie", data={"csrf": tz})
    monkeypatch.setattr(epreuves.time, "time", lambda: maintenant + 153)
    zola.post(f"/e/{code}/retour", data={"csrf": tz})
    assert copie_db(app, "Zola")["temps_dehors"] == 3


def test_reprise_apres_incident(prof):
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "q0": "1"})
    c.post(f"/epreuves/{eid}/terminer", data={"csrf": t})
    assert "copie est rendue" in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "tous": "1", "minutes": "5"})
    page = adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert "Temps restant" in page
    # La reprise ne libère pas le nom : un camarade ne peut pas le prendre.
    assert not re.search(r'<option value="\d+" >Adam Léa', app.test_client().get(f"/e/{code}").get_data(as_text=True))
    # Depuis un autre appareil (session perdue) : code de reprise donné par le prof.
    c.post(f"/copies/{copie_db(app, 'Adam')['id']}/debloquer", data={"csrf": t})
    autre, _, r = entrer(app, code, "Adam Léa", reprise=code_retour(app))
    assert r.headers["Location"].endswith("/copie")
    assert json.loads(copie_db(app, "Adam")["reponses"]) == {"0": [1]}  # réponses gardées


def test_rattrapage(prof):
    app, c, t, eid, code = prof
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    c.post(f"/epreuves/{eid}/terminer", data={"csrf": t})
    from commun import db
    with app.app_context():
        eleve = db().execute("SELECT id FROM eleves WHERE nom = 'Zola'").fetchone()[0]
    # Un élève non concerné ne peut pas entrer.
    assert "Cette épreuve est terminée" in app.test_client().get(f"/e/{code}").get_data(as_text=True)
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "eleves": str(eleve), "minutes": "12"})
    assert "rattrapage ouvert" in c.get(f"/epreuves/{eid}/suivi").get_data(as_text=True)
    zola, tz, r = entrer(app, code, "Zola Émile")
    page = zola.get(f"/e/{code}/copie").get_data(as_text=True)
    restant = int(re.search(r'data-restant="(\d+)"', page).group(1))
    assert 700 < restant <= 720  # le temps part à l'arrivée de l'élève


def test_correctifs_audit(prof, monkeypatch):
    import epreuves
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    debut = time.time()
    monkeypatch.setattr(epreuves.time, "time", lambda: debut)
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    # « ² » ne fait plus planter l'enregistrement.
    assert adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "q0": "²"}).status_code == 204
    # Un vieil onglet n'efface pas les réponses des autres questions.
    adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "questions": ["0", "1"], "q0": "1", "q1": "2"})
    adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "questions": "0", "q0": "0"})
    assert json.loads(copie_db(app, "Adam")["reponses"]) == {"0": [0], "1": [2]}
    # Une reprise pendant l'épreuve ne raccourcit pas le temps.
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "tous": "1", "minutes": "2"})
    assert copie_db(app, "Adam")["fin_perso"] == debut + 600
    # « Tous » n'ouvre pas de rattrapage pour l'absent.
    assert "rattrapage" not in c.get(f"/epreuves/{eid}/suivi").get_data(as_text=True)
    # Sortie puis copie rendue : la pénalité s'arrête à la remise.
    adam.post(f"/e/{code}/sortie", data={"csrf": ta})
    monkeypatch.setattr(epreuves.time, "time", lambda: debut + 60)
    adam.post(f"/e/{code}/rendre", data={"csrf": ta, "sans_reponses": "1"})
    monkeypatch.setattr(epreuves.time, "time", lambda: debut + 500)
    assert "60 s hors de la page" in c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)
    # Retardataire sans tiers-temps après le temps commun : refusé (rattrapage).
    monkeypatch.setattr(epreuves.time, "time", lambda: debut + 650)
    zola, _, r = entrer(app, code, "Zola Émile")
    assert r.status_code == 200 and copie_db(app, "Zola") is None


def test_nouveau_code_avant_lancement(prof):
    app, c, t, eid, code = prof
    entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/nouveau-code", data={"csrf": t})
    assert copie_db(app, "Adam") is None
    assert "aucune épreuve" in app.test_client().get(f"/e/{code}", follow_redirects=True).get_data(as_text=True)


def test_retrait_export_et_note_en_direct(prof):
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    contenu = json.loads(copie_db(app, "Adam")["contenu"])
    justes = {f"q{i}": str([ch["correct"] for ch in q["choix"]].index(1)) for i, q in enumerate(contenu)}
    adam.post(f"/e/{code}/rendre", data={"csrf": ta, **justes})
    assert "6 / 6" in c.get(f"/epreuves/{eid}/suivi").get_data(as_text=True)  # note visible en direct
    cid = copie_db(app, "Adam")["id"]
    c.post(f"/copies/{cid}/retrait", data={"csrf": t, "retrait": "1,5"})
    assert "4,5 / 6" in c.get(f"/epreuves/{eid}/resultats").get_data(as_text=True)
    c.post(f"/copies/{cid}/retrait", data={"csrf": t, "zero": "1"})
    assert "Ta note : <strong>0 / 6" in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    c.post(f"/copies/{cid}/retrait", data={"csrf": t, "retrait": "abc"})
    assert copie_db(app, "Adam")["retrait"] == 6
    c.post(f"/copies/{cid}/retrait", data={"csrf": t, "retrait": ""})
    r = c.get(f"/epreuves/{eid}/notes.csv")
    texte = r.data.decode("utf-8-sig")
    assert r.mimetype == "text/csv" and texte.splitlines()[0].startswith("Classe;Nom")
    assert ";Adam;Léa;" in texte and ";6;6;20;" in texte
    assert "Zola" in texte and "pas encore entré" in texte
    assert app.test_client().get(f"/epreuves/{eid}/notes.csv").status_code == 302


def test_correctifs_retour_et_export(prof, monkeypatch):
    import epreuves
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    zola, tz, _ = entrer(app, code, "Zola Émile")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    c.post(f"/copies/{copie_db(app, 'Adam')['id']}/debloquer", data={"csrf": t})
    retour = code_retour(app)
    # Zola n'est pas autorisé : le bon code ne lui sert à rien.
    el = app.test_client()
    tok = re.search(r'name="csrf" value="(\w+)"', el.get(f"/e/{code}").get_data(as_text=True)).group(1)
    el.post(f"/e/{code}", data={"csrf": tok, "eleve": str(copie_db(app, "Zola")["eleve_id"]), "code_retour": retour})
    assert copie_db(app, "Zola")["revenu"] == 0
    # Adam sort (tablette plantée), revient sur un autre appareil en cochant le tiers-temps : ni pénalité ni tiers-temps gagné.
    adam.post(f"/e/{code}/sortie", data={"csrf": ta})
    autre, to, r = entrer(app, code, "Adam Léa", tt=True, reprise=retour)
    assert r.headers["Location"].endswith("/copie")
    autre.post(f"/e/{code}/retour", data={"csrf": to})
    cop = copie_db(app, "Adam")
    assert cop["temps_dehors"] == 0 and cop["tiers_temps"] == 0
    # L'autorisation expire au bout de 10 minutes.
    c.post(f"/copies/{copie_db(app, 'Zola')['id']}/debloquer", data={"csrf": t})
    plus_tard = time.time() + epreuves.RETOUR_VALABLE + 1
    monkeypatch.setattr(epreuves.time, "time", lambda: plus_tard)
    el = app.test_client()
    page = el.get(f"/e/{code}").get_data(as_text=True)
    tok = re.search(r'name="csrf" value="(\w+)"', page).group(1)
    zid = str(copie_db(app, "Zola")["eleve_id"])
    r = el.post(f"/e/{code}", data={"csrf": tok, "eleve": zid, "code_retour": retour})
    assert r.status_code == 200 and copie_db(app, "Zola")["revenu"] == 0


def test_export_securise(prof):
    app, c, t, eid, code = prof
    from commun import db
    with app.app_context():
        db().execute("UPDATE eleves SET nom = '=HYPERLINK(\"x\")' WHERE nom = 'Zola'")
        db().execute("UPDATE epreuves SET titre = 'Contrôle sur l''œuvre'")
        db().commit()
    r = c.get(f"/epreuves/{eid}/notes.csv")
    r.headers["Content-Disposition"].encode("latin-1")  # sinon gunicorn plante
    assert "'=HYPERLINK" in r.data.decode("utf-8-sig")
    autre = app.test_client()
    inscrire(autre, "y@ecole.be")
    tok = csrf(autre, "/banques")
    assert autre.get(f"/epreuves/{eid}/notes.csv").status_code == 404
    entrer(app, code, "Adam Léa")
    cid = copie_db(app, "Adam")["id"]
    assert autre.post(f"/copies/{cid}/retrait", data={"csrf": tok, "retrait": "1"}).status_code == 404
    assert autre.post(f"/copies/{cid}/debloquer", data={"csrf": tok}).status_code == 404


def test_note_cachee_et_corrige(prof):
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    adam.post(f"/e/{code}/rendre", data={"csrf": ta})
    fin = adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert "Ta note" in fin and "Corrigé</h2>" not in fin and "recharge la page" in fin
    c.post(f"/epreuves/{eid}/basculer/note_visible", data={"csrf": t})
    c.post(f"/epreuves/{eid}/basculer/corrige", data={"csrf": t})
    # L'élève rescanne le QR : il retombe sur sa page de fin, sans note mais avec le corrigé.
    fin = adam.get(f"/e/{code}", follow_redirects=True).get_data(as_text=True)
    assert "Ta note" not in fin and "Le prof te donnera ta note" in fin
    assert "Corrigé</h2>" in fin and "(ta réponse)" not in fin and "✔" in fin and " / 2" not in fin
    c.post(f"/epreuves/{eid}/basculer/corrige", data={"csrf": t})
    assert "Corrigé</h2>" not in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert c.post(f"/epreuves/{eid}/basculer/titre", data={"csrf": t}).status_code == 404
    autre = app.test_client()
    inscrire(autre, "x@ecole.be")
    assert autre.post(f"/epreuves/{eid}/basculer/corrige", data={"csrf": csrf(autre, "/banques")}).status_code == 404


def test_migration_ajoute_les_colonnes(tmp_path):
    import sqlite3
    with sqlite3.connect(tmp_path / "qcm.db") as db:
        db.execute("CREATE TABLE epreuves (id INTEGER PRIMARY KEY, prof_id INTEGER, banque_id INTEGER, titre TEXT, "
                   "nb_questions INTEGER, duree INTEGER, tiers_temps INTEGER, duree_tt INTEGER, penalite INTEGER, "
                   "code TEXT, statut TEXT, debut REAL, fin REAL, cree REAL, code_retour TEXT)")
    creer_app(tmp_path)
    with sqlite3.connect(tmp_path / "qcm.db") as db:
        cols = {r[1] for r in db.execute("PRAGMA table_info(epreuves)")}
    assert {"note_visible", "corrige"} <= cols


def test_pas_de_reprise_ni_corrige_en_marge(prof, monkeypatch):
    app, c, t, eid, code = prof
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    c.post(f"/epreuves/{eid}/basculer/corrige", data={"csrf": t})
    # Fin du temps sans rendre : pendant la marge de 10 s, pas de corrigé.
    debut = time.time()
    monkeypatch.setattr(time, "time", lambda: debut + 10 * 60 + 3)
    assert "Corrigé</h2>" not in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    monkeypatch.setattr(time, "time", lambda: debut + 10 * 60 + 30)
    assert "Corrigé</h2>" in adam.get(f"/e/{code}/copie").get_data(as_text=True)
    # Corrigé ouvert : reprise refusée.
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "tous": "1", "minutes": "5"})
    assert copie_db(app, "Adam")["fin_perso"] is None


def test_matieres_profil_et_intitule(prof):
    app, c, t, eid, code = prof
    assert "Maths · Contrôle" in app.test_client().get(f"/e/{code}").get_data(as_text=True)
    # Profil : matières (sans doublon) et nom ; mauvais mot de passe actuel refusé.
    c.post("/profil", data={"csrf": t, "action": "infos", "nom": "Simon", "matieres": "Maths, Physique ; maths"})
    page = c.get("/epreuves/nouvelle").get_data(as_text=True)
    assert "<option >Maths</option>" in page and "<option >Physique</option>" in page and page.count("<option >") == 2
    assert "Mot de passe actuel incorrect" in c.post("/profil", data={"csrf": t, "action": "mdp", "actuel": "faux",
                                                                     "mdp": "nouveaumdp1"}, follow_redirects=True).get_data(as_text=True)
    c.post("/profil", data={"csrf": t, "action": "mdp", "actuel": "motdepasse1", "mdp": "nouveaumdp1"})
    # Matière hors du profil refusée ; thème vide = juste la matière.
    bid = re.search(r'value="(\d+)"', page).group(1)
    cid = re.search(r'name="classes" value="(\d+)"', page).group(1)
    base = {"csrf": t, "banque": bid, "nb_questions": "3", "duree": "10", "classes": [cid]}
    assert "Choisis la matière" in c.post("/epreuves/nouvelle", data={**base, "matiere": "Latin"}).get_data(as_text=True)
    r = c.post("/epreuves/nouvelle", data={**base, "matiere": "Physique", "titre": ""})
    assert "<h1>Physique</h1>" in c.get(r.headers["Location"]).get_data(as_text=True)


def test_dupliquer_epreuve(prof):
    app, c, t, eid, code = prof
    page = c.get(f"/epreuves/nouvelle?depuis={eid}").get_data(as_text=True)
    assert "Épreuve dupliquée" in page and 'value="Contrôle"' in page
    assert re.search(r'name="classes" value="\d+" checked', page) and re.search(r'name="tiers_temps" value="1" id="tiers_temps" checked', page)
    autre = app.test_client()
    inscrire(autre, "x@ecole.be")
    assert autre.get(f"/epreuves/nouvelle?depuis={eid}").status_code == 404


def test_export_banque_puis_import(prof):
    from app import lire_markdown
    app, c, t, eid, code = prof
    bid = c.post("/banques", data={"csrf": t, "nom": "Été"}).headers["Location"].rsplit("/", 1)[1]
    c.post(f"/banques/{bid}/questions/nouvelle", data={"csrf": t, "enonce": "Question 1 : lesquelles ?\r\n- [x] piège 2**3 __init__\r\n```\r\nx vaut {2 pts}",
           "points": "1,5", "multiple": "1", "partiel": "1", "choix": ["a", "b", "c"], "correct": ["0", "2"]})
    c.post(f"/banques/{bid}/questions/nouvelle", data={"csrf": t, "enonce": "Une seule ?", "points": "2",
           "multiple": "1", "choix": ["oui", "non"], "correct": ["0"]})
    r = c.get(f"/banques/{bid}/export.md")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    questions, erreurs = lire_markdown(r.get_data(as_text=True))
    assert not erreurs and len(questions) == 2
    q1, q2 = questions
    assert q1["points"] == 1.5 and q1["multiple"] and q1["partiel"] and [x for _, x in q1["choix"]] == [1, 0, 1]
    visible = q1["enonce"].replace("\u200b", "")
    assert visible == "Question 1 : lesquelles ?\n- [x] piège 2**3 __init__\n```\nx vaut {2 pts}", visible
    assert q2["multiple"] and not q2["partiel"] and q2["points"] == 2
    autre = app.test_client()
    inscrire(autre, "x@ecole.be")
    assert autre.get(f"/banques/{bid}/export.md").status_code == 404


def test_correctifs_parcours(prof):
    app, c, t, eid, code = prof
    el, te, _ = entrer(app, code, "Adam")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    # Enregistrements automatiques sur une épreuve disparue : pas comptés comme essais (pas de 429 pour la classe).
    for _ in range(70):
        assert el.post("/e/999999/enregistrer", data={"csrf": te}).status_code == 404
    assert el.get(f"/e/{code}").status_code != 429
    # Pages d'erreur en français, avec un lien.
    page = el.get("/e/999999/copie/inconnue").get_data(as_text=True)
    assert "Oups" in page and "/rejoindre" in page
    # Classe ou élève non supprimables pendant l'épreuve.
    cid = re.search(r'/classes/(\d+)', c.get("/classes").get_data(as_text=True)).group(1)
    c.post(f"/classes/{cid}/supprimer", data={"csrf": t})
    assert "Impossible pendant l" in c.get(f"/classes/{cid}").get_data(as_text=True)
    # Doublons dans une même liste collée, et liste sans élève.
    c.post(f"/classes/{cid}", data={"csrf": t, "liste": "Martin ; Léo\nmartin ; léo"})
    from commun import db
    with app.app_context():
        assert db().execute("SELECT COUNT(*) FROM eleves WHERE nom LIKE 'martin'").fetchone()[0] == 1
    c.post(f"/classes/{cid}", data={"csrf": t, "liste": "Nom\tPrénom"})
    assert "Aucun élève trouvé" in c.get(f"/classes/{cid}").get_data(as_text=True)
    # Après la fin, le code reste affiché tant qu'un rattrapage est ouvert.
    c.post(f"/epreuves/{eid}/terminer", data={"csrf": t})
    assert 'class="code"' not in c.get(f"/epreuves/{eid}").get_data(as_text=True)
    zola = re.search(r'name="eleves" value="(\d+)"', c.get(f"/epreuves/{eid}").get_data(as_text=True))
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "eleves": zola.group(1), "minutes": "10"})
    assert 'class="code"' in c.get(f"/epreuves/{eid}").get_data(as_text=True)


def test_classe_vide_refusee(prof):
    app, c, t, eid, code = prof
    cid = c.post("/classes", data={"csrf": t, "nom": "Vide"}).headers["Location"].rsplit("/", 1)[1]
    page = c.post("/epreuves/nouvelle", data={"csrf": t, "matiere": "Maths", "banque": "1", "nb_questions": "1",
                  "duree": "10", "classes": [cid]}).get_data(as_text=True)
    assert "aucun élève" in page


def test_modifs_simon(prof):
    from app import lire_liste, lire_markdown
    app, c, t, eid, code = prof
    # Listes d'élèves : espace, capitales, virgule ; 3 mots sans capitales refusés.
    eleves, erreurs = lire_liste("Dupont Marie\nDE SMET Lucas\nLéa MARTIN\nVan Damme Jean\nZola, Émile")
    assert eleves == [("Dupont", "Marie"), ("DE SMET", "Lucas"), ("MARTIN", "Léa"), ("Zola", "Émile")]
    assert erreurs == ["Van Damme Jean"]
    # 4 réponses au maximum.
    _, err = lire_markdown("## Q ?\n- [x] a\n- [ ] b\n- [ ] c\n- [ ] d\n- [ ] e")
    assert err and "4 réponses au maximum" in err[0]
    # Nombre de questions par défaut : 20, réglable dans le profil.
    nb = re.compile(r'name="nb_questions"[^>]*value="(\d+)"')
    assert nb.search(c.get("/epreuves/nouvelle").get_data(as_text=True)).group(1) == "5"  # 20 plafonné à la banque (5)
    c.post("/profil", data={"csrf": t, "action": "infos", "nom": "Prof", "matieres": "Maths", "nb_defaut": "3"})
    assert nb.search(c.get("/epreuves/nouvelle").get_data(as_text=True)).group(1) == "3"
    assert "[NOMBRE]" in c.get("/banques/1/importer").get_data(as_text=True)
    # Brouillon incomplet : enregistré, listé, rouvert pré-rempli, supprimé à la création.
    r = c.post("/epreuves/nouvelle", data={"csrf": t, "action": "brouillon", "matiere": "Maths", "titre": "Pas fini"})
    assert r.status_code == 302
    liste = c.get("/epreuves").get_data(as_text=True)
    assert "Brouillons" in liste and "Maths · Pas fini" in liste
    bid = re.search(r"brouillon=(\d+)", liste).group(1)
    page = c.get(f"/epreuves/nouvelle?brouillon={bid}").get_data(as_text=True)
    assert 'value="Pas fini"' in page and f'name="brouillon" value="{bid}"' in page
    c.post("/epreuves/nouvelle", data={"csrf": t, "brouillon": bid, "matiere": "Maths", "titre": "Fini", "banque": "1",
           "nb_questions": "2", "duree": "10", "classes": ["1"]})
    assert "Brouillons" not in c.get("/epreuves").get_data(as_text=True)
    # Connexion par le nom (unique) ou par l'adresse.
    c.post("/deconnexion", data={"csrf": t})
    t2 = csrf(c)
    assert c.post("/connexion", data={"csrf": t2, "email": "prof", "mdp": "motdepasse1"}).status_code == 302
    c.post("/deconnexion", data={"csrf": csrf(c, "/profil")})
    assert c.post("/connexion", data={"csrf": csrf(c), "email": "P@ecole.be", "mdp": "motdepasse1"}).status_code == 302


def test_revue_import_et_connexion(prof):
    from app import lire_liste, lire_markdown
    app, c, t, eid, code = prof
    q, err = lire_markdown("```markdown\n## 1. Capitale ?\n- [x] A) Paris\n- [ ] B) Lyon\n\n## Q2 : Président ?\n- [x] D. Trump\n- [ ] Obama\n```")
    assert not err and q[0]["enonce"] == "Capitale ?" and q[0]["choix"][0][0] == "Paris"
    assert q[1]["enonce"] == "Président ?" and q[1]["choix"][0][0] == "D. Trump"
    assert lire_markdown("## 1789 est l'année ?\n- [x] oui\n- [ ] non")[0][0]["enonce"] == "1789 est l'année ?"
    assert lire_liste("DUPONT Marie 2")[1] == ["DUPONT Marie 2"]
    # Brouillon et dupliquer avec un identifiant bizarre : pas d'erreur 500.
    assert c.get("/epreuves/nouvelle?brouillon=²").status_code == 200
    assert c.get("/epreuves/nouvelle?depuis=99999999999999999999999").status_code == 200
    # Nom avec majuscule accentuée ; compteur d'essais commun au nom et à l'adresse.
    c.post("/profil", data={"csrf": t, "action": "infos", "nom": "Élodie Dupont", "matieres": "Maths"})
    c.post("/deconnexion", data={"csrf": t})
    for _ in range(10):
        c.post("/connexion", data={"csrf": csrf(c), "email": "p@ecole.be", "mdp": "mauvais"})
    r = c.post("/connexion", data={"csrf": csrf(c), "email": "élodie dupont", "mdp": "motdepasse1"})
    assert r.status_code == 200 and "Trop d" in r.get_data(as_text=True)


def test_connexion_nom_accentue(tmp_path):
    app = creer_app(tmp_path)
    c = app.test_client()
    t = csrf(c, "/inscription")
    c.post("/inscription", data={"csrf": t, "email": "e@x.be", "nom": "Élodie  Dupont", "matieres": "Maths", "mdp": "motdepasse1"})
    c.post("/deconnexion", data={"csrf": csrf(c, "/profil")})
    assert c.post("/connexion", data={"csrf": csrf(c), "email": "élodie dupont", "mdp": "motdepasse1"}).status_code == 302


def test_preparee_ouverte_lancee_archivee(tmp_path):
    app = creer_app(tmp_path)
    c = app.test_client()
    inscrire(c, "p@ecole.be")
    t = csrf(c, "/classes")
    cid = c.post("/classes", data={"csrf": t, "nom": "3e B"}).headers["Location"].rsplit("/", 1)[1]
    c.post(f"/classes/{cid}", data={"csrf": t, "liste": "Zola ; Émile"})
    bid = c.post("/banques", data={"csrf": t, "nom": "Maths"}).headers["Location"].rsplit("/", 1)[1]
    c.post(f"/banques/{bid}/questions/nouvelle", data={"csrf": t, "enonce": "Q", "points": "1", "multiple": "0",
           "choix": ["a", "b"], "correct": ["0"]})
    eid = c.post("/epreuves/nouvelle", data={"csrf": t, "matiere": "Maths", "banque": bid, "nb_questions": "1",
                 "duree": "10", "classes": [cid]}).headers["Location"].rsplit("/", 1)[1]
    from commun import db
    with app.app_context():
        code = db().execute("SELECT code FROM epreuves").fetchone()[0]
    # Préparée : code inactif, lancement refusé tant qu'elle n'est pas ouverte, pas de « Dupliquer » sur sa page.
    el = app.test_client()
    assert el.get(f"/e/{code}").status_code == 302
    page = c.get(f"/epreuves/{eid}").get_data(as_text=True)
    assert "Ouvrir aux élèves" in page and "Dupliquer" not in page
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    with app.app_context():
        assert db().execute("SELECT debut FROM epreuves").fetchone()[0] is None
    c.post(f"/epreuves/{eid}/ouvrir-aux-eleves", data={"csrf": t})
    assert "Zola" in el.get(f"/e/{code}").get_data(as_text=True)
    assert "Dupliquer" in c.get("/epreuves").get_data(as_text=True)
    # Archivée : rien n'est effacé, l'épreuve passe dans les archives et se referme ; on peut la ressortir.
    c.post(f"/epreuves/{eid}/archiver", data={"csrf": t})
    liste = c.get("/epreuves").get_data(as_text=True)
    assert "Archives (1)" in liste
    assert "Cette épreuve est terminée" in el.get(f"/e/{code}").get_data(as_text=True)
    c.post(f"/epreuves/{eid}/archiver", data={"csrf": t})
    assert "Archives" not in c.get("/epreuves").get_data(as_text=True)
    assert c.post(f"/epreuves/{eid}/supprimer", data={"csrf": t}).status_code in (404, 405)


def test_numeros_alphabetiques_et_ordre_prenom(prof):
    app, c, t, eid, code = prof
    from commun import db
    cid = 1
    c.post(f"/classes/{cid}", data={"csrf": t, "liste": "Martin ; Chloé\nBernard ; Hugo"})
    with app.app_context():
        assert [r[0] for r in db().execute("SELECT nom FROM eleves WHERE classe_id = 1 ORDER BY numero")] == \
            ["Adam", "Bernard", "Martin", "Zola"]
    # Prénom puis nom, retenu pour la suite et pour l'affichage.
    c.post(f"/classes/{cid}", data={"csrf": t, "ordre": "prenom", "liste": "Lucas Dubois\nAnne DE SMET"})
    with app.app_context():
        noms = {(r[0], r[1]) for r in db().execute("SELECT nom, prenom FROM eleves")}
        assert ("Dubois", "Lucas") in noms and ("DE SMET", "Anne") in noms
    page = c.get(f"/classes/{cid}").get_data(as_text=True)
    assert 'value="prenom" checked' in page and page.index("<th scope=\"col\">Prénom") < page.index("<th scope=\"col\">Nom")


def test_migration_numeros_par_classe(tmp_path):
    import sqlite3
    creer_app(tmp_path)
    with sqlite3.connect(tmp_path / "qcm.db") as d:  # ancienne table : numéros uniques pour tout le prof
        d.executescript("""DROP TABLE eleves;
            CREATE TABLE eleves (id INTEGER PRIMARY KEY, prof_id INTEGER NOT NULL REFERENCES profs ON DELETE CASCADE,
              classe_id INTEGER NOT NULL REFERENCES classes ON DELETE CASCADE, nom TEXT NOT NULL, prenom TEXT NOT NULL,
              numero INTEGER NOT NULL, UNIQUE (prof_id, numero));
            INSERT INTO profs (id, email, nom, mdp) VALUES (1, 'a@b.c', 'A', 'x');
            INSERT INTO classes VALUES (1, 1, '3A');
            INSERT INTO classes VALUES (2, 1, '3B');
            INSERT INTO eleves VALUES (1, 1, 1, 'Zola', 'É', 1), (2, 1, 1, 'Adam', 'L', 2), (3, 1, 2, 'Moi', 'M', 3);
            INSERT INTO epreuves (id, prof_id, titre, nb_questions, duree, code, cree) VALUES (1, 1, '', 1, 60, '123456', 0);
            INSERT INTO copies (epreuve_id, eleve_id, jeton, contenu) VALUES (1, 1, 'j', '[]');""")
    creer_app(tmp_path)
    with sqlite3.connect(tmp_path / "qcm.db") as d:
        assert d.execute("SELECT nom, numero FROM eleves ORDER BY classe_id, numero").fetchall() == \
            [("Adam", 1), ("Zola", 2), ("Moi", 1)]
        assert d.execute("SELECT COUNT(*) FROM copies").fetchone()[0] == 1  # les copies ont survécu


def test_cloture_du_compte(prof, capsys):
    app, c, t, eid, code = prof
    r = c.post("/profil/cloturer", data={"csrf": t, "mdp": "motdepasse1"})
    assert "Coche la case" in c.get("/profil").get_data(as_text=True)
    c.post("/profil/cloturer", data={"csrf": t, "mdp": "faux", "compris": "1"})
    assert "Mot de passe incorrect" in c.get("/profil").get_data(as_text=True)
    capsys.readouterr()
    c.post("/profil/cloturer", data={"csrf": t, "mdp": "motdepasse1", "compris": "1"})
    lien = re.search(r"http://localhost(/cloturer/\S+)", capsys.readouterr().out).group(1)
    page = c.get(lien).get_data(as_text=True)
    assert "Supprimer définitivement mon compte" in page and "1 épreuve" in page
    from commun import db
    with app.app_context():
        assert db().execute("SELECT COUNT(*) FROM profs").fetchone()[0] == 1  # rien d'effacé avant le clic
    c.post(lien, data={"csrf": csrf(c, lien)})
    with app.app_context():
        assert db().execute("SELECT COUNT(*) FROM profs").fetchone()[0] == 0
        assert db().execute("SELECT COUNT(*) FROM eleves").fetchone()[0] == 0
    assert c.get("/classes").status_code == 302
    assert "plus valable" in c.get(lien, follow_redirects=True).get_data(as_text=True)


def test_reprise_protegee_et_sauvegarde(prof):
    """Revue : pendant une reprise, ni archivage ni suppression ; rattrapage annulé à l'archivage ; rechargement ≠ sortie."""
    app, c, t, eid, code = prof
    from commun import db
    adam, ta, _ = entrer(app, code, "Adam Léa")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "questions": ["0"], "q0": "1"})
    adam.post(f"/e/{code}/enregistrer", data={"csrf": ta, "questions": ["1"], "q1": "2"})
    assert json.loads(copie_db(app, "Adam")["reponses"]) == {"0": [1], "1": [2]}
    # Rechargement : sortie puis retour immédiat, pas compté.
    adam.post(f"/e/{code}/sortie", data={"csrf": ta}); adam.post(f"/e/{code}/retour", data={"csrf": ta})
    assert copie_db(app, "Adam")["nb_sorties"] == 0
    c.post(f"/epreuves/{eid}/terminer", data={"csrf": t})
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "tous": "1", "minutes": "5"})
    c.post(f"/epreuves/{eid}/archiver", data={"csrf": t})
    c.post("/classes/1/supprimer", data={"csrf": t})
    with app.app_context():
        assert db().execute("SELECT archivee FROM epreuves").fetchone()[0] == 0
        assert db().execute("SELECT COUNT(*) FROM classes").fetchone()[0] == 1
        db().execute("UPDATE copies SET fin_perso = 1")  # reprise finie
        zola = db().execute("SELECT id FROM eleves WHERE nom = 'Zola'").fetchone()[0]
        db().commit()
    c.post(f"/epreuves/{eid}/ouvrir", data={"csrf": t, "eleves": str(zola), "minutes": "12"})
    c.post(f"/epreuves/{eid}/archiver", data={"csrf": t})
    with app.app_context():
        assert db().execute("SELECT archivee FROM epreuves").fetchone()[0] == 1
        assert db().execute("SELECT COUNT(*) FROM copies").fetchone()[0] == 1  # rattrapage pas commencé annulé
    assert "Cette épreuve est terminée" in app.test_client().get(f"/e/{code}").get_data(as_text=True)


def test_revue_import_ia_et_listes():
    """Revue : bonnes réponses jamais faussées en silence, listes Excel dans l'ordre de leur en-tête."""
    from app import lire_markdown, ecrire_markdown, lire_liste
    # Question sans « ## » après la précédente : une question à part, pas fusionnée.
    qs, err = lire_markdown("## A ?\n- [x] a\n- [ ] b\nQuestion 2 : B ?\n- [ ] c\n- [x] d")
    assert not err and [q["enonce"] for q in qs] == ["A ?", "B ?"]
    # « # commentaire » dans du code : pas un titre.
    qs, err = lire_markdown("## Que affiche ce code ?\n```python\n# calcul\nprint(6)\n```\n- [x] 6\n- [ ] 23")
    assert not err and qs[0]["enonce"].startswith("Que affiche ce code ?")
    # Marques d'IA retirées, cases et puces variées, réponse sans case signalée.
    qs, err = lire_markdown("## C ?\n- [x] Paris ✅\n• [ ] *Lyon* ❌\n- [ ] Lille (incorrect)")
    assert not err and [c[0] for c in qs[0]["choix"]] == ["Paris", "Lyon", "Lille"]
    assert lire_markdown("## C ?\n- [x] Paris\n- Lyon\n- [ ] Lille")[1]
    qs, _ = lire_markdown("## V ? {2 pts} {plusieurs}\n- [x] a\n- [x] b\n- [ ] c\n\n## Corrigé\n1. a")
    assert len(qs) == 1 and qs[0]["points"] == 2 and qs[0]["multiple"]
    # Aller-retour : numéros en tête d'énoncé et lettres des réponses gardés, sans caractère invisible.
    md = ecrire_markdown("B", [{"id": 1, "enonce": "1. Liste {2 pts}", "points": 1, "multiple": 0, "partiel": 0, "montrees": None}],
                         {1: [{"texte": "A) un", "correct": 1}, {"texte": "B) deux", "correct": 0}]})
    qs, err = lire_markdown(md)
    assert not err and qs[0]["enonce"] == "1. Liste {2 pts}" and [c[0] for c in qs[0]["choix"]] == ["A) un", "B) deux"]
    assert lire_liste("Prénom\tNom\tClasse\nMarie\tDupont\t3A")[0] == [("Dupont", "Marie")]
    assert lire_liste("Marie ; DUPONT")[0] == [("DUPONT", "Marie")]
