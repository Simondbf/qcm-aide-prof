// Boutons commandfor/command (boîtes de confirmation) : petit remplaçant local pour les navigateurs qui ne
// les gèrent pas encore (pas de script venu d'un autre site).
if (!('commandForElement' in HTMLButtonElement.prototype)) {
  document.addEventListener('click', (e) => {
    const bouton = e.target.closest('button[commandfor]');
    const cible = bouton && document.getElementById(bouton.getAttribute('commandfor'));
    if (!cible) return;
    const commande = bouton.getAttribute('command');
    if (commande === 'show-modal') cible.showModal();
    else if (commande === 'close') cible.close();
  });
}

// Afficher / masquer le mot de passe.
for (const bouton of document.querySelectorAll('.voir-mdp')) {
  bouton.addEventListener('click', () => {
    const champ = document.getElementById(bouton.getAttribute('aria-controls'));
    const visible = champ.type === 'password';
    champ.type = visible ? 'text' : 'password';
    bouton.setAttribute('aria-pressed', String(visible));
    bouton.textContent = visible ? 'Masquer le mot de passe' : 'Afficher le mot de passe';
  });
}

// Imprimer la liste des numéros.
for (const bouton of document.querySelectorAll('.imprimer')) {
  bouton.addEventListener('click', () => window.print());
}

// Ajouter une ligne de réponse : on recopie la dernière ligne, vidée, avec le bon numéro.
const ajout = document.getElementById('ajout-choix');
if (ajout) {
  const liste = document.getElementById('lignes-choix');
  ajout.addEventListener('click', () => {
    if (liste.children.length >= Number(ajout.dataset.max)) return;
    const ligne = liste.lastElementChild.cloneNode(true);
    const index = liste.children.length;
    const texte = ligne.querySelector('input[name=choix]');
    const juste = ligne.querySelector('input[name=correct]');
    texte.value = '';
    texte.setAttribute('aria-label', `Réponse ${index + 1}`);
    juste.checked = false;
    juste.value = String(index);
    juste.setAttribute('aria-label', `Réponse ${index + 1} : bonne réponse`);
    liste.append(ligne);
    texte.focus();
  });
}

// Garder aria-invalid en phase avec :user-invalid (lecteurs d'écran).
const synchro = (el) => {
  if (!el.matches?.('input, select, textarea')) return;
  const invalide = el.matches(':user-invalid');
  el.setAttribute('aria-invalid', String(invalide));
  const idErreur = el.dataset.error;
  if (!idErreur) return;
  const ids = (el.getAttribute('aria-describedby') || '').split(/\s+/).filter((id) => id && id !== idErreur);
  if (invalide) ids.push(idErreur);
  if (ids.length) el.setAttribute('aria-describedby', ids.join(' '));
  else el.removeAttribute('aria-describedby');
};
document.querySelectorAll('input, select, textarea').forEach(synchro);
document.addEventListener('blur', (e) => synchro(e.target), true);
document.addEventListener('input', (e) => synchro(e.target));
document.addEventListener('change', (e) => synchro(e.target), true);
document.addEventListener('invalid', (e) => synchro(e.target), true);

// Prof : suivi des élèves rafraîchi toutes les 3 secondes.
const suivi = document.querySelector('[data-suivi]');
if (suivi) {
  setInterval(async () => {
    if (suivi.contains(document.activeElement)) return; // ne pas arracher le focus d'un bouton
    const r = await fetch(suivi.dataset.suivi, { credentials: 'same-origin' }).catch(() => null);
    if (r?.ok) suivi.innerHTML = await r.text();
  }, 3000);
}

