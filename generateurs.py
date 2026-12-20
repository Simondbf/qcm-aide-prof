"""Questions générées : de nouveaux nombres pour chaque élève, d'après le générateur « Développer / Factoriser »
(index.php d'une prof de maths) : mêmes tirages, mêmes corrigés par étapes, en LaTeX.
Chaque tirage donne l'énoncé, la bonne réponse, 3 fausses réponses (erreurs classiques) et le corrigé.
Les réponses portent leur polynôme développé : on vérifie à chaque tirage que la bonne réponse vaut l'énoncé
et qu'aucune fausse réponse n'est en fait juste (pas de réponse « juste mais écrite autrement »)."""
import random


def autre(n, mini):
    """Entier de mini à 12, différent de n : même loi que les tirages d'index.php (uniforme)."""
    return random.choice([k for k in range(mini, 13) if k != n])


def signe():
    return random.choice((1, -1))


# Polynôme = {degré: coefficient}, sans coefficient nul.
def P(*termes):
    p = {}
    for coef, deg in termes:
        p[deg] = p.get(deg, 0) + coef
    return {d: c for d, c in p.items() if c}


def mul(*ps):
    r = {0: 1}
    for p in ps:
        r = P(*((c1 * c2, d1 + d2) for d1, c1 in r.items() for d2, c2 in p.items()))
    return r


def add(*ps):
    return P(*((c, d) for p in ps for d, c in p.items()))


def lin(a, b):
    return P((a, 1), (b, 0))


def tex(p):
    """25x^{2}-120x+144 : sans 1x, sans 0x, sans +-."""
    morceaux = []
    for d in sorted(p, reverse=True):
        c = p[d]
        n = abs(c)
        corps = ("" if n == 1 and d else str(n)) + ("x" if d == 1 else f"x^{{{d}}}" if d else "")
        morceaux.append(("-" if c < 0 else "+" if morceaux else "") + corps)
    return "".join(morceaux) or "0"


def par(p):
    return rf"\left({tex(p)}\right)"


def nb(n):
    """Nombre dans un calcul : les négatifs entre parenthèses."""
    return rf"\left({n}\right)" if n < 0 else str(n)


def question(consigne, expr, valeur, bonne, fausses, etapes):
    """bonne et fausses : (latex, polynôme). Garde les 3 premières fausses réponses vraiment fausses et distinctes."""
    assert bonne[1] == valeur, (expr, bonne)  # sécurité : un générateur faux ne doit jamais atteindre une copie
    vues, choisies = [bonne[1]], []
    for f in fausses:
        if f[1] not in vues:
            vues.append(f[1])
            choisies.append(f[0])
    assert len(choisies) >= 3, (expr, fausses)
    choix = [{"texte": rf"\({bonne[0]}\)", "correct": 1}] + [{"texte": rf"\({t}\)", "correct": 0} for t in choisies[:3]]
    random.shuffle(choix)
    return {"enonce": rf"{consigne} \({expr}\)", "choix": choix, "etapes": [expr + "=" + etapes[0]] + ["=" + e for e in etapes[1:] + [bonne[0]]]}


def tirage_commun():
    """a, b, c, d comme index.php : a de 2 à 12, b ≠ a, d ≠ a (d ≥ 2), c ≠ b."""
    a = random.randint(2, 12)
    b = autre(a, 1)
    d = autre(a, 2)
    c = autre(b, 1)
    return a, b, c, d


def poly(p):
    return (tex(p), p)


# ---- Développer ----
def dev_carre_somme():
    a, b, _, _ = tirage_commun()
    v = mul(lin(a, b), lin(a, b))
    return question("Développe et réduis :", rf"\left({a}x+{b}\right)^2", v, poly(v),
                    [poly(P((a * a, 2), (b * b, 0))), poly(P((a * a, 2), (a * b, 1), (b * b, 0))),
                     poly(P((a, 2), (2 * a * b, 1), (b * b, 0))), poly(P((a * a, 2), (2 * a * b, 1), (-b * b, 0)))],
                    [rf"\left({a}x\right)^2+2\times {a}x\times {b}+{b}^2"])


