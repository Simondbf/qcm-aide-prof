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
    assert limite(e, {"tiers_temps": 0}) == 1600 and limite(e, {"tiers_temps": 1}) == 1800
    assert limite(e | {"fin": 1500}, {"tiers_temps": 1}) == 1500
    assert limite(e | {"debut": None}, {"tiers_temps": 0}) is None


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
               "duree": "10", "classes": [cid], "tiers_temps": "1", "duree_tt": "5", "tt_retenir": "1"})
    eid = r.headers["Location"].rsplit("/", 1)[1]
    code = re.search(r'class="code">(\d{3}) (\d{3})', c.get(f"/epreuves/{eid}").get_data(as_text=True))
    return app, c, t, eid, code.group(1) + code.group(2)


def entrer(app, code, nom, tt=False):
    el = app.test_client()
    page = el.get(f"/e/{code}").get_data(as_text=True)
    eid = re.search(rf'<option value="(\d+)" >{nom}', page).group(1)
    t = re.search(r'name="csrf" value="(\w+)"', page).group(1)
    r = el.post(f"/e/{code}", data={"csrf": t, "eleve": eid, **({"tiers_temps": "1"} if tt else {})})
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
    nouveau, _, r = entrer(app, code, "Adam Léa")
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