// Élève : enregistrement à chaque clic, compte à rebours, envoi automatique à la fin.
const copie = document.getElementById('copie');
if (copie) {
  // Pas de copier-coller ni de menu clic droit sur la copie (vers une IA ou un traducteur).
  // shortcut: n'empêche ni une capture d'écran ni une photo avec un autre appareil ; la surveillance en classe reste nécessaire.
  for (const evt of ['copy', 'cut', 'paste', 'contextmenu', 'dragstart']) copie.addEventListener(evt, (e) => e.preventDefault());
  const etat = document.getElementById('sauvegarde');
  let envoyee = false;
  const enAttente = new Set(); // questions modifiées pas encore enregistrées (coupure réseau)
  const sauver = async (e) => {
    const nom = e?.target?.name;
    if (nom?.startsWith('q')) enAttente.add(nom.slice(1));
    const corps = new FormData();
    corps.append('csrf', copie.querySelector('[name=csrf]').value);
    for (const i of enAttente) {
      corps.append('questions', i);
      for (const caseCochee of copie.querySelectorAll(`[name="q${i}"]:checked`)) corps.append(`q${i}`, caseCochee.value);
    }
    etat.textContent = 'Enregistrement…';
    const r = await fetch(copie.dataset.enregistrer, { method: 'POST', body: corps }).catch(() => null);
    if (r?.ok) enAttente.clear();
    if (r?.status === 409 || r?.status === 404) location.reload(); // copie fermée, ou épreuve supprimée / reprise ailleurs
    etat.textContent = r?.ok ? 'Réponses enregistrées ✓' : 'Pas de connexion : tes réponses seront renvoyées à ton prochain clic. Ne ferme pas la page.';
  };
  copie.addEventListener('change', sauver);

  // Roue (questions répondues / total) et pastilles : répondue = pleine, question à l'écran = entourée.
  const avancement = document.getElementById('avancement');
  const pastilles = [...document.querySelectorAll('.pastilles a')];
  const majAvancement = () => {
    let n = 0;
    pastilles.forEach((p, i) => {
      const faite = !!copie.querySelector(`[name="q${i}"]:checked`);
      n += faite;
      p.classList.toggle('repondue', faite);
      p.setAttribute('aria-label', `Question ${i + 1}${faite ? ', répondue' : ''}`);
    });
    avancement.value = n;
    avancement.setAttribute('aria-valuetext', `${n} sur ${pastilles.length} répondues`);
    avancement.style.setProperty('--valeur', (n / pastilles.length) * 100);
    document.getElementById('avancement-texte').textContent = `${n}/${pastilles.length}`;
  };
  copie.addEventListener('change', majAvancement);
  majAvancement();
  const surQuestion = new IntersectionObserver((entrees) => {
    for (const e of entrees) {
      if (!e.isIntersecting) continue;
      for (const p of pastilles) {
        const active = p.hash === `#${e.target.id}`;
        p.setAttribute('aria-current', active);
        if (active) p.parentElement.scrollTo({ left: p.offsetLeft - p.parentElement.offsetLeft - p.parentElement.clientWidth / 2 });
      }
    }
  }, { rootMargin: '-20% 0px -75% 0px' });
  copie.querySelectorAll('.question').forEach((q) => surQuestion.observe(q));

  // Sortie de la page : le serveur note l'heure de départ et de retour (sendBeacon part même si l'onglet se ferme).
  const envoyerEtat = (url) => {
    const f = new FormData();
    f.append('csrf', copie.querySelector('[name=csrf]').value);
    navigator.sendBeacon(url, f);
  };
  let dehors = false;
  let enConfirmation = false; // la boîte « Rendre quand même ? » prend le focus : ce n'est pas une sortie
  const partir = () => { if (!dehors && !envoyee && !enConfirmation) { dehors = true; envoyerEtat(copie.dataset.sortie); } };
  const revenir = () => { if (dehors) { dehors = false; envoyerEtat(copie.dataset.retour); } };
  window.addEventListener('blur', partir);
  document.addEventListener('visibilitychange', () => (document.hidden ? partir() : revenir()));
  window.addEventListener('focus', revenir);
  envoyerEtat(copie.dataset.retour); // retour après fermeture de l'onglet ou panne
  let parMinuteur = false;
  copie.addEventListener('submit', (ev) => {
    if (!parMinuteur) {
      const questions = new Set([...copie.querySelectorAll('input[name^="q"]')].map((c) => c.name));
      const vides = [...questions].filter((n) => !copie.querySelector(`[name="${n}"]:checked`)).length;
      enConfirmation = true;
      const ok = confirm(vides
        ? `Il reste ${vides} question(s) sans réponse. Rendre ta copie quand même ? Tu ne pourras plus la modifier.`
        : 'Rendre ta copie ? Tu ne pourras plus la modifier.');
      enConfirmation = false;
      if (!ok) { ev.preventDefault(); return; }
    }
    envoyee = true;
    // Les réponses sont déjà enregistrées à chaque clic : on n'écrase rien (un vieil onglet ne doit rien effacer),
    // sauf s'il reste des modifications pas encore parties.
    if (enAttente.size === 0) {
      const champ = Object.assign(document.createElement('input'), { type: 'hidden', name: 'sans_reponses', value: '1' });
      copie.append(champ);
    } else {
      for (const i of enAttente) copie.append(Object.assign(document.createElement('input'), { type: 'hidden', name: 'questions', value: i }));
    }
  });

  const minuteur = document.getElementById('minuteur');
  const fin = Date.now() + Number(minuteur.dataset.restant) * 1000;
  const tic = () => {
    const reste = Math.max(0, Math.round((fin - Date.now()) / 1000));
    minuteur.textContent = `${Math.floor(reste / 60)} min ${String(reste % 60).padStart(2, '0')} s`;
    minuteur.closest('.minuteur').classList.toggle('bientot', reste <= 60);
    if (reste === 300 || reste === 60) {
      document.getElementById('annonce').textContent = reste === 300 ? 'Plus que 5 minutes.' : "Plus qu'une minute.";
    }
    if (reste === 0 && !envoyee) {
      parMinuteur = true;
      copie.requestSubmit();
    }
  };
  tic();
  setInterval(tic, 1000);

  // Tablette : empêcher la mise en veille de l'écran (sinon la veille compterait comme une sortie de la page).
  const garderEveille = () => navigator.wakeLock?.request('screen').catch(() => {});
  garderEveille();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) garderEveille(); });
}

