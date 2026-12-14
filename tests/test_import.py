from app import lire_markdown

TEXTE = """Voici vos questions :

## En quelle année commence la Révolution ?
- [x] 1789
- [ ] 1792

## Question 2
Quels sont des symboles de la République ? {2 pts, partiel}
- [x] Marianne
- [X] Le coq
- [ ] La fleur de lys

## Combien font 2 + 2 ? {0,5 pts, plusieurs}
* [x] 4
* [ ] 5
"""


def test_import_markdown():
    qs, erreurs = lire_markdown(TEXTE)
    assert erreurs == []
    assert [q["enonce"] for q in qs] == ["En quelle année commence la Révolution ?",
                                         "Quels sont des symboles de la République ? {2 pts, partiel}",
                                         "Combien font 2 + 2 ?"]
    assert qs[0]["points"] == 1 and qs[0]["multiple"] == 0
    assert qs[1]["multiple"] == 1 and qs[1]["choix"][1] == ("Le coq", 1)
    assert qs[2]["points"] == 0.5 and qs[2]["multiple"] == 1


def test_import_erreurs():
    qs, erreurs = lire_markdown("## Sans bonne réponse\n- [ ] a\n- [ ] b\n## Ok\n- [x] a\n- [ ] b")
    assert len(erreurs) == 1 and "Question 1" in erreurs[0]
    assert lire_markdown("pas de question")[1]
