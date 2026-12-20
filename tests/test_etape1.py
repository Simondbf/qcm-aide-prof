import re

import pytest

from app import creer_app, lire_liste, lire_question


class Form(dict):
    def getlist(self, k):
        v = self.get(k, [])
        return v if isinstance(v, list) else [v]


@pytest.fixture
def client(tmp_path):
    app = creer_app(tmp_path)
    app.config["TESTING"] = True
    return app.test_client()


def csrf(client, url="/connexion"):
    return re.search(r'name="csrf" value="(\w+)"', client.get(url).get_data(as_text=True)).group(1)


def inscrire(client, email):
    t = csrf(client, "/inscription")
    return client.post("/inscription", data={"csrf": t, "email": email, "nom": "Prof", "matieres": "Maths", "mdp": "motdepasse1"})


def test_lire_liste():
    eleves, erreurs = lire_liste("Dupont ; Marie\nMartin\tLéo\n\nSeulUnNom\n")
    assert eleves == [("Dupont", "Marie"), ("Martin", "Léo")]
    assert erreurs == ["SeulUnNom"]


def test_lire_question():
    base = {"enonce": "2+2 ?", "points": "0,5", "choix": ["3", "4", "", "5"], "correct": ["1"], "multiple": "0"}
    erreur, q = lire_question(Form(base))
    assert erreur is None and q["points"] == 0.5
    assert q["choix"] == [("3", 0), ("4", 1), ("5", 0)]
    assert lire_question(Form(base | {"correct": ["0", "1"]}))[0]  # 2 justes sur une question à 1 réponse
    assert lire_question(Form(base | {"correct": []}))[0]
    assert lire_question(Form(base | {"points": "abc"}))[0]
    assert lire_question(Form(base | {"choix": ["4"], "correct": ["0"]}))[0]
    ok, q = lire_question(Form(base | {"correct": ["0", "1"], "multiple": "1", "partiel": "1"}))
    assert ok is None and q["partiel"] == 1


def test_csrf_obligatoire(client):
    assert client.post("/inscription", data={"email": "a@b.c", "nom": "A", "mdp": "motdepasse1"}).status_code == 400


def test_parcours_et_isolation(client, tmp_path):
    assert inscrire(client, "a@ecole.be").status_code == 302
    t = csrf(client, "/classes")
    r = client.post("/classes", data={"csrf": t, "nom": "3e B"})
    cid = int(r.headers["Location"].rsplit("/", 1)[1])
    client.post(f"/classes/{cid}", data={"csrf": t, "liste": "Zola ; Émile\nAdam ; Léa"})
    page = client.get(f"/classes/{cid}").get_data(as_text=True)
    assert page.index("Adam") < page.index("Zola")  # ordre alphabétique
    assert re.findall(r'class="numero">(\d+)', page) == ["1", "2"]  # numéros dans l'ordre alphabétique

    r = client.post("/banques", data={"csrf": t, "nom": "Maths"})
    bid = int(r.headers["Location"].rsplit("/", 1)[1])
    client.post(f"/banques/{bid}/questions/nouvelle",
                data={"csrf": t, "enonce": "2+2 ?", "points": "2", "multiple": "0",
                      "choix": ["3", "4"], "correct": ["1"]})
    assert "2 pts" in client.get(f"/banques/{bid}").get_data(as_text=True)

    # Un autre prof ne voit rien du premier.
    autre = client.application.test_client()
    inscrire(autre, "b@ecole.be")
    assert autre.get(f"/classes/{cid}").status_code == 404
    assert autre.get(f"/banques/{bid}").status_code == 404
    assert autre.get("/questions/1").status_code == 404
    t2 = csrf(autre, "/classes")
    assert autre.post(f"/classes/{cid}/supprimer", data={"csrf": t2}).status_code == 404

    # Ses élèves repartent au numéro 1.
    r = autre.post("/classes", data={"csrf": t2, "nom": "4e A"})
    cid2 = int(r.headers["Location"].rsplit("/", 1)[1])
    autre.post(f"/classes/{cid2}", data={"csrf": t2, "liste": "Durand ; Paul"})
    assert re.findall(r'class="numero">(\d+)', autre.get(f"/classes/{cid2}").get_data(as_text=True)) == ["1"]


def test_connexion(client):
    inscrire(client, "a@ecole.be")
    client.post("/deconnexion", data={"csrf": csrf(client, "/banques")})
    assert client.get("/banques").status_code == 302
    t = csrf(client)
    assert client.post("/connexion", data={"csrf": t, "email": "a@ecole.be", "mdp": "mauvais"}).status_code == 200
    assert client.post("/connexion", data={"csrf": t, "email": "A@ecole.be", "mdp": "motdepasse1"}).status_code == 302