def dev_carre_difference():
    a, b, _, _ = tirage_commun()
    v = mul(lin(a, -b), lin(a, -b))
    return question("Développe et réduis :", rf"\left({a}x-{b}\right)^2", v, poly(v),
                    [poly(P((a * a, 2), (-b * b, 0))), poly(P((a * a, 2), (-2 * a * b, 1), (-b * b, 0))),
                     poly(P((a, 2), (-2 * a * b, 1), (b * b, 0))), poly(P((a * a, 2), (b * b, 0)))],
                    [rf"\left({a}x\right)^2-2\times {a}x\times {b}+{b}^2"])


def dev_somme_difference():
    a, b, _, _ = tirage_commun()
    v = mul(lin(a, b), lin(a, -b))
    return question("Développe et réduis :", rf"\left({a}x+{b}\right)\left({a}x-{b}\right)", v, poly(v),
                    [poly(P((a * a, 2), (b * b, 0))), poly(P((a, 2), (-b * b, 0))),
                     poly(P((a * a, 2), (-2 * a * b, 1), (-b * b, 0))), poly(P((a * a, 2), (-2 * b, 0)))],
                    [rf"\left({a}x\right)^2-{b}^2"])


def dev_produit():
    a, b, c, d = tirage_commun()
    b, d = b * signe(), d * signe()
    v = mul(lin(a, b), lin(d, c))
    return question("Développe et réduis :", rf"\left({a}x{b:+d}\right)\left({c}{d:+d}x\right)", v, poly(v),
                    [poly(P((a * d, 2), (b * c, 0))), poly(P((a * d, 2), (a * c - b * d, 1), (b * c, 0))),
                     poly(P((a * d, 2), (a * c + b * d, 1), (-b * c, 0))), poly(P((b * c, 2), (a * c + b * d, 1), (a * d, 0))),
                     poly(P((a + d, 1), (b + c, 0)))],
                    [rf"{a}x\times {c}+{a}x\times {nb(d)}x+{nb(b)}\times {c}+{nb(b)}\times {nb(d)}x"])


def simplifier_fraction():
    a, b, _, d = tirage_commun()
    v = lin(a, -b)
    return question("Simplifie :", rf"\dfrac{{{d * a}x-{d * b}}}{{{d}}}", v, poly(v),
                    [poly(lin(d * a, -b)), poly(lin(a, -d * b)), poly(lin(a, b)), poly(lin(-a, b))],
                    [rf"\dfrac{{{d * a}x}}{{{d}}}-\dfrac{{{d * b}}}{{{d}}}"])


# ---- Factoriser ----
def carre(l):
    return (rf"{par(l)}^2", mul(l, l))


def produit(*ls):
    return ("".join(par(l) for l in ls), mul(*ls))


def fac_carre_somme():
    a, b, _, _ = tirage_commun()
    v = mul(lin(a, b), lin(a, b))
    return question("Factorise :", tex(v), v, carre(lin(a, b)),
                    [carre(lin(a, -b)), produit(lin(a, b), lin(a, -b)), carre(lin(b, a)), carre(lin(a, 2 * b))],
                    [rf"\left({a}x\right)^2+2\times {a}x\times {b}+{b}^2"])


def fac_carre_difference():
    a, b, _, _ = tirage_commun()
    v = mul(lin(a, -b), lin(a, -b))
    return question("Factorise :", tex(v), v, carre(lin(a, -b)),
                    [carre(lin(a, b)), produit(lin(a, b), lin(a, -b)), carre(lin(b, -a)), carre(lin(a, -2 * b))],
                    [rf"\left({a}x\right)^2-2\times {a}x\times {b}+{b}^2"])


