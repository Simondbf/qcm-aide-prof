"""Questions générées : vérifiées par un calcul indépendant du code des générateurs (le LaTeX est évalué en Python)."""
import json
import re
from fractions import Fraction

from latex2mathml.converter import convert

from generateurs import GENERATEURS, tirer


def valeur(latex, x):
    s = latex.replace(r"\left", "").replace(r"\right", "").replace("[", "(").replace("]", ")").replace(r"\times", "*")
    s = s.replace(r"\dfrac", r"\frac")
    while r"\frac" in s:
        s = re.sub(r"\\frac\{([^{}]*)\}\{([^{}]*)\}", r"((\1)/(\2))", s)
    s = s.replace("^", "**").replace("{", "(").replace("}", ")")
    s = re.sub(r"(?<=[\dx)])(?=[x(])", "*", s)  # multiplications sous-entendues : 3x, 2(…), )(
    return eval(s, {"x": x})


def test_chaque_generateur_donne_une_seule_bonne_reponse_juste():
    for cle in GENERATEURS:
        for _ in range(300):
            q = tirer(cle)
            expr = re.search(r"\\\((.*)\\\)", q["enonce"]).group(1)
            textes = [c["texte"][2:-2] for c in q["choix"]]
            assert len(set(textes)) == 4 and sum(c["correct"] for c in q["choix"]) == 1
            for c, t in zip(q["choix"], textes):
                egaux = all(valeur(t, Fraction(x)) == valeur(expr, Fraction(x)) for x in (2, 3, -5, 7, 11))
                assert egaux == bool(c["correct"]), (cle, expr, t)
            for ligne in q["etapes"]:  # chaque étape du corrigé vaut l'énoncé
                assert valeur(ligne.lstrip("=").split("=")[-1], Fraction(3)) == valeur(expr, Fraction(3)), (cle, ligne)
                convert(ligne)
            convert(expr)


def test_generateur_inconnu():
    assert tirer("n-existe-pas") is None


def test_parcours_questions_generees(tmp_path):
    from app import creer_app
    from tests.test_etape1 import csrf, inscrire
    from tests.test_etape2 import copie_db, entrer
    app = creer_app(tmp_path)
    c = app.test_client()
    inscrire(c, "p@ecole.be")
    t = csrf(c, "/classes")
    cid = c.post("/classes", data={"csrf": t, "nom": "2de A"}).headers["Location"].rsplit("/", 1)[1]
    c.post(f"/classes/{cid}", data={"csrf": t, "liste": "Adam ; Léa\nZola ; Émile"})
    bid = c.post("/banques", data={"csrf": t, "nom": "Calcul"}).headers["Location"].rsplit("/", 1)[1]
    assert "Choisis combien" in c.post(f"/banques/{bid}/generer", data={"csrf": t, "points": "2"},
                                         follow_redirects=True).get_data(as_text=True)
    c.post(f"/banques/{bid}/generer", data={"csrf": t, "points": "2", "n-dev-produit": "2", "n-fac-puissances": "1"})
    page = c.get(f"/banques/{bid}").get_data(as_text=True)
    assert page.count("<math") >= 15 and "Exemple de tirage" in page
    from commun import db
    with app.app_context():
        qid = db().execute("SELECT id FROM questions WHERE banque_id = ?", (bid,)).fetchone()[0]
    assert c.get(f"/questions/{qid}").status_code == 404  # pas de modification à la main
    assert "Développer" not in c.get(f"/banques/{bid}/export.md").get_data(as_text=True)
    r = c.post("/epreuves/nouvelle", data={"csrf": t, "matiere": "Maths", "titre": "Calcul", "banque": bid,
               "nb_questions": "3", "duree": "10", "classes": [cid], "penalite": "1"})
    eid = r.headers["Location"].rsplit("/", 1)[1]
    c.post(f"/epreuves/{eid}/ouvrir-aux-eleves", data={"csrf": t})
    code = "".join(re.search(r'class="code">(\d{3}) (\d{3})', c.get(f"/epreuves/{eid}").get_data(as_text=True)).groups())
    adam, ta, _ = entrer(app, code, "Adam Léa")
    zola, tz, _ = entrer(app, code, "Zola Émile")
    c.post(f"/epreuves/{eid}/lancer", data={"csrf": t})
    copie = adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert copie.count("<math") >= 15 and "\\(" not in copie
    ca, cz = json.loads(copie_db(app, "Adam")["contenu"]), json.loads(copie_db(app, "Zola")["contenu"])
    assert ca != cz  # chacun ses nombres (deux tirages identiques sur 3 questions : quasi impossible)
    justes = {f"q{i}": str(next(k for k, ch in enumerate(q["choix"]) if ch["correct"])) for i, q in enumerate(ca)}
    adam.post(f"/e/{code}/rendre", data={"csrf": ta, **justes})
    c.post(f"/epreuves/{eid}/basculer/corrige", data={"csrf": t})
    fin = adam.get(f"/e/{code}/copie").get_data(as_text=True)
    assert "6 / 6" in fin and "Corrigé détaillé" in fin and 'display="block"' in fin


def test_modele_de_question_2_ou_4_reponses(tmp_path):
    from app import creer_app
    from commun import db
    from tests.test_etape1 import csrf, inscrire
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
