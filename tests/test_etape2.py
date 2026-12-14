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
    r = c.post("/epreuves/nouvelle", data={"csrf": t, "titre": "Contrôle", "banque": bid, "nb_questions": "3",
               "duree": "10", "classes": [cid], "tiers_temps": "1", "duree_tt": "5", "tt_retenir": "1",
               "penalite": "1"})
    eid = r.headers["Location"].rsplit("/", 1)[1]
    code = re.search(r'class="code">(\d{3}) (\d{3})', c.get(f"/epreuves/{eid}").get_data(as_text=True))
    return app, c, t, eid, code.group(1) + code.group(2)


def entrer(app, code, nom, tt=False, reprise=None):
    el = app.test_client()
    page = el.get(f"/e/{code}").get_data(as_text=True)
    eid = re.search(rf'<option value="(\d+)" >{nom}', page).group(1)
    t = re.search(r'name="csrf" value="(\w+)"', page).group(1)
    r = el.post(f"/e/{code}", data={"csrf": t, "eleve": eid, **({"tiers_temps": "1"} if tt else {}),
                                    **({"code_reprise": reprise} if reprise else {})})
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
    reprise = copie_db(app, "Adam")["code_reprise"]
    # Sans le code, un camarade ne peut pas prendre la copie.
    _, _, r = entrer(app, code, "Adam Léa", reprise="0000" if reprise != "0000" else "1111")
    assert r.status_code == 200
    nouveau, _, r = entrer(app, code, "Adam Léa", reprise=reprise)
    assert r.headers["Location"].endswith("/copie")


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
    # Une sortie de moins de 5 s ne compte pas.
    zola, tz, _ = entrer(app, code, "Zola Émile")
    zola.post(f"/e/{code}/sortie", data={"csrf": tz})
    monkeypatch.setattr(epreuves.time, "time", lambda: maintenant + 153)
    zola.post(f"/e/{code}/retour", data={"csrf": tz})
    assert copie_db(app, "Zola")["temps_dehors"] == 0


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
    autre, _, r = entrer(app, code, "Adam Léa", reprise=copie_db(app, "Adam")["code_reprise"])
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