def test_image_refusee_si_pas_une_image(client):
    import io
    inscrire(client, "a@ecole.be")
    t = csrf(client, "/banques")
    bid = int(client.post("/banques", data={"csrf": t, "nom": "X"}).headers["Location"].rsplit("/", 1)[1])
    r = client.post(f"/banques/{bid}/questions/nouvelle", content_type="multipart/form-data",
                    data={"csrf": t, "enonce": "?", "points": "1", "multiple": "0", "choix": ["a", "b"],
                          "correct": ["0"], "image": (io.BytesIO(b"<script>"), "x.png")})
    assert "Image refusée" in r.get_data(as_text=True)


def test_mot_de_passe_oublie(client, capsys):
    inscrire(client, "a@ecole.be")
    client.post("/deconnexion", data={"csrf": csrf(client, "/banques")})
    t = csrf(client)
    client.post("/mot-de-passe-oublie", data={"csrf": t, "email": "inconnu@ecole.be"})
    assert "/reinitialiser/" not in capsys.readouterr().out  # rien envoyé à un inconnu
    client.post("/mot-de-passe-oublie", data={"csrf": t, "email": "a@ecole.be"})
    lien = re.search(r"http://localhost(/reinitialiser/\S+)", capsys.readouterr().out).group(1)
    client.post("/mot-de-passe-oublie", data={"csrf": t, "email": "a@ecole.be"})
    assert "/reinitialiser/" not in capsys.readouterr().out  # pas un 2e e-mail dans les 2 minutes
    assert client.post(lien, data={"csrf": t, "mdp": "nouveau-mdp"}).status_code == 302
    assert client.get(lien).status_code == 302  # lien à usage unique
    client.post("/deconnexion", data={"csrf": csrf(client, "/banques")})
    t = csrf(client)
    assert client.post("/connexion", data={"csrf": t, "email": "a@ecole.be", "mdp": "nouveau-mdp"}).status_code == 302


def test_blocage_apres_10_echecs(client):
    inscrire(client, "a@ecole.be")
    client.post("/deconnexion", data={"csrf": csrf(client, "/banques")})
    t = csrf(client)
    for _ in range(10):
        client.post("/connexion", data={"csrf": t, "email": "a@ecole.be", "mdp": "faux"})
    r = client.post("/connexion", data={"csrf": t, "email": "a@ecole.be", "mdp": "motdepasse1"})
    assert "Trop d" in r.get_data(as_text=True)


def test_changer_mdp_deconnecte_les_autres_appareils(client):
    inscrire(client, "a@ecole.be")
    autre = client.application.test_client()
    t2 = csrf(autre, "/connexion")
    autre.post("/connexion", data={"csrf": t2, "email": "a@ecole.be", "mdp": "motdepasse1"})
    assert autre.get("/banques").status_code == 200
    client.post("/profil", data={"csrf": csrf(client, "/profil"), "action": "mdp", "actuel": "motdepasse1", "mdp": "nouveau-mdp-1"})
    assert client.get("/banques").status_code == 200  # cet appareil reste connecté
    assert autre.get("/banques").status_code == 302   # l'autre est déconnecté
    assert "Créer mon compte prof" in autre.get("/").get_data(as_text=True)  # page publique


def test_modele_de_question_2_ou_4_reponses(tmp_path):
    from app import creer_app
    from commun import db
    app = creer_app(tmp_path)
    c = app.test_client()
    inscrire(c, "p@ecole.be")
    t = csrf(c, "/banques")
    bid = c.post("/banques", data={"csrf": t, "nom": "B"}).headers["Location"].rsplit("/", 1)[1]
    page = c.get(f"/banques/{bid}/questions/nouvelle").get_data(as_text=True)
    assert all(f"Réponse {l}</label>" in page for l in "ABCD") and 'value="4" checked' in page
    # « 2 » choisi : ce qui reste dans les cases C et D masquées est ignoré
    c.post(f"/banques/{bid}/questions/nouvelle", data={"csrf": t, "enonce": "Vrai ?", "points": "1", "multiple": "0",
           "nb_reponses": "2", "choix": ["Oui", "Non", "oubli", "oubli2"], "correct": ["0"]})
    with app.app_context():
        qid, = db().execute("SELECT id FROM questions").fetchone()
        assert [r[0] for r in db().execute("SELECT texte FROM choix ORDER BY ordre")] == ["Oui", "Non"]
    assert 'id="nb-2" checked' in c.get(f"/questions/{qid}").get_data(as_text=True)


