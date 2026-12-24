const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icon = n => `<svg class="ic" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const local = { get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (_) { return d; } },
                set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (_) {} } };

// ---- Thème : reprend les couleurs de Jellyfin
// L'iframe est souvent sur un autre domaine que Jellyfin : impossible de lire ses styles directement. On récupère donc son
// CSS personnalisé (api/theme), on l'applique dans un document isolé contenant quelques éléments de Jellyfin, et on lit
// les couleurs que le navigateur calcule. La couleur envoyée par l'onglet Custom Tabs (voir README) passe en priorité.
const ACCENT_VARS = ['--abyss-accent', '--accentColor', '--primary-accent-color', '--accent-color', '--accent', '--main-color', '--jf-palette-primary-main'];
let theme = local.get('orch_theme', {}), liveAccent = '';
const canvas = Object.assign(document.createElement('canvas'), { width:1, height:1 }).getContext('2d', { willReadFrequently:true });
function rgb(v) {  // toute couleur CSS, ou « R, G, B » → [r, g, b], null si invalide ou presque transparente
  v = String(v || '').trim();
  if (/^\d{1,3}[\s,]+\d{1,3}[\s,]+\d{1,3}$/.test(v)) v = `rgb(${v.split(/[\s,]+/).join(',')})`;
  if (!v || !CSS.supports('color', v) || /var\(|currentcolor|inherit/i.test(v)) return null;
  canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = v; canvas.fillRect(0, 0, 1, 1);
  const d = canvas.getImageData(0, 0, 1, 1).data;
  return d[3] < 128 ? null : [d[0], d[1], d[2]];
}
const lum = c => { const [r, g, b] = c.map(x => (x /= 255) <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4); return .2126*r + .7152*g + .0722*b; };
const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m); return (x + .05) / (y + .05); };
function accentVar(doc) {
  const s = doc.defaultView.getComputedStyle(doc.documentElement);
  return ACCENT_VARS.map(v => s.getPropertyValue(v)).find(rgb) || '';
}
function applyTheme() {
  const st = document.documentElement.style, css = c => `rgb(${c.join(',')})`;
  const accent = rgb(liveAccent) || rgb(theme.accent), bg = rgb(theme.bg) || [16, 16, 16];
  let text = rgb(theme.text) || [228, 228, 230];
  if (contrast(text, bg) < 4.5) text = lum(bg) > .2 ? [24, 24, 24] : [235, 235, 235];
  st.setProperty('--bg', css(bg)); st.setProperty('--text', css(text));
  st.colorScheme = lum(bg) > .2 ? 'light' : 'dark';
  if (lum(bg) > .2) { st.setProperty('--ok', '#1c7a4a'); st.setProperty('--warn', '#8a5a00'); st.setProperty('--err', '#b3261e'); }
  else ['--ok', '--warn', '--err'].forEach(v => st.removeProperty(v));
  if (accent) {
    st.setProperty('--accent', css(accent));
    st.setProperty('--on-accent', contrast(accent, [18, 18, 18]) >= contrast(accent, [255, 255, 255]) ? '#121212' : '#fff');
    st.setProperty('--accent-ink', css(contrast(accent, bg) < 3 ? text : accent));  // accent illisible en texte
  }
  if (theme.radius) st.setProperty('--radius', Math.min(parseFloat(theme.radius), 24) + 'px');
  else st.removeProperty('--radius');
  const fam = (theme.font || '').split(',')[0].replace(/["']/g, '').trim();
  if (/^[\w -]+$/.test(fam) && !/^(system-ui|sans-serif|serif|monospace|inherit)$/.test(fam)) {
    st.setProperty('--font', `"${fam}", system-ui, sans-serif`);
    const href = `https://fonts.googleapis.com/css2?family=${encodeURIComponent(fam)}:wght@400;500;600&display=swap`;
    if (!$(`link[href="${href}"]`)) document.head.append(Object.assign(document.createElement('link'), { rel:'stylesheet', href }));
  } else st.removeProperty('--font');
}
async function loadTheme() {
  let css;
  try { const r = await _fetch('api/theme'); if (!r.ok) return; css = (await r.json()).css; } catch (_) { return; }
  const f = document.createElement('iframe');
  f.setAttribute('sandbox', 'allow-same-origin'); f.setAttribute('aria-hidden', 'true'); f.tabIndex = -1;  // aucun script
  f.style.cssText = 'position:fixed;left:-9999px;top:0;width:1280px;height:800px;border:0;visibility:hidden';
  const base = /^https?:/.test(document.referrer) ? `<base href="${esc(document.referrer)}">` : '';
  // Quelques valeurs par défaut de Jellyfin, puis le CSS personnalisé
  f.srcdoc = `<!doctype html><html class="layout-desktop" data-theme="dark"><head>${base}<style>
    html{color:#ddd} body{font-family:system-ui} .backgroundContainer{background-color:#101010} .itemProgressBarForeground{background-color:#00a4dc}
    </style><style>${css.replace(/<\/style/gi, '<\\/style')}</style></head>
    <body class="dashboardDocument libraryDocument"><div class="backgroundContainer"></div><div class="itemProgressBarForeground"></div></body></html>`;
  f.onload = () => {
    try {
      const d = f.contentDocument, cs = e => f.contentWindow.getComputedStyle(e), root = cs(d.documentElement);
      const bgs = [d.querySelector('.backgroundContainer'), d.documentElement, d.body].flatMap(e => {
        const s = cs(e); return [s.backgroundColor, (s.backgroundImage.match(/rgba?\([^)]+\)|#[\da-f]+/i) || [''])[0]]; });
      theme = { accent: accentVar(d) || cs(d.querySelector('.itemProgressBarForeground')).backgroundColor,
                bg: bgs.find(rgb) || '', text: root.color, font: cs(d.body).fontFamily,
                radius: ['--abyss-radius', '--jf-card-borderRadius'].map(v => root.getPropertyValue(v).trim()).find(v => /^\d+(\.\d+)?px$/.test(v)) || '' };
      local.set('orch_theme', theme); applyTheme();
    } catch (_) {}
    f.remove();
  };
  document.body.append(f);
}
window.addEventListener('message', e => {
  const a = e.source === window.parent && e.data && e.data.orchAccent;
  if (typeof a === 'string' && a.length < 80 && rgb(a)) { liveAccent = a; applyTheme(); }
});
try { if (window.parent !== window) liveAccent = accentVar(window.parent.document); } catch (_) {}  // même domaine que Jellyfin
if (theme.accent || liveAccent) applyTheme();

// ---- Appels
let me = null, timer = null;
const _fetch = window.fetch.bind(window);
window.fetch = async (...a) => {
  const r = await _fetch(...a);
  if (r.status === 401 && !String(a[0]).includes('api/login') && me) { me = null; boot(); }
  return r;
};
async function getJSON(url, opts) {
  const res = await fetch(url, opts);
  const d = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Erreur ' + res.status);
  return d;
}
const send = (method, body) => ({ method, headers:{'Content-Type':'application/json'}, body: body ? JSON.stringify(body) : undefined });

// ---- Pages : #recherche et #synchro (cette dernière peut servir d'adresse à un second onglet Jellyfin)
function route() {
  const page = location.hash === '#synchro' && me && me.playlists ? 'synchro' : 'recherche';
  $('#p-recherche').hidden = page !== 'recherche'; $('#p-synchro').hidden = page !== 'synchro';
  document.querySelectorAll('#nav a').forEach(a => a.hash === '#' + page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  if (page === 'synchro') { stopPreview(); loadSyncHistory(); }
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', route);
document.addEventListener('click', e => {
  if (!e.target.closest('#menu') || e.target.closest('#menu .pop button')) $('#menu').open = false;
  const c = e.target.closest('[data-close]'); if (c) c.closest('dialog').close();
  if (e.target.tagName === 'DIALOG' && e.target.id === 'd-pick') e.target.close();
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') $('#menu').open = false; });

// ---- Recherche
let current = [], visible = [], searchId = 0;
const SRC = { qobuz:'Qobuz', ytmusic:'YouTube Music' };
const srcTag = s => `<span class="tag src ${s === 'qobuz' ? 'qobuz' : 'ytmusic'}">${SRC[s] || 'YouTube Music'}</span>`;
const kind = () => $('input[name=type]:checked').value;
function cover(r) { return r.cover ? `<img class="thumb" src="${esc(r.cover)}" loading="lazy" alt="">` : `<div class="thumb">${icon('note')}</div>`; }
function ownedBadge(r) {
  const o = r.owned; if (!o) return '';
  const label = o.state === 'partial' ? `Partiel · ${o.have}${o.total ? '/' + o.total : ''} titres`
              : o.state === 'present' ? `Présent · ${o.have} titres` : 'Déjà téléchargé';
  return `<span class="tag ${o.state === 'partial' ? 'part' : 'own'}" title="${esc(o.where.join(' + '))}">${label}</span>`;
}
const isOwned = r => r.owned && (r.owned.state === 'complete' || r.owned.state === 'present');
function dur(s) { s = Math.round(s || 0); return s ? `${Math.floor(s/60)}:${String(s%60).padStart(2,'0')}` : ''; }

async function doSearch() {
  const q = $('#q').value.trim(); if (q.length < 2) return;
  const id = ++searchId;
  stopPreview(); current = []; $('#res-wrap').hidden = false; $('#dups-wrap').hidden = true;
  $('#results').className = ''; $('#results').innerHTML = '<div class="skel"></div>'.repeat(5); $('#errs').innerHTML = '';
  try {
    const data = await getJSON('api/search?' + new URLSearchParams({ q, type: kind() }));
    if (id !== searchId) return;  // une recherche plus récente est partie entre-temps
    current = data.results;
    $('#errs').innerHTML = Object.entries(data.errors).map(([k,v]) => `<div class="err">${esc(SRC[k] || k)} indisponible : ${esc(v)}</div>`).join('');
    render();
  } catch (err) { if (id === searchId) $('#results').innerHTML = `<div class="err">${esc(err.message)}</div>`; }
}
$('#f').addEventListener('submit', e => { e.preventDefault(); doSearch(); });
document.querySelectorAll('input[name=type]').forEach(r => r.addEventListener('change', doSearch));

// Titre possédé + playlist cochée : le fichier existant rejoint la playlist, sans nouveau téléchargement
const addsOwned = r => isOwned(r) && r.type === 'track' && sel.dl.size > 0;
function dlButton(r, i) {
  const j = r.job;
  const [label, off] = !j ? [addsOwned(r) ? 'Ajouter à la playlist' : isOwned(r) ? 'Re-télécharger' : 'Télécharger', false]
    : j === 'completed' ? ['Terminé', true] : j === 'failed' ? ['Réessayer', false] : j === 'downloading' ? ['En cours…', true] : ['Demandé', true];
  return `<button data-act="dl" data-i="${i}" class="${j || isOwned(r) ? '' : 'primary'}" ${off ? 'disabled' : ''}>${icon(j === 'completed' ? 'check' : 'down')}${label}</button>`;
}
function render() {
  stopPreview();
  const dups = current.filter(r => r.duplicate).length;
  $('#dups-wrap').hidden = !dups;
  $('#dups-lbl').textContent = `Afficher ${dups} version${dups > 1 ? 's' : ''} YouTube déjà sur Qobuz`;
  visible = current.filter(r => !r.duplicate || $('#dups').checked);
  const albums = visible.length && visible[0].type === 'album';
  $('#results').className = albums ? 'grid' : '';
  if (!visible.length) { $('#results').innerHTML = '<div class="msg">Aucun résultat. Essaie avec moins de mots, ou l\'autre type (titres / albums).</div>'; return; }
  $('#results').innerHTML = visible.map((r, i) => {
    const info = [r.artist, r.type === 'track' && r.album, r.year, dur(r.duration)].filter(Boolean).map(esc).join(' · ');
    const meta = `<div class="title" title="${esc(r.title)}">${esc(r.title)}</div><div class="sub">${info}</div><div class="tags">${srcTag(r.source)}${ownedBadge(r)}</div>`;
    const prev = (act, ic, txt, tip) => `<button data-act="${act}" data-i="${i}" class="${albums ? 'icon' : ''}" title="${tip}" aria-label="${tip}">${icon(ic)}${albums ? '' : txt}</button>`;
    const btns = prev('deezer', 'play', 'Extrait', 'Écouter un extrait de 30 s (Deezer)') + prev('youtube', 'video', 'YouTube', 'Écouter sur YouTube');
    return `<div class="item">${albums
      ? `<div class="card">${cover(r)}${meta}<div class="side">${dlButton(r, i)}${btns}</div></div>`
      : `<div class="row">${cover(r)}<div class="meta">${meta}</div><div class="side">${btns}${dlButton(r, i)}</div></div>`}<div class="panel" hidden></div></div>`;
  }).join('');
}
function setJob(r, status) {  // met à jour le bouton du résultat sans redessiner la liste (un aperçu peut être ouvert)
  if (r.job === status) return;
  r.job = status;
  const i = visible.indexOf(r), b = i >= 0 && $(`#results button[data-act=dl][data-i="${i}"]`);
  if (b) b.outerHTML = dlButton(r, i);
}
function dlRefresh() {  // le libellé dépend des playlists cochées
  visible.forEach((r, i) => { const b = !r.job && $(`#results button[data-act=dl][data-i="${i}"]`); if (b) b.outerHTML = dlButton(r, i); });
}
$('#dups').addEventListener('change', render);
$('#results').addEventListener('click', e => {
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const r = visible[+b.dataset.i];
  if (b.dataset.act === 'dl') download(b, r); else togglePreview(b, r, b.dataset.act);
});

// Action à confirmer par un second clic dans les 4 secondes
function armed(b, label) {
  if (b.dataset.armed === '1') return true;
  const html = b.innerHTML, wasIcon = b.classList.contains('icon');
  b.dataset.armed = '1'; b.textContent = label; b.classList.add('warn'); b.classList.remove('icon');
  setTimeout(() => { if (b.isConnected) { b.dataset.armed = ''; b.innerHTML = html; b.classList.remove('warn'); b.classList.toggle('icon', wasIcon); } }, 4000);
  return false;
}
async function download(b, r) {
  if (isOwned(r) && !addsOwned(r) && !r.job && !armed(b, 'Confirmer ?')) return;
  setJob(r, 'queued'); $('#errs').innerHTML = '';
  try {
    const j = await getJSON('api/download', send('POST', { source:r.source, type:r.type, id:r.id, title:r.title, artist:r.artist, duration:r.duration, playlists:[...sel.dl] }));
    r.jobId = j.id; loadJobs();
  } catch (err) { setJob(r, 'failed'); $('#errs').innerHTML = `<div class="err">${esc(err.message)}</div>`; }
}

// ---- Aperçus : un seul lecteur à la fois (Deezer = extrait 30 s, YouTube = lecteur intégré)
let player = null;
function stopPreview() {
  if (!player) return;
  if (player.audio) player.audio.pause();
  player.panel.hidden = true; player.panel.innerHTML = '';
  player.btn.classList.remove('on');
  player = null;
}
async function togglePreview(btn, r, what) {
  const same = player && player.btn === btn;
  stopPreview();
  if (same) return;
  const panel = btn.closest('.item').querySelector('.panel');
  const cur = player = { btn, panel, audio: null };
  btn.classList.add('on');
  panel.hidden = false;
  panel.innerHTML = '<div class="lbl">Recherche…</div>';
  try {
    const q = new URLSearchParams({ type: r.type, title: r.title, artist: r.artist || '' });
    if (r.duration) q.set('duration', r.duration);
    if (what === 'deezer') {
      const d = await getJSON('api/preview/deezer?' + q);
      if (player !== cur) return;
      panel.innerHTML = `<div class="lbl">Extrait Deezer · ${esc(d.title)} — ${esc(d.artist)}${d.note ? ' (' + esc(d.note) + ')' : ''}</div>
        <audio controls preload="auto" src="${esc(d.url)}"></audio>`;
      cur.audio = panel.querySelector('audio');
      cur.audio.play().catch(() => {});  // refusé sur mobile hors d'un geste : le lecteur reste utilisable
    } else {
      q.set('source', r.source); q.set('id', r.id);
      const d = await getJSON('api/preview/youtube?' + q);
      if (player !== cur) return;
      panel.innerHTML = `<div class="ytwrap"><iframe src="${esc(d.embed)}" title="Lecteur YouTube" allow="autoplay; encrypted-media; picture-in-picture; fullscreen" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe></div>
        <div class="lbl"><a href="${esc(d.link)}" target="_blank" rel="noopener">Ouvrir sur YouTube Music</a> si la vidéo ne se lance pas</div>`;
    }
  } catch (err) {
    if (player === cur) panel.innerHTML = `<div class="lbl err">${esc(err.message)}</div>`;
  }
}

// ---- Téléchargements et historique
const STATE_ICON = { queued:'down', downloading:'down', completed:'check', failed:'x' };
const LABEL = { queued:'En attente', downloading:'Téléchargement', completed:'Terminé', failed:'Échec' };
const fmtDate = t => new Date(t * 1000).toLocaleString('fr-FR', { dateStyle:'short', timeStyle:'short' });
const seeAll = () => me && me.is_admin && me.auth_enabled;
function jobRow(j, withDate) {
  // Une fois terminé, la note dit déjà dans quelles playlists le titre a été ajouté (ou pourquoi il ne l'a pas été)
  const target = j.playlist && !(j.status === 'completed' && j.note) && 'playlist : ' + j.playlist;
  const sub = [j.artist, target, j.note, seeAll() && j.user_name].filter(Boolean).map(esc).join(' · ');
  return `<div class="row hrow"><div class="state ${j.status}" title="${LABEL[j.status] || ''}">${icon(STATE_ICON[j.status] || 'down')}</div><div class="meta">
    <div class="title">${esc(j.title || j.id)}</div>
    <div class="sub">${sub}</div>
    ${j.status === 'failed' ? `<div class="err" style="margin-top:2px;font-size:13px">Échec${j.detail ? ' : ' + esc(j.detail.slice(-160)) : ''}</div>` : ''}
    ${j.status === 'downloading' && j.progress != null ? `<progress max="1" value="${j.progress > 1 ? j.progress/100 : j.progress}"></progress>` : ''}
    <div class="tags">${srcTag(j.source)}</div>
  </div><div class="when">${withDate ? fmtDate(j.created) : LABEL[j.status]}</div></div>`;
}
let hist = [], histShown = 25, active = new Set();
function renderHistory() {
  const f = $('#hq').value.trim().toLowerCase();
  const list = hist.filter(j => !f || ((j.title || '') + ' ' + (j.artist || '')).toLowerCase().includes(f));
  $('#history').innerHTML = (list.slice(0, histShown).map(j => jobRow(j, true)).join('')
    || `<div class="msg">${hist.length ? 'Aucun titre ne correspond à ce filtre.' : 'Rien pour l\'instant. Tes téléchargements apparaîtront ici.'}</div>`)
    + (list.length > histShown ? '<button class="more" data-more>Afficher plus</button>' : '');
}
$('#history').addEventListener('click', e => { if (e.target.closest('[data-more]')) { histShown += 50; renderHistory(); } });
async function loadHistory() {
  try { hist = await getJSON('api/history'); renderHistory(); } catch (_) {}
}
$('#hq').addEventListener('input', () => { histShown = 25; renderHistory(); });

async function loadJobs() {
  try {
    const jobs = await getJSON('api/jobs');
    const running = jobs.filter(j => j.status === 'queued' || j.status === 'downloading');
    const ids = new Set(running.map(j => j.id));
    const someFinished = [...active].some(id => !ids.has(id));
    active = ids;
    current.forEach(r => { const j = r.jobId && jobs.find(x => x.id === r.jobId); if (j) setJob(r, j.status); });
    $('#active-wrap').hidden = !running.length;
    $('#jobs').innerHTML = running.map(j => jobRow(j, false)).join('');
    if (someFinished) { loadHistory(); loadPlaylists(); }
    loadSyncs();
  } catch (_) {}
}

// ---- Connexion, compte, administration
let setupMode = false;
function showLogin(info) {  // info : réponse de api/me (type de comptes, premier compte à créer)
  if (info) {
    setupMode = !!info.setup;
    $('#l-t').textContent = setupMode ? 'Créer le compte administrateur' : 'Connexion';
    $('#l-h').textContent = setupMode ? 'Première utilisation : le code est écrit dans les journaux du conteneur music-orchestrator. Mot de passe : 10 caractères au minimum.'
      : info.accounts === 'local' ? 'Utilise le compte créé par l\'administrateur de cette page.' : 'Utilise ton compte Jellyfin (même identifiant et mot de passe).';
    $('#l-ok').textContent = setupMode ? 'Créer le compte' : 'Se connecter';
    for (const id of ['#lc', '#lp2']) { $(id).hidden = !setupMode; $(id).required = setupMode; $(id).value = ''; }
    $('#lp').autocomplete = setupMode ? 'new-password' : 'current-password';
  }
  clearInterval(timer); timer = null; stopPreview();
  document.querySelectorAll('dialog[open]').forEach(d => d.close());
  $('#app').hidden = true; $('#login').hidden = false; $('#lp').value = ''; $(setupMode ? '#lc' : '#lu').focus();
}
function showApp() {
  $('#login').hidden = true; $('#app').hidden = false;
  $('#menu').hidden = !me.auth_enabled;
  $('#who').textContent = me.name + (me.is_admin ? ' (admin)' : '');
  $('#who-q').textContent = { own:'Qobuz : ta clé', shared:'Qobuz : clé commune' }[me.qobuz.mode] || 'Qobuz : aucune clé';
  $('#b-adm').hidden = !me.is_admin; $('#b-pw').hidden = me.accounts !== 'local';
  current = []; hist = []; active = new Set(); $('#res-wrap').hidden = true; $('#errs').innerHTML = '';
  $('#plbar').hidden = $('#nav').hidden = !me.playlists; syncJson = ''; plInit = false; sel.sync.clear(); shFilter = ''; shKey = '';
  if (me.playlists) loadPlaylists();
  loadTheme(); loadHistory(); loadJobs(); route(); syncOpts();
  clearInterval(timer); timer = setInterval(loadJobs, 3000);
}
async function boot() {
  try { const m = await (await _fetch('api/me')).json(); if (m.authenticated) { me = m; showApp(); } else showLogin(m); }
  catch (_) { showLogin(); }
}
$('#lf').addEventListener('submit', async e => {
  e.preventDefault(); $('#lerr').textContent = '';
  const body = { username: $('#lu').value, password: $('#lp').value }, b = $('#l-ok');
  if (setupMode && body.password !== $('#lp2').value) { $('#lerr').textContent = 'Les deux mots de passe sont différents.'; return; }
  b.disabled = true;
  try {
    me = setupMode ? await getJSON('api/setup', send('POST', { ...body, code: $('#lc').value })) : await getJSON('api/login', send('POST', body));
    $('#lp2').value = $('#lc').value = ''; showApp();
  } catch (err) { $('#lerr').textContent = err.message; }
  b.disabled = false;
});
$('#b-out').addEventListener('click', async () => { await _fetch('api/logout', { method:'POST' }); me = null; boot(); });

$('#b-pw').addEventListener('click', () => { $('#pw-f').reset(); $('#pw-user').value = me.name; $('#pw-err').textContent = ''; $('#d-pw').showModal(); });
$('#pw-f').addEventListener('submit', async e => {
  e.preventDefault(); $('#pw-err').textContent = '';
  if ($('#pw-new').value !== $('#pw-new2').value) { $('#pw-err').textContent = 'Les deux nouveaux mots de passe sont différents.'; return; }
  try { await getJSON('api/account/password', send('PUT', { current: $('#pw-cur').value, new: $('#pw-new').value })); $('#pw-f').reset(); $('#d-pw').close(); }
  catch (err) { $('#pw-err').textContent = err.message; }
});

function accStatus() {
  const q = me.qobuz;
  $('#acc-status').innerHTML = q.mode === 'own' ? `<span class="ok">Ta propre clé est utilisée</span>${q.own_email ? ' (' + esc(q.own_email) + ')' : ''}`
    : q.mode === 'shared' ? '<span class="ok">Tu utilises la clé Qobuz commune.</span> <span class="help">Tu peux ajouter la tienne, elle sera utilisée en priorité.</span>'
    : '<span class="warnt">Aucune clé Qobuz : seule la recherche YouTube Music est disponible.</span> <span class="help">Ajoute ta clé ou demande l\'accès à la clé commune à l\'admin.</span>';
  $('#acc-del').hidden = q.mode !== 'own';
}
$('#b-acc').addEventListener('click', () => { $('#acc-err').textContent = ''; $('#acc-token').value = ''; $('#acc-email').value = me.qobuz.own_email || ''; accStatus(); $('#d-acc').showModal(); });
$('#acc-f').addEventListener('submit', async e => {
  e.preventDefault(); const b = $('#acc-save'); $('#acc-err').textContent = '';
  b.disabled = true; b.textContent = 'Vérification…';
  try {
    me = await getJSON('api/account/qobuz', send('PUT', { email: $('#acc-email').value, token: $('#acc-token').value }));
    accStatus(); showApp(); $('#d-acc').close();
  } catch (err) { $('#acc-err').textContent = err.message; }
  b.disabled = false; b.textContent = 'Vérifier et enregistrer';
});
$('#acc-del').addEventListener('click', async () => {
  try { me = await getJSON('api/account/qobuz', { method:'DELETE' }); accStatus(); showApp(); } catch (err) { $('#acc-err').textContent = err.message; }
});

// Utilisateurs. Comptes Jellyfin : seule la clé commune se règle ici. Comptes locaux : ajout, droits, mot de passe, suppression.
function userRow(u, isLocal) {
  const tags = (u.is_admin ? '<span class="tag">admin</span>' : '') + (u.has_own_key ? '<span class="tag own">clé perso</span>' : '');
  const toggle = (key, label, on, off) => `<label class="switch"><input type="checkbox" data-id="${esc(u.id)}" data-key="${key}" aria-label="${label} : ${esc(u.name)}" ${on ? 'checked' : ''} ${off ? 'disabled' : ''}>${isLocal ? label : ''}</label>`;
  const shared = toggle('use_shared', 'Clé commune', u.use_shared || u.is_admin, u.is_admin);
  if (!isLocal) return `<div class="urow"><div class="n">${esc(u.name)}<div class="tags">${tags}</div></div>${shared}</div>`;
  const self = u.id === me.id;
  return `<div class="urow local"><div class="n">${esc(u.name)}${self ? ' <span class="help">(toi)</span>' : ''}<div class="tags">${tags}</div></div>
    ${shared}${toggle('is_admin', 'Admin', u.is_admin, self)}
    ${self ? '' : `<div class="uacts"><button type="button" data-reset="${esc(u.id)}">Nouveau mot de passe</button><button type="button" class="icon" data-del="${esc(u.id)}" title="Supprimer" aria-label="Supprimer ${esc(u.name)}">${icon('trash')}</button></div>`}</div>`;
}
async function loadUsers() {
  try {
    const isLocal = me.accounts === 'local';
    $('#adm-list').innerHTML = (await getJSON('api/admin/users')).map(u => userRow(u, isLocal)).join('') || '<div class="msg">Aucun utilisateur.</div>';
  } catch (err) { admError(err); }
}
const admError = err => { $('#adm-msg').innerHTML = `<div class="err">${esc(err.message)}</div>`; };
const showPassword = d => { $('#adm-msg').innerHTML = `<div class="newpw">Mot de passe de <b>${esc(d.name)}</b> :<code>${esc(d.password)}</code><span class="help">Copie-le maintenant, il ne sera plus affiché. ${esc(d.name)} pourra le changer dans son menu.</span></div>`; };
$('#b-adm').addEventListener('click', () => {
  $('#adm-msg').innerHTML = ''; $('#adm-name').value = ''; $('#adm-f').hidden = me.accounts !== 'local';
  $('#adm-list').innerHTML = '<div class="msg">Chargement…</div>'; $('#d-adm').showModal(); loadUsers();
});
$('#d-adm').addEventListener('close', () => { $('#adm-msg').innerHTML = ''; });
$('#adm-f').addEventListener('submit', async e => {
  e.preventDefault(); $('#adm-msg').innerHTML = '';
  try { showPassword(await getJSON('api/admin/users', send('POST', { name: $('#adm-name').value }))); $('#adm-name').value = ''; loadUsers(); }
  catch (err) { admError(err); }
});
$('#adm-list').addEventListener('change', async e => {
  const c = e.target.closest('input[data-id]'); if (!c) return;
  try { await getJSON('api/admin/users/' + encodeURIComponent(c.dataset.id), send('PUT', { [c.dataset.key]: c.checked })); if (c.dataset.key === 'is_admin') loadUsers(); }
  catch (err) { c.checked = !c.checked; admError(err); }
});
$('#adm-list').addEventListener('click', async e => {
  const b = e.target.closest('button[data-reset], button[data-del]'); if (!b || !armed(b, 'Confirmer ?')) return;
  const { reset, del } = b.dataset; $('#adm-msg').innerHTML = '';
  try {
    if (reset) showPassword(await getJSON(`api/admin/users/${encodeURIComponent(reset)}/password`, { method:'POST' }));
    else await getJSON('api/admin/users/' + encodeURIComponent(del), { method:'DELETE' });
    loadUsers();
  } catch (err) { admError(err); }
});

// ---- Choix de playlists. « dl » : complétées par les prochains téléchargements (mémorisé) ; « sync » : destination de l'import
let plList = [], plInit = false, picking = 'dl';
const sel = { dl: new Set(), sync: new Set() };
const names = k => plList.filter(p => sel[k].has(p.id)).map(p => p.name).join(', ');
function plRender() {
  $('#dl-dest span').textContent = sel.dl.size ? 'Ajouter à : ' + names('dl') : 'Ajouter à une playlist';
  $('#dl-dest').classList.toggle('on', sel.dl.size > 0);
  $('#sync-dest span').textContent = 'Vers : ' + (names('sync') || 'une nouvelle playlist du même nom');
  $('#sshared-wrap').hidden = sel.sync.size > 0 || !(me && me.auth_enabled);
}
function pickRender() {
  $('#pick-list').innerHTML = plList.map(p => `<label class="check"><input type="checkbox" data-id="${esc(p.id)}" ${sel[picking].has(p.id) ? 'checked' : ''}>
    <span class="n">${esc(p.name)}<span class="help" style="display:block">${p.tracks} titre${p.tracks > 1 ? 's' : ''} · ${p.shared ? 'partagée' : 'perso'}${p.owner && !p.mine ? ' · ' + esc(p.owner) : ''}</span></span></label>`).join('')
    || '<div class="msg" style="padding-left:8px">Aucune playlist pour l\'instant.</div>';
}
function pick(k) {
  picking = k;
  $('#pick-t').textContent = k === 'dl' ? 'Ajouter les téléchargements à' : 'Importer vers';
  $('#pick-h').textContent = k === 'dl' ? 'Chaque téléchargement terminé rejoint les playlists cochées.' : 'Sans choix, une playlist du même nom que la source est créée.';
  pickRender(); $('#d-pick').showModal();
}
$('#dl-dest').addEventListener('click', () => pick('dl'));
$('#sync-dest').addEventListener('click', () => pick('sync'));
$('#pick-ok').addEventListener('click', () => $('#d-pick').close());
$('#pick-list').addEventListener('change', e => {
  const c = e.target.closest('input[data-id]'); if (!c) return;
  c.checked ? sel[picking].add(c.dataset.id) : sel[picking].delete(c.dataset.id);
  local.set('orch_pls', [...sel.dl]); plRender(); dlRefresh();
});
async function loadPlaylists(add) {
  if (!me || !me.playlists) return;
  try { plList = await getJSON('api/playlists'); } catch (_) { return; }
  if (!plInit) { sel.dl = new Set(local.get('orch_pls', [])); plInit = true; }
  if (add) sel[picking].add(add);
  const ids = new Set(plList.map(p => p.id));
  for (const k in sel) sel[k] = new Set([...sel[k]].filter(i => ids.has(i)));  // playlist supprimée ou plus accessible
  local.set('orch_pls', [...sel.dl]); plRender();
  if (add) pickRender();
}
$('#pl-new').addEventListener('click', () => {
  $('#pl-name').value = ''; $('#pl-err').textContent = ''; $('#pl-shared').checked = false;
  $('#pl-shared-wrap').hidden = !me.auth_enabled; $('#d-pl').showModal(); $('#pl-name').focus();
});
$('#pl-f').addEventListener('submit', async e => {
  e.preventDefault(); $('#pl-err').textContent = '';
  try {
    const d = await getJSON('api/playlists', send('POST', { name: $('#pl-name').value, shared: $('#pl-shared').checked }));
    $('#d-pl').close(); await loadPlaylists(d.id);
  } catch (err) { $('#pl-err').textContent = err.message; }
});

// ---- Synchronisation (import d'une playlist Qobuz / YouTube Music / Deezer / Spotify vers des .m3u)
let syncs = [], syncJson = '', openRep = new Set();
const smode = () => $('input[name=smode]:checked').value;
function syncOpts() { $('#sfreq').hidden = $('#smirror-wrap').hidden = smode() !== 'sync'; }
document.querySelectorAll('input[name=smode]').forEach(r => r.addEventListener('change', syncOpts));
$('#sf').addEventListener('submit', async e => {
  e.preventDefault(); $('#serr').textContent = '';
  const url = $('#surl').value.trim(); if (!url) { $('#surl').focus(); return; }
  const btn = $('#sf .primary'); btn.disabled = true; btn.textContent = 'Lecture…';
  try {
    await getJSON('api/syncs', send('POST', { url, mode: smode(), playlists: [...sel.sync], mirror: smode() === 'sync' && $('#smirror').checked,
      frequency_hours: +$('#sfreq').value, shared: !sel.sync.size && $('#sshared').checked }));
    $('#surl').value = ''; sel.sync.clear(); await loadPlaylists(); await loadSyncs(true);
  } catch (err) { $('#serr').textContent = err.message; }
  btn.disabled = false; btn.textContent = 'Importer';
});
async function loadSyncs(force) {
  if (!me || !me.playlists) return;
  try {
    const r = await fetch('api/syncs'); if (!r.ok) return;
    const txt = await r.text();
    if (!force && (txt === syncJson || document.activeElement.closest('#syncs select') || $('#syncs [data-armed="1"]'))) return;  // ne pas redessiner sous la main de l'utilisateur
    syncJson = txt; syncs = JSON.parse(txt); renderSyncs(); loadSyncHistory();
  } catch (_) {}
}
const FREQ = { 6:'Toutes les 6 h', 24:'Chaque jour', 168:'Chaque semaine' };
function syncCard(x) {
  const rep = x.report, p = x.progress || {};
  const stat = (n, label, cls) => `<div><b class="${n && cls || ''}">${n}</b>${label}</div>`;
  let body;
  if (x.running) {
    body = `<div class="line">${esc(p.phase || 'En attente')}${p.total ? ` · ${p.done} sur ${p.total}` : ''}</div>
      <progress ${p.total ? `max="${p.total}" value="${p.done}"` : 'max="1" value="0"'}></progress>${p.current ? `<div class="line">${esc(p.current)}</div>` : ''}`;
  } else if (rep && rep.error) {
    body = `<div class="err">Erreur : ${esc(rep.error)}</div><div class="line">${fmtDate(rep.finished)}</div>`;
  } else if (rep) {
    body = `<div class="stats">${stat(rep.total, 'titres')}${stat(rep.present, 'déjà présents')}${stat(rep.downloaded, 'téléchargés', 'ok')}${rep.missing.length ? stat(rep.missing.length, rep.missing.length > 1 ? 'introuvables' : 'introuvable', 'warnt') : ''}${rep.failed.length ? stat(rep.failed.length, 'en échec', 'err') : ''}${rep.removed ? stat(rep.removed, 'retirés') : ''}</div>
      <div class="line">Vérifiée le ${fmtDate(rep.finished)}${x.active && x.next_run ? ', prochaine le ' + fmtDate(x.next_run) : ''}</div>`;
  } else body = '<div class="line">En attente…</div>';
  const li = m => esc(m.artist + ' — ' + m.title);
  const details = rep && !x.running ? [
    ...(rep.warnings || []).map(w => `<div class="warnt">${esc(w)}</div>`),
    rep.missing.length ? `<div><b>Introuvables</b> (ni sur Qobuz ni sur YouTube Music)<br>${rep.missing.map(li).join('<br>')}</div>` : '',
    rep.failed.length ? `<div><b>En échec</b> (réessayés à la prochaine synchro)<br>${rep.failed.map(m => li(m) + ' : ' + esc(m.error)).join('<br>')}</div>` : ''].join('') : '';
  const freqs = [...new Set([x.frequency_hours, 6, 24, 168])].sort((a, b) => a - b);
  return `<div class="item sc box" data-id="${esc(x.id)}">
    <div class="top"><div class="meta"><div class="title" title="${esc(x.title)}">${esc(x.title)}</div>
      <div class="sub" title="${esc(x.targets.join(', '))}">Vers ${x.targets.map(esc).join(', ')}${!x.mine ? ' · ' + esc(x.owner) : ''}</div></div>
      <span class="tag src ${esc(x.provider)}">${esc(x.provider_name)}</span></div>
    ${body}
    ${details ? `<details data-id="${esc(x.id)}" ${openRep.has(x.id) ? 'open' : ''}><summary>Voir les problèmes</summary>${details}</details>` : ''}
    <div class="acts">
      <button data-a="run" ${x.running ? 'disabled' : ''}>${icon('sync')}Synchroniser</button>
      <button data-a="toggle" class="${x.active ? '' : 'primary'}">${x.active ? 'Mettre en pause' : 'Garder synchronisée'}</button>
      ${x.active ? `<select data-a="freq" aria-label="Fréquence">${freqs.map(h => `<option value="${h}" ${h === x.frequency_hours ? 'selected' : ''}>${FREQ[h] || 'Toutes les ' + h + ' h'}</option>`).join('')}</select>` : ''}
      <button data-a="hist" title="Voir les titres téléchargés par cette synchro">Historique</button>
    </div>
    <div class="foot"><label class="switch help"><input type="checkbox" data-a="mirror" ${x.mirror ? 'checked' : ''}> Retirer les titres supprimés de la source</label>
      <button data-a="del" class="ghost icon" title="Supprimer la synchro" aria-label="Supprimer la synchro">${icon('trash')}</button></div></div>`;
}
function renderSyncs() {
  $('#nav-dot').hidden = !syncs.some(x => x.running);
  $('#syncs').className = syncs.length ? 'syncs' : '';
  $('#syncs').innerHTML = syncs.map(syncCard).join('') || '<div class="msg">Aucune playlist importée. Colle un lien ci-dessus pour commencer.</div>';
}
$('#syncs').addEventListener('toggle', e => {
  const d = e.target.closest('details[data-id]'); if (d) d.open ? openRep.add(d.dataset.id) : openRep.delete(d.dataset.id);
}, true);
async function syncCall(id, method, path, body) {
  $('#serr').textContent = '';
  try { await getJSON('api/syncs/' + id + (path || ''), send(method, body)); } catch (err) { $('#serr').textContent = err.message; }
  await loadSyncs(true);
}
$('#syncs').addEventListener('click', e => {
  const b = e.target.closest('button[data-a]'); if (!b) return;
  const id = b.closest('.sc').dataset.id, x = syncs.find(s => s.id === id), a = b.dataset.a;
  if (a === 'run') syncCall(id, 'POST', '/run');
  else if (a === 'toggle') syncCall(id, 'PATCH', '', { active: !x.active });
  else if (a === 'hist') { shFilter = id; shLimit = 100; loadSyncHistory(); $('#sh-wrap').scrollIntoView({ behavior:'smooth' }); }
  else if (a === 'del' && armed(b, 'Confirmer ? (musique et playlist conservées)')) syncCall(id, 'DELETE');
});
$('#syncs').addEventListener('change', e => {
  const t = e.target.closest('[data-a]'); if (!t) return;
  const id = t.closest('.sc').dataset.id;
  if (t.dataset.a === 'freq') syncCall(id, 'PATCH', '', { frequency_hours: +t.value });
  else if (t.dataset.a === 'mirror') syncCall(id, 'PATCH', '', { mirror: t.checked });
});

// Titres téléchargés par les synchros, tous ou pour une seule
let shFilter = '', shLimit = 100, shKey = '';
async function loadSyncHistory() {
  if (!me || !me.playlists || $('#p-synchro').hidden) return;
  if (shFilter && !syncs.some(x => x.id === shFilter)) shFilter = '';  // synchro supprimée
  const opts = '<option value="">Toutes les playlists</option>' + syncs.map(x => `<option value="${esc(x.id)}">${esc(x.title)}</option>`).join('');
  if ($('#sh-filter').dataset.o !== opts) { $('#sh-filter').innerHTML = opts; $('#sh-filter').dataset.o = opts; }
  $('#sh-filter').value = shFilter;
  const p = new URLSearchParams({ limit: shLimit + 1 }); if (shFilter) p.set('sync_id', shFilter);
  try {
    const rows = await getJSON('api/syncs/history?' + p), key = p + '|' + JSON.stringify(rows);
    if (p.get('sync_id') !== (shFilter || null) || key === shKey) return;
    shKey = key;
    $('#sh').innerHTML = (rows.slice(0, shLimit).map(h => `<div class="row hrow"><div class="state completed">${icon('check')}</div><div class="meta">
        <div class="title">${esc(h.title)}</div>
        <div class="sub">${[h.artist, h.album, !shFilter && 'via ' + h.sync_title, seeAll() && h.owner_name].filter(Boolean).map(esc).join(' · ')}</div>
        <div class="tags">${srcTag(h.source)}</div></div><div class="when">${fmtDate(h.created)}</div></div>`).join('')
      || `<div class="msg">${shFilter ? 'Cette playlist n\'a encore rien téléchargé.' : 'Les titres téléchargés par tes synchros apparaîtront ici.'}</div>`)
      + (rows.length > shLimit && shLimit < 1900 ? '<button class="more" data-more>Afficher plus</button>' : '');
  } catch (_) {}
}
$('#sh-filter').addEventListener('change', e => { shFilter = e.target.value; shLimit = 100; loadSyncHistory(); });
$('#sh').addEventListener('click', e => { if (e.target.closest('[data-more]')) { shLimit += 100; loadSyncHistory(); } });

boot();