// Élève en attente : on regarde toutes les 3 s si le prof a lancé l'épreuve.
const attente = document.getElementById('attente');
if (attente) {
  setInterval(async () => {
    const r = await fetch(attente.dataset.etat).catch(() => null);
    if (r?.status === 404 || (r?.ok && (await r.json()).commencee)) location.reload();
  }, 3000);
}

// Impression des résultats : on déplie le détail des réponses, puis on le replie.
let replies = [];
window.addEventListener('beforeprint', () => {
  replies = [...document.querySelectorAll('details:not([open])')];
  replies.forEach((d) => { d.open = true; });
});
window.addEventListener('afterprint', () => replies.forEach((d) => { d.open = false; }));

// Copier un texte (consigne pour l'IA).
for (const bouton of document.querySelectorAll('.copier')) {
  bouton.addEventListener('click', async () => {
    const etat = document.getElementById('copie-etat');
    try {
      await navigator.clipboard.writeText(document.getElementById(bouton.dataset.cible).textContent);
      etat.textContent = 'Copié ✓';
    } catch {
      etat.textContent = 'Copie impossible : sélectionne le texte à la main.';
    }
  });
}

// Thème clair / sombre forcé (profil) : stocké sur l'appareil, reflété dans <meta name="color-scheme">.
{
  const meta = document.querySelector('meta[name="color-scheme"]');
  const choix = document.getElementById("choix-theme");
  const lire = () => { try { return localStorage.getItem("theme") || ""; } catch { return ""; } };
  const appliquer = (v) => { meta.content = v || "light dark"; };
  addEventListener("storage", (e) => { if (e.key === "theme") { appliquer(e.newValue); cocher(); } });
  function cocher() {
    if (!choix) return;
    choix.querySelector(`input[value="${lire()}"]`).checked = true;
  }
  if (choix) {
    choix.hidden = false;
    cocher();
    choix.addEventListener("change", (e) => {
      try { e.target.value ? localStorage.setItem("theme", e.target.value) : localStorage.removeItem("theme"); } catch {}
      appliquer(e.target.value);
    });
  }
}

// Double clic sur « Créer », « Ajouter »… : un seul envoi. La copie élève gère son propre envoi.
document.addEventListener('submit', (ev) => {
  const bouton = ev.submitter;
  if (ev.defaultPrevented || !bouton || ev.target.id === 'copie') return;
  setTimeout(() => { bouton.disabled = true; }); // après l'envoi, pour garder name=value du bouton
  setTimeout(() => { bouton.disabled = false; }, 4000); // téléchargement (CSV) : la page ne change pas
});
window.addEventListener('pageshow', () => {
  for (const b of document.querySelectorAll('button:disabled')) b.disabled = false;
});