def test_reserve_de_fausses_reponses(tmp_path):
    import json
    from app import creer_app
    from commun import db
    from epreuves import tirer
    app = creer_app(tmp_path)
    c = app.test_client()
    inscrire(c, "p@ecole.be")
    t = csrf(c, "/banques")
    bid = c.post("/banques", data={"csrf": t, "nom": "B"}).headers["Location"].rsplit("/", 1)[1]
    base = {"csrf": t, "enonce": "Capitale ?", "points": "1", "multiple": "0", "nb_reponses": "4", "correct": ["2"]}
    c.post(f"/banques/{bid}/questions/nouvelle", data={**base, "choix": ["Lyon", "Nice", "Paris", "Lille"],
           "reserve": ["Brest", "Metz", "", "Pau"]})
    with app.test_request_context():
        qid, montrees = db().execute("SELECT id, montrees FROM questions").fetchone()
        assert montrees == 4 and db().execute("SELECT COUNT(*) FROM choix").fetchone()[0] == 7
        vus = set()
        for _ in range(200):
            q, = tirer(int(bid), 1)
            assert len(q["choix"]) == 4 and [x["texte"] for x in q["choix"] if x["correct"]] == ["Paris"]
            vus |= {x["texte"] for x in q["choix"]}
        assert vus == {"Lyon", "Nice", "Paris", "Lille", "Brest", "Metz", "Pau"}  # toutes les fausses sortent
    page = c.get(f"/questions/{qid}").get_data(as_text=True)  # modifier : la réserve est relue dans ses cases
    assert 'name="reserve" value="Pau"' in page and "<details class=\"reserve\" open>" in page
    assert re.findall(r'name="choix" value="([^"]*)"', page) == ["Lyon", "Nice", "Paris", "Lille"]  # ordre du prof gardé
    assert "en voit 4 sur 7" in c.get(f"/banques/{bid}").get_data(as_text=True)
    # aller-retour export / import : « montrer 4 » garde la réserve
    md = c.get(f"/banques/{bid}/export.md").get_data(as_text=True)
    assert "montrer 4" in md
    c.post(f"/banques/{bid}/importer", data={"csrf": t, "texte": md})
    with app.test_request_context():
        assert [r[0] for r in db().execute("SELECT montrees FROM questions")] == [4, 4]
        assert db().execute("SELECT COUNT(*) FROM choix").fetchone()[0] == 14
    # erreurs : trop de bonnes réponses pour ce qui est montré, réserve trop grande
    r = c.post(f"/banques/{bid}/questions/nouvelle", data={**base, "multiple": "1", "nb_reponses": "2",
               "choix": ["a", "b"], "correct": ["0", "1"], "reserve": ["c"]}).get_data(as_text=True)
    assert "coche au plus 1 bonne réponse pour" in r
    r = c.post(f"/banques/{bid}/questions/nouvelle", data={**base, "choix": ["a", "b", "c", "d"],
               "reserve": ["e", "f", "g", "h", "i"]}).get_data(as_text=True)
    assert "4 fausses réponses au maximum" in r


def test_consigne_ia_avec_reserve(tmp_path):
    from app import CONSIGNE_RESERVE, creer_app, lire_markdown
    # Ce que l'IA rend en suivant la consigne : 1 bonne + 7 fausses, {montrer 4}. La bonne en 7e position.
    md = "## Capitale ? {2 pts, montrer 4}\n" + "".join(f"- [ ] v{i}\n" for i in range(6)) + "- [x] Paris\n- [ ] v7\n"
    qs, err = lire_markdown(md)
    assert not err and qs[0]["montrees"] == 4 and len(qs[0]["choix"]) == 8 and qs[0]["points"] == 2
    app = creer_app(tmp_path)
    c = app.test_client()
    inscrire(c, "p@ecole.be")
    t = csrf(c, "/banques")
    bid = c.post("/banques", data={"csrf": t, "nom": "B"}).headers["Location"].rsplit("/", 1)[1]
    page = c.get(f"/banques/{bid}/importer").get_data(as_text=True)
    assert 'id="ia-reserve" checked' in page and "montrer 4" in CONSIGNE_RESERVE
    c.post(f"/banques/{bid}/importer", data={"csrf": t, "texte": md})
    page = c.get("/questions/1").get_data(as_text=True)  # la bonne réponse, 7e, remonte dans A à D avec sa case cochée
    assert re.findall(r'name="choix" value="([^"]*)"', page)[0] == "Paris" and 'value="0" checked' in page