def fac_difference_carres():
    a, b, c, d = tirage_commun()
    b, d = b * signe(), d * signe()
    A, B = rf"\left({a}x{b:+d}\right)", rf"\left({c}{d:+d}x\right)"
    v = add(mul(lin(a, b), lin(a, b)), mul(lin(-d, -c), lin(d, c)))
    return question("Factorise :", rf"{A}^2-{B}^2", v, produit(lin(a + d, b + c), lin(a - d, b - c)),
                    [produit(lin(a + d, b + c), lin(a + d, b - c)), produit(lin(a + d, b + c), lin(a - d, b + c)),
                     carre(lin(a - d, b - c)), produit(lin(a - d, b - c), lin(a - d, c - b))],
                    [rf"\left[{A}+{B}\right]\left[{A}-{B}\right]",
                     rf"\left({a}x{b:+d}+{c}{d:+d}x\right)\left({a}x{b:+d}-{c}{-d:+d}x\right)"])


def fac_puissances():
    a = random.randint(2, 12)
    d = autre(a, 2)
    b = random.choice((1, 3, 5, 7))  # impair et c puissance de 2 : e est bien le plus grand facteur commun
    c = random.choice((1, 2, 4, 8))
    e = random.randint(2, 9)
    m = min(a, d)
    v = P((e * b, a), (-e * c, d))
    facteur = P((e, m))
    bonne = (rf"{tex(facteur)}{par(P((b, a - m), (-c, d - m)))}", mul(facteur, P((b, a - m), (-c, d - m))))
    def f(fac, *t):
        return (rf"{tex(fac)}{par(P(*t))}", mul(fac, P(*t)))
    return question("Factorise :", tex(v), v, bonne,
                    [f(facteur, (b, a), (-c, d)), f(P((1, m)), (b, a - m), (-c, d - m)),
                     f(facteur, (b, a - m), (c, d - m)), f(P((e, m - 1)), (b, a - m), (-c, d - m))],
                    [rf"{tex(facteur)}\times {tex(P((b, a - m)))}-{tex(facteur)}\times {tex(P((c, d - m)))}"])


def fac_facteur_commun():
    a, b, c, d = tirage_commun()
    b, d = b * signe(), d * signe()
    e, f = random.randint(2, 12), random.randint(1, 12)
    F = lin(e, f)
    v = add(mul(F, lin(a, b)), mul(lin(-d, -c), F))
    return question("Factorise :", rf"{par(F)}\left({a}x{b:+d}\right)-\left({c}{d:+d}x\right){par(F)}", v,
                    produit(F, lin(a - d, b - c)),
                    [produit(F, lin(a + d, b + c)), produit(F, lin(a - d, b + c)), produit(F, lin(a + d, b - c)),
                     produit(F, F, lin(a - d, b - c))],
                    [rf"{par(F)}\left[\left({a}x{b:+d}\right)-\left({c}{d:+d}x\right)\right]",
                     rf"{par(F)}\left({a}x{b:+d}-{c}{-d:+d}x\right)"])


GENERATEURS = {
    "dev-carre-somme": ("Développer (ax + b)²", dev_carre_somme),
    "dev-carre-difference": ("Développer (ax − b)²", dev_carre_difference),
    "dev-somme-difference": ("Développer (ax + b)(ax − b)", dev_somme_difference),
    "dev-produit": ("Développer (ax + b)(c + dx)", dev_produit),
    "simplifier-fraction": ("Simplifier une fraction (kax − kb) / k", simplifier_fraction),
    "fac-carre-somme": ("Factoriser a²x² + 2abx + b²", fac_carre_somme),
    "fac-carre-difference": ("Factoriser a²x² − 2abx + b²", fac_carre_difference),
    "fac-difference-carres": ("Factoriser A² − B²", fac_difference_carres),
    "fac-puissances": ("Factoriser par une puissance de x", fac_puissances),
    "fac-facteur-commun": ("Factoriser par un facteur commun (ex + f)", fac_facteur_commun),
}


def tirer(cle):
    """Un tirage : {"enonce", "choix" (mélangés), "etapes"} ; None si le générateur n'existe plus."""
    g = GENERATEURS.get(cle)
    return g[1]() if g else None
