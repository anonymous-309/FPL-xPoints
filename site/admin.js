(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
  // SHA-256 of the password. This only keeps casual visitors out: the GitHub token is what allows saving.
  const PASS = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad';
  const TOKEN_KEY = 'admin-gh-token';
  const REPO = (() => {
    const owner = location.hostname.endsWith('.github.io') ? location.hostname.split('.')[0] : 'anonymous-309';
    const name = location.pathname.split('/').filter(Boolean)[0] || 'FPL-xPoints';
    return `${owner}/${name.endsWith('.html') ? 'FPL-xPoints' : name}`;
  })();
  const MIN_API = `https://api.github.com/repos/${REPO}/contents/admin_minutes.json`;
  const INJ_API = `https://api.github.com/repos/${REPO}/contents/admin_injuries.json`;
  const EMPTY_INJ = { manual: [], startOverrides: {} };
  const PEN_API = `https://api.github.com/repos/${REPO}/contents/admin_pens.json`;
  const EMPTY_PEN = { teams: {}, dismissed: [], approved: [] };
  // Writing this file is a push to main, which starts a site update (the same run as the schedule).
  const REFRESH_API = `https://api.github.com/repos/${REPO}/contents/admin_refresh.json`;
  // Writing this file is a push to main, which starts the replay workflow: every finished gameweek replayed, then
  // this site's benchmark numbers worked out again (site/bench.json).
  const BENCH_API = `https://api.github.com/repos/${REPO}/contents/admin_bench.json`;
  window.benchRepo = REPO;
  const state = { players: [], admin: {}, inj: { manual: [], startOverrides: {} }, auto: [], pens: { teams: {}, dismissed: [], approved: [] }, penCheck: [], penOrders: {}, pos: { inj: '', min: '' }, tab: 'abs', busy: false };

  const store = {
    get: (k, s = localStorage) => { try { return s.getItem(k); } catch (e) { return null; } },
    set: (k, v, s = localStorage) => { try { s.setItem(k, v); } catch (e) { /* this visit only */ } },
    del: (k, s = localStorage) => { try { s.removeItem(k); } catch (e) { /* fine */ } },
  };
  async function sha256(text) {
    const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
    return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  const b64 = (text) => { const bytes = new TextEncoder().encode(text); let s = ''; bytes.forEach((b) => { s += String.fromCharCode(b); }); return btoa(s); };
  const unb64 = (text) => new TextDecoder().decode(Uint8Array.from(atob(text.replace(/\s/g, '')), (c) => c.charCodeAt(0)));
  function fail(msg) { $('error').textContent = msg; $('error').hidden = false; }
  const headers = () => ({ Authorization: `Bearer ${store.get(TOKEN_KEY)}`, Accept: 'application/vnd.github+json' });
  const when = () => new Date().toLocaleTimeString('en-GB', { timeStyle: 'short' });
  const label = (p) => `${p.name} · ${p.team} ${p.position}`;
  const formula = (p) => Math.round(p.minModel ?? p.minUsual);

  async function ghGet(url, empty) {
    const r = await fetch(`${url}?ref=main`, { headers: headers(), cache: 'no-store' });
    if (r.status === 404) return { data: empty, sha: null };
    if (r.status === 401 || r.status === 403) throw new Error('token');
    if (!r.ok) throw new Error(String(r.status));
    const j = await r.json();
    return { data: JSON.parse(unb64(j.content) || 'null') || empty, sha: j.sha };
  }
  async function ghPut(url, data, sha, message) {
    const body = { message: message.slice(0, 200), content: b64(JSON.stringify(data, null, 1) + '\n'), branch: 'main' };
    if (sha) body.sha = sha;
    const r = await fetch(url, { method: 'PUT', headers: { ...headers(), 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (r.status === 401 || r.status === 403 || r.status === 404) throw new Error('token');
    if (!r.ok) throw new Error(String(r.status));
  }

  // Each change is saved straight away: read the latest file, apply the change to it, write it back.
  async function commit(url, empty, change, message, statusId) {
    if (state.busy) return false;
    state.busy = true;
    $(statusId).textContent = 'Saving…';
    $('error').hidden = true;
    try {
      const latest = await ghGet(url, empty);
      const next = change(JSON.parse(JSON.stringify(latest.data)));
      await ghPut(url, next, latest.sha, message);
      $(statusId).textContent = `Saved at ${when()}. The site uses it in about 10 minutes.`;
      return next;
    } catch (e) {
      $(statusId).textContent = '';
      fail(e.message === 'token' ? 'GitHub refused the token. Tap Forget token and enter one with Contents: Read and write on FPL-xPoints.'
        : `Could not save (${e.message}). Try again.`);
      return false;
    } finally { state.busy = false; }
  }

  // ---- shared player picker (position buttons + team) ----
  function pickList(kind) {
    const team = $(`${kind}Team`).value, pos = state.pos[kind];
    const list = state.players.filter((p) => (!pos || p.position === pos) && (!team || p.team === team))
      .slice().sort((a, b) => a.name.localeCompare(b.name));
    $(`${kind}Players`).replaceChildren(...list.map((p) => el('option', { value: label(p) })));
  }
  function findPlayer(text) {
    const q = text.trim().toLowerCase();
    return state.players.find((x) => label(x).toLowerCase() === q) || state.players.find((x) => x.name.toLowerCase() === q) || null;
  }
  const playerCell = (name, sub) => el('td', { className: 'player' }, el('b', { textContent: name }), el('span', { textContent: sub }));

  // ---- Absences ----
  function renderInjuries() {
    const del = (m) => el('button', { type: 'button', className: 'reset', textContent: 'Delete', onclick: async () => {
      const next = await commit(INJ_API, EMPTY_INJ, (d) => ({ manual: (d.manual || []).filter((x) => x.id !== m.id), startOverrides: d.startOverrides || {} }),
        `Admin injuries: removed ${m.name} GW${m.startGw}`, 'injSaved');
      if (next) { state.inj = next; renderInjuries(); renderMinutes(); }
    } });
    const manual = state.inj.manual.slice().sort((a, b) => b.startGw - a.startGw || a.name.localeCompare(b.name));
    $('injManual').tBodies[0].replaceChildren(...(manual.length ? manual.map((m) => el('tr', {},
      playerCell(m.name, `${m.team} ${m.position || ''}`),
      el('td', { textContent: m.type || 'Injury' }),
      el('td', { textContent: `GW${m.startGw}` }), el('td', { textContent: m.endGw ? `GW${m.endGw}` : 'Still out' }),
      el('td', { className: 'note', textContent: m.note || '' }), el('td', {}, del(m))))
      : [el('tr', {}, el('td', { colSpan: 6, className: 'none', textContent: 'None yet.' }))]));
    const byId = new Map(state.players.map((p) => [p.id, p]));
    $('injAuto').tBodies[0].replaceChildren(...(state.auto.length ? state.auto.map((r) => {
      const auto = r.startGwAuto ?? r.startGw;
      const mine = state.inj.startOverrides[r.id];
      const input = el('input', { className: 'xmin-input', type: 'number', min: 1, max: 38, inputMode: 'numeric', value: mine ?? '', placeholder: `GW${auto}` });
      input.setAttribute('aria-label', `Start gameweek for ${r.name}`);
      input.addEventListener('change', async () => {
        const n = Math.round(Number(input.value));
        const clear = input.value.trim() === '' || n === auto;
        if (!clear && !(n >= 1 && n <= 38)) { input.value = mine ?? ''; return; }
        const next = await commit(INJ_API, EMPTY_INJ, (d) => {
          const so = { ...(d.startOverrides || {}) };
          if (clear) delete so[r.id]; else so[r.id] = n;
          return { manual: d.manual || [], startOverrides: so };
        }, `Admin injuries: ${r.name} start ${clear ? 'from the log' : 'GW' + n}`, 'injSaved');
        if (next) state.inj = next;
        renderInjuries();
      });
      const p = byId.get(r.pid);
      return el('tr', {}, playerCell(r.name, `${r.team} ${p ? p.position : ''}`),
        el('td', { textContent: `GW${auto}` }), el('td', { className: mine !== undefined ? 'fut edited' : 'fut' }, input), el('td', { className: 'note', textContent: r.news || '' }));
    }) : [el('tr', {}, el('td', { colSpan: 4, className: 'none', textContent: 'Nobody is out right now.' }))]));
  }

  $('injAdd').addEventListener('submit', async (e) => {
    e.preventDefault();
    const p = findPlayer($('injPlayer').value);
    const start = Math.round(Number($('injStart').value)), endText = $('injEnd').value.trim(), end = endText === '' ? null : Math.round(Number(endText));
    if (!p) { fail('Pick a player from the list.'); return; }
    if (!(start >= 1 && start <= 38) || (end !== null && !(end >= start && end <= 38))) { fail('Start GW must be 1-38, and End GW empty or not before Start GW.'); return; }
    const entry = { id: `${p.id}-admin-GW${start}-${Date.now().toString(36)}`, pid: p.id, name: p.name, team: p.team, position: p.position,
      type: $('injType').value, startGw: start, endGw: end, note: $('injNote').value.trim(), at: new Date().toISOString() };
    const next = await commit(INJ_API, EMPTY_INJ, (d) => ({ manual: [...(d.manual || []), entry], startOverrides: d.startOverrides || {} }),
      `Admin injuries: ${p.name} ${entry.type} GW${start}${end ? '-' + end : '+'}`, 'injSaved');
    if (next) { state.inj = next; $('injAdd').reset(); renderInjuries(); renderMinutes(); }
  });

  // ---- Minutes ----
  function renderMinutes() {
    const byId = new Map(state.players.map((p) => [p.id, p]));
    const rows = Object.entries(state.admin).map(([pid, v]) => ({ pid, v, p: byId.get(pid) }))
      .sort((a, b) => (a.p ? a.p.name : a.v.name || a.pid).localeCompare(b.p ? b.p.name : b.v.name || b.pid));
    $('minSet').tBodies[0].replaceChildren(...(rows.length ? rows.map(({ pid, v, p }) => el('tr', {},
      playerCell(p ? p.name : v.name || pid, p ? `${p.team} ${p.position} £${p.price.toFixed(1)}` : v.team || 'Not in the current data'),
      el('td', { className: 'usual', textContent: p ? formula(p) : '–' }),
      el('td', { className: 'usual admin-set', textContent: v.min }),
      el('td', {}, el('button', { type: 'button', className: 'reset', textContent: 'Delete', onclick: async () => {
        const next = await commit(MIN_API, {}, (d) => { delete d[pid]; return d; }, `Admin minutes: ${p ? p.name : pid} back to the formula`, 'saved');
        if (next) { state.admin = next; renderMinutes(); }
      } }))))
      : [el('tr', {}, el('td', { colSpan: 4, className: 'none', textContent: 'None yet. Every player uses the formula.' }))]));
    const n = rows.length, a = state.inj.manual.length;
    $('status').textContent = `${n} player${n === 1 ? '' : 's'} with admin minutes, ${a} absence${a === 1 ? '' : 's'} added`;
  }

  function showFormula() {
    const p = findPlayer($('minPlayer').value);
    $('minFormula').textContent = p ? `${formula(p)} min` : '–';
    if (p && state.admin[p.id] && $('minValue').value === '') $('minValue').value = state.admin[p.id].min;
  }
  $('minPlayer').addEventListener('input', showFormula);
  $('minAdd').addEventListener('submit', async (e) => {
    e.preventDefault();
    const p = findPlayer($('minPlayer').value);
    const v = Math.round(Number($('minValue').value));
    if (!p) { fail('Pick a player from the list.'); return; }
    if (!($('minValue').value.trim() !== '' && v >= 0 && v <= 90)) { fail('Admin min must be 0-90.'); return; }
    const next = await commit(MIN_API, {}, (d) => ({ ...d, [p.id]: { min: v, name: p.name, team: p.team } }), `Admin minutes: ${p.name} ${v}`, 'saved');
    if (next) { state.admin = next; $('minAdd').reset(); $('minFormula').textContent = '–'; renderMinutes(); }
  });

  // ---- Penalty order ----
  const penList = (l) => l.map((x, i) => `${x.order ?? i + 1}. ${x.name}`).join(', ');
  function renderPens() {
    const fresh = (d) => ({ teams: d.teams || {}, dismissed: d.dismissed || [], approved: d.approved || [] });
    // approved and ignored matches are kept (key in approved / dismissed): shown under Handled, to change later
    const status = (c) => (state.pens.dismissed.includes(c.key) ? 'ignored' : state.pens.approved.includes(c.key) ? 'approved' : '');
    const card = (c) => {
      const listedOn = c.onPitch.filter((x) => x.order != null), others = c.onPitch.filter((x) => x.order == null && x.id !== c.taker.id);
      // the taker's slot in the new order (1 = first), the others keep their order around him
      const rest = c.suggested.filter((x) => x.id !== c.taker.id);
      const slot = el('select', {}, ...c.suggested.map((_, i) => el('option', { value: String(i + 1), textContent: `no. ${i + 1}` })));
      slot.setAttribute('aria-label', `Penalty order for ${c.taker.name}`);
      const newOrder = () => { const l = rest.slice(); l.splice(Number(slot.value) - 1, 0, c.suggested.find((x) => x.id === c.taker.id)); return l; };
      const preview = el('p', { className: 'meta' });
      const showPreview = () => { preview.textContent = `New order: ${penList(newOrder())}`; };
      slot.addEventListener('change', showPreview);
      showPreview();
      const approve = el('button', { type: 'button', className: 'toggle save', textContent: 'Approve', onclick: async () => {
        const l = newOrder(), order = l.map((x) => x.id), names = l.map((x) => x.name);
        const next = await commit(PEN_API, EMPTY_PEN, (d) => { const n = fresh(d); n.teams[c.team] = { order, names, gw: c.gw, key: c.key, at: new Date().toISOString() };
          n.dismissed = n.dismissed.filter((k) => k !== c.key); if (!n.approved.includes(c.key)) n.approved.push(c.key); return n; },
          `Admin pens: ${c.team} ${names.join(', ')}`, 'penSaved');
        if (next) { state.pens = fresh(next); renderPens(); }
      } });
      const ignore = el('button', { type: 'button', className: 'reset', textContent: 'Ignore', onclick: async () => {
        const next = await commit(PEN_API, EMPTY_PEN, (d) => { const n = fresh(d); n.approved = n.approved.filter((k) => k !== c.key); if (!n.dismissed.includes(c.key)) n.dismissed.push(c.key); return n; },
          `Admin pens: ignore GW${c.gw} ${c.team} ${c.taker.name}`, 'penSaved');
        if (next) { state.pens = fresh(next); renderPens(); }
      } });
      const st = status(c);
      const reopen = el('button', { type: 'button', className: 'reset', textContent: 'Back to To check', onclick: async () => {
        const next = await commit(PEN_API, EMPTY_PEN, (d) => { const n = fresh(d); n.dismissed = n.dismissed.filter((k) => k !== c.key); n.approved = n.approved.filter((k) => k !== c.key); return n; },
          `Admin pens: reopen GW${c.gw} ${c.team} ${c.taker.name}`, 'penSaved');
        if (next) { state.pens = fresh(next); renderPens(); }
      } });
      return el('div', { className: st ? 'pen-card handled' : 'pen-card' },
        ...(st ? [el('p', { className: 'pen-status', textContent: st === 'ignored' ? 'Ignored' : 'Approved' })] : []),
        el('p', {}, el('b', { textContent: `GW${c.gw} ${c.team} v ${c.opp}, ${c.minute}: ` }),
          `${c.taker.name}${c.taker.order ? ` (no. ${c.taker.order})` : ' (not listed)'} ${c.result} the penalty.`),
        el('p', {}, 'Listed takers on the pitch: ', el('b', { textContent: listedOn.map((x) => `${x.order}. ${x.name}`).join(', ') })),
        el('p', { className: 'meta' }, `Also on the pitch: ${others.map((x) => x.name).join(', ')}`),
        ...(c.sameMinute.length ? [el('p', { className: 'meta', textContent: `Substitution in the same minute (before or after the penalty is not known): ${c.sameMinute.join('; ')}` })] : []),
        el('p', { className: 'meta' }, `Order now${c.admin ? ' (admin)' : ' (FPL)'}: ${penList(c.current)}`),
        preview,
        el('p', { className: 'pen-actions' }, el('label', {}, `Put ${c.taker.name} at `, slot), ' ', approve, ' ', ...(st === 'ignored' ? [] : [ignore, ' ']), ...(st ? [reopen] : [])));
    };
    const open = state.penCheck.filter((c) => !status(c)), handled = state.penCheck.filter((c) => status(c));
    $('penCheck').replaceChildren(...(open.length ? open.map(card) : [el('p', { className: 'meta', textContent: 'Nothing to check: every penalty this season went to the first listed taker on the pitch, or was approved or ignored.' })]));
    $('penHandled').replaceChildren(...(handled.length ? handled.map(card) : [el('p', { className: 'meta', textContent: 'None yet.' })]));
    const rows = Object.entries(state.pens.teams).sort((a, b) => a[0].localeCompare(b[0]));
    $('penSet').tBodies[0].replaceChildren(...(rows.length ? rows.map(([team, v]) => el('tr', {},
      el('td', { className: 'player' }, el('b', { textContent: team }), el('span', { textContent: v.gw ? `from GW${v.gw}` : '' })),
      el('td', { className: 'note', textContent: (v.names || []).map((n, i) => `${i + 1}. ${n}`).join(', ') }),
      el('td', { className: 'note', textContent: ((state.penOrders[team] || {}).fpl || []).map((n, i) => `${i + 1}. ${n}`).join(', ') || '–' }),
      el('td', {}, el('button', { type: 'button', className: 'reset', textContent: 'Delete', onclick: async () => {
        const next = await commit(PEN_API, EMPTY_PEN, (d) => { const n = fresh(d); delete n.teams[team]; return n; }, `Admin pens: ${team} back to FPL order`, 'penSaved');
        if (next) { state.pens = fresh(next); renderPens(); }
      } }))))
      : [el('tr', {}, el('td', { colSpan: 4, className: 'none', textContent: 'None yet. Every club uses FPL\'s order.' }))]));
  }

  // ---- tabs, sign-in, loading ----
  function showTab(name) {
    state.tab = ['min', 'pen', 'bak', 'bench'].includes(name) ? name : 'abs';
    store.set('admin-tab', state.tab);
    if (state.tab === 'bak') loadBackups();
    if (state.tab === 'bench' && window.loadBench) window.loadBench();
    [['tab-abs', 'abs', 'injPanel'], ['tab-min', 'min', 'panel'], ['tab-pen', 'pen', 'penPanel'], ['tab-bak', 'bak', 'bakPanel'], ['tab-bench', 'bench', 'benchPanel']].forEach(([tab, key, panel]) => {
      $(tab).setAttribute('aria-selected', String(state.tab === key));
      $(tab).tabIndex = state.tab === key ? 0 : -1;
      $(panel).hidden = state.tab !== key;
    });
    $('error').hidden = true;
  }

  async function openPanel() {
    $('gate').hidden = true;
    if (!store.get(TOKEN_KEY)) { $('tokenForm').hidden = false; return; }
    $('tokenForm').hidden = true;
    $('error').hidden = true;
    try {
      const [data, inj, log, mins, pens] = await Promise.all([fetch('data.json', { cache: 'no-store' }).then((r) => r.json()), ghGet(INJ_API, EMPTY_INJ),
        fetch('injury_log.json', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : [])).catch(() => []), ghGet(MIN_API, {}), ghGet(PEN_API, EMPTY_PEN)]);
      state.pens = { teams: pens.data.teams || {}, dismissed: pens.data.dismissed || [], approved: pens.data.approved || [] };
      state.penCheck = data.penCheck || [];
      state.penOrders = data.penOrders || {};
      state.inj = { manual: inj.data.manual || [], startOverrides: inj.data.startOverrides || {} };
      state.admin = mins.data || {};
      state.auto = log.filter((r) => !r.manual && r.status === 'out').sort((a, b) => a.name.localeCompare(b.name));
      state.players = data.players.slice();
      const teams = [...new Set(state.players.map((p) => p.team))].sort();
      ['injTeam', 'minTeam'].forEach((id) => $(id).replaceChildren(el('option', { value: '', textContent: 'All' }), ...teams.map((t) => el('option', { value: t, textContent: t }))));
      $('tabs').hidden = false;
      $('refreshBox').hidden = false;
      $('lastUpdate').textContent = `Site data from ${new Date(data.updatedAt).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' })}. It updates by itself at 00:30 UK time (30 minutes after the price changes) and 10:00 UK time, every 2 hours in the 24 hours before a deadline, and after every save here.`;
      showTab(store.get('admin-tab') || 'abs');
      pickList('inj');
      pickList('min');
      renderInjuries();
      renderMinutes();
      renderPens();
    } catch (e) {
      if (e.message === 'token') { store.del(TOKEN_KEY); $('tokenForm').hidden = false; fail('GitHub refused the token. Enter a token with Contents: Read and write on FPL-xPoints.'); } else fail('Could not load the players. Reload the page to try again.');
    }
  }

  ['inj', 'min'].forEach((kind) => {
    const form = $(`${kind}Pick`);
    form.querySelectorAll('.seg button').forEach((b) => b.addEventListener('click', () => {
      state.pos[kind] = b.dataset.pos;
      form.querySelectorAll('.seg button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      pickList(kind);
    }));
    $(`${kind}Team`).addEventListener('change', () => pickList(kind));
    form.addEventListener('submit', (e) => e.preventDefault());
  });
  [['tab-abs', 'abs'], ['tab-min', 'min'], ['tab-pen', 'pen'], ['tab-bak', 'bak'], ['tab-bench', 'bench']].forEach(([id, name]) => $(id).addEventListener('click', () => showTab(name)));
  // the saved copies before each deadline (archive/index.json, written when the site is built)
  function loadBackups() {
    fetch('archive/index.json', { cache: 'no-cache' }).then((r) => (r.ok ? r.json() : [])).catch(() => []).then((list) => {
      const rows = (list || []).slice().sort((a, b) => (b.season + String(b.gw).padStart(2, '0') + (b.replay ? 0 : 1)).localeCompare(a.season + String(a.gw).padStart(2, '0') + (a.replay ? 0 : 1)))
        .map((x) => {
          const q = `?archive=${x.path || `${x.season}/gw${x.gw}`}`;
          const pages = [['index.html', 'xPoints'], ['minutes.html', 'Minutes']].concat(x.replay ? [] : [['teamnews.html', 'Team news']]);
          const links = el('td', {}, ...pages.flatMap(([href, label], i) => [i ? ' · ' : '', el('a', { href: href + q, textContent: label })]));
          return el('tr', {}, el('td', { textContent: `GW${x.gw} (${x.season})${x.replay ? ' · replay, today\'s formulas' : ' · saved before the deadline'}` }),
            el('td', { textContent: x.saved ? new Date(x.saved).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' }) : '–' }), links);
        });
      $('bakRows').replaceChildren(...(rows.length ? rows : [el('tr', {}, el('td', { colSpan: 3, textContent: 'No backups yet.' }))]));
    });
  }
  $('tabs').addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    const keys = ['abs', 'min', 'pen', 'bak', 'bench'];
    const i = (keys.indexOf(state.tab) + (e.key === 'ArrowRight' ? 1 : keys.length - 1)) % keys.length;
    showTab(keys[i]);
    $(`tab-${keys[i]}`).focus();
  });
  $('gate').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (await sha256($('pass').value) === PASS) { store.set('admin-open', '1', sessionStorage); openPanel(); } else { fail('Wrong password.'); $('pass').value = ''; }
  });
  $('tokenForm').addEventListener('submit', (e) => { e.preventDefault(); store.set(TOKEN_KEY, $('token').value.trim()); $('token').value = ''; openPanel(); });
  $('forget').addEventListener('click', () => { store.del(TOKEN_KEY); ['panel', 'injPanel', 'penPanel', 'bakPanel', 'benchPanel', 'tabs', 'refreshBox'].forEach((id) => { $(id).hidden = true; }); $('tokenForm').hidden = false; });
  // Fresh FPL data (team news, prices, minutes, fixtures) now, without waiting for the schedule.
  $('benchRun').addEventListener('click', async () => {
    const ok = await commit(BENCH_API, {}, () => ({ requestedAt: new Date().toISOString() }), 'Admin: update the benchmark', 'benchStatus');
    if (ok) { $('benchStatus').textContent = `Started at ${when()}. About 40 minutes; this tab shows the new numbers when it is done (reopen it then).`; if (window.benchRunState) window.benchRunState(); }
  });
  $('refresh').addEventListener('click', async () => {
    const ok = await commit(REFRESH_API, {}, () => ({ requestedAt: new Date().toISOString() }), 'Admin: update the site now', 'refreshStatus');
    if (ok) $('refreshStatus').textContent = `Update started at ${when()}. New data is on the site in about 10 minutes; reload then.`;
  });

  if (store.get('admin-open', sessionStorage)) openPanel();
})();
