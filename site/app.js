// search without accents: Guéhi = guehi, Groß = gross
function foldName(x) { return String(x || '').replace(/ß/g, 'ss').replace(/[øØ]/g, 'o').replace(/[æÆ]/g, 'ae').replace(/[łŁ]/g, 'l').replace(/[đĐ]/g, 'd').replace(/ı/g, 'i').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase(); }
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  // xPoints (xMin Final) page: the same table with each player's minutes from the position model (xmin_final.json)
  // in place of xMin; the viewer's own minute edits are not used there.
  const FINAL = !!window.XPOINTS_FINAL;
  const state = { data: null, pos: '', sort: 'decay', dir: -1, overrides: FINAL ? {} : XMin.load() };
  const FIN = {};   // gameweek -> player id -> xMin Final per match
  const APP = {};   // gameweek -> [minutes, appearance points] curve of the model that week
  const finMin = (p, g) => (FIN[g] ? (FIN[g][p.id] || 0) : null);
  // appearance points the model gives for m minutes that week (5-minute bins of its own players, never lower for more)
  function appAt(g, m) {
    const c = APP[g];
    if (!c) return Math.min(2, m / 45);
    if (m <= c[0][0]) return c[0][1] * m / Math.max(1, c[0][0]);
    for (let i = 1; i < c.length; i++) if (m <= c[i][0]) { const [x0, y0] = c[i - 1], [x1, y1] = c[i]; return y0 + (y1 - y0) * (m - x0) / (x1 - x0); }
    return c[c.length - 1][1];
  }
  function buildFinal(data, fin) {
    const per = fin.gws || { [fin.gw]: fin.players };
    Object.entries(per).forEach(([g, pl]) => { FIN[g] = pl; });
    data.gws.forEach((g) => {
      const bins = {};
      data.players.forEach((p) => { const d = p.byGw[g]; if (d && d.parts && d.opp.length === 1) (bins[Math.min(18, Math.floor(d.xmin / 5))] = bins[Math.min(18, Math.floor(d.xmin / 5))] || []).push(d.parts.app); });
      let top = 0;
      const c = [[0, 0]].concat(Object.keys(bins).map(Number).sort((a, b) => a - b).map((k) => { top = Math.max(top, bins[k].reduce((a, b) => a + b, 0) / bins[k].length); return [k * 5 + 2.5, top]; }), [[90, Math.max(top, 2)]]);
      APP[g] = c;
    });
  }
  // his points that week at xMin Final: every part but appearance in proportion to the minutes, appearance by the
  // model's own curve (the clean sheet part already uses xMin Final, from the model run)
  function finalView(p, g) {
    const d = p.byGw[g];
    if (!d) return null;
    const F = finMin(p, g);
    if (F === null) return d;
    const n = d.opp.length, X = d.xmin / Math.max(1, n);
    const parts = {};
    Object.entries(d.parts).forEach(([k, v]) => {
      if (k === 'app') return;
      parts[k] = X >= 5 ? v * F / X : ((d.full || {})[k] || 0) * n * Math.min(1, F / 90);
    });
    parts.app = d.parts.app + n * (appAt(g, F) - appAt(g, X));
    return { ...d, parts, xpts: Object.values(parts).reduce((a, b) => a + b, 0), xmin: F * n, mins: Array(n).fill(F), xg: d.xg * (X > 0 ? F / X : 0), xa: d.xa * (X > 0 ? F / X : 0) };
  }
  const PARTS = { app: 'Appearance', goal: 'Goals', assist: 'Assists', bonus: 'Bonus', cs: 'Clean sheet', conceded: 'Goals conceded', saves: 'Saves', pensave: 'Penalty saves', penmiss: 'Penalty misses', own: 'Own goals', defcon: 'DefCon', cards: 'Cards' };
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
  const f1 = (x) => x.toFixed(1);

  // Points for a gameweek, rescaled to the minutes set on the Minutes page.
  const view = (p, g) => (FINAL ? finalView(p, g) : XMin.view(state.overrides, p, g));
  const minutesText = (p, g) => (FINAL && finMin(p, g) !== null ? XMin.join(Array(p.byGw[g].opp.length).fill(finMin(p, g))) : XMin.join(XMin.minutes(state.overrides, p, g).mins));
  // Average minutes per match over the gameweeks shown, blanks left out (read-only here; edited on the Minutes page).
  function avgMins(p, gws) {
    if (FINAL) {
      const ms = gws.filter((g) => p.byGw[g]).flatMap((g) => (finMin(p, g) === null ? XMin.minutes({}, p, g).mins : Array(p.byGw[g].opp.length).fill(finMin(p, g))));
      return { avg: ms.length ? ms.reduce((a, b) => a + b, 0) / ms.length : null, edited: false };
    }
    const all = gws.map((g) => XMin.minutes(state.overrides, p, g)).filter(Boolean);
    const mins = all.flatMap((m) => m.mins);
    return { avg: mins.length ? mins.reduce((a, b) => a + b, 0) / mins.length : null, edited: all.some((m) => m.source !== 'model') };
  }
  // Points per component, leaving out the ones that are zero for this player.
  const breakdownText = (d) => Object.entries(PARTS).filter(([k]) => Math.abs(d.parts[k]) >= 0.005).map(([k, label]) => `${label}: ${d.parts[k] >= 0 ? '+' : ''}${d.parts[k].toFixed(2)}`).join('\n');
  const pct = (v) => `${Math.round(v * 100)}%`;
  // The same figures as the Chance page: everything except appearances assumes a full 90 minutes.
  const CHANCES = [
    ['pStart', 'Start', 'pct'], ['pNotPlay', 'Not playing', 'pct'], ['pUnder60', 'Play under 60', 'pct'], ['p6089', 'Play 60-89', 'pct'], ['pFull', 'Play full', 'pct'],
    ['npxGoals', 'Predicted NP goals', 2], ['xPenGoals', 'Predicted pen goals', 2], ['xRealA', 'Predicted Real assists', 2], ['xFantasyA', 'Predicted Fantasy assists', 2],
    ['pCs', 'Clean sheet', 'pct'], ['xConceded', 'Conceded', 2], ['pDefcon', 'DefCon', 'pct'], ['xDefcon', 'DefCon actions', 1], ['xSaves', 'Saves', 1],
    ['pPenSave', 'Pen save', 'pct1'], ['pPenMiss', 'Pen miss', 'pct1'], ['pOwnGoal', 'Own goal', 'pct1'],
    ['pRed', 'Red card', 'pct1'], ['pYellow', 'Yellow card', 'pct'], ['xBps', 'BPS', 0], ['bonus', 'Bonus', 2],
  ];
  // Goals split into open play and penalties, as on the Chance 90min page (penalty share with the Minutes page edits).
  function goalsSplit(p, g) {
    const d = XMin.withEdits(state.overrides, p, g, p.byGw[g]);
    const miss = p.penMiss == null ? 0.22 : p.penMiss;
    let penModel = 0, pen = 0, missed = 0;
    (d.fx || []).forEach((_, j) => {
      const tp = d.tp ? d.tp[j] : 0;
      penModel += (d.pc ? d.pc[j] : 0) * tp * (1 - miss);
      const pens = XMin.penCond(state.overrides, p, g, j) * tp;
      pen += pens * (1 - miss);
      missed += pens * miss;
    });
    const np = Math.max(0, d.xGoals - penModel);
    return { ...d, pNotPlay: 1 - d.pApp1, pUnder60: Math.max(0, d.pApp1 - d.pApp60), p6089: Math.max(0, d.pApp60 - (d.pFull || 0)), pFull: d.pFull || 0, pStart: XMin.startChance(state.overrides, p, g), npxGoals: np, xPenGoals: pen, pScore: 1 - Math.exp(-(np + pen)), pPenMiss: d.fx ? 1 - Math.exp(-missed) : d.pPenMiss };
  }
  function chanceText(p, g) {
    const d = goalsSplit(p, g);
    const noPen = !(d.xPenGoals >= 0.005);  // no penalty share: no penalty lines
    return CHANCES.filter(([key]) => !(noPen && (key === 'xPenGoals' || key === 'pPenMiss')) && !((key === 'pDefcon' || key === 'xDefcon') && p.position === 'GK') && !((key === 'xSaves' || key === 'pPenSave') && p.position !== 'GK') && d[key] != null)
      .map(([key, label, fmt]) => `${label}: ${fmt === 'pct' ? `${Math.round(d[key] * 100)}%` : fmt === 'pct1' ? `${(d[key] * 100).toFixed(1)}%` : d[key].toFixed(fmt)}`)
      .filter((line) => !/: 0(\.0)?%$/.test(line))  // a chance shown as 0% is left out
      .join('\n');
  }
  const findPlayer = (id) => state.data.players.find((p) => p.id === id);
  function updateEdited() {
    if (FINAL) { $('edited').hidden = true; return; }
    const n = Object.keys(state.overrides).length;
    $('edited').hidden = n === 0;
    $('edited').textContent = `Your minutes for ${n} player${n === 1 ? '' : 's'}`;
  }
  function openText(text) {
    $('detail-text').textContent = text;
    $('detail').hidden = false;
  }
  // This season so far: starts, minutes, xG, xA, xGI and DefCon, totals and per 90.
  function seasonText(p) {
    const s = p.season;
    if (!s || !s.matches) return 'This season\nNo league matches yet';
    const n90 = s.mins ? s.mins / 90 : 0;
    const per = (v) => (v === null || v === undefined || !n90 ? '–' : (v / n90).toFixed(2));
    const line = (label, v, k = 0) => (v === null || v === undefined ? null : `${label}: ${k ? v.toFixed(k) : v} (${per(v)} per 90)`);
    const penXg = s.npxg === null || s.npxg === undefined ? null : Math.max(0, s.xg - s.npxg);
    return ['This season', `Played: ${s.apps} of ${s.matches} (${s.starts} starts)`, `Minutes: ${s.mins}`,
      // each expected figure right under the real one it goes with
      line('Goals', s.goals), ...(s.npxg === null || s.npxg === undefined ? [line('xG', s.xg, 2)] : []),
      line('NP goals', s.peng === null || s.peng === undefined ? null : s.goals - s.peng), s.npxg === null || s.npxg === undefined ? null : line('npxG', s.npxg, 2),
      line('Pen goals', s.peng), line('Pen xG', penXg, 2),
      line('FPL assists', s.assists), line('Real assists', s.ra), line('xA', s.xa, 2), line('Fantasy assists', s.fa),
      line('G+FPL A', s.gi), line('xGI', s.xgi, 2), line('DefCon', s.dc),
      s.dch != null && s.apps && p.position !== 'GK' ? `DefCon hit: ${Math.round((100 * s.dch) / s.apps)}% (${s.dch} in ${s.apps} matches)` : null]
      .filter((x) => x !== null).join('\n');
  }
  function openGw(p, g) {
    const d = view(p, g);
    const mins = `${minutesText(p, g)} minutes${d.edited ? ' (yours)' : ''}`;
    openText(`${p.name}, GW${g} v ${d.opp.join(', ')}\nExpected ${f1(d.xpts)} points, ${mins}\n\nChance 90min\n${chanceText(p, g)}\n\n${seasonText(p)}${XMin.decayText(p)}`);
  }

  function heat(cell, x) {
    const t = Math.max(0, Math.min(1, (x - 1) / 6));
    cell.style.background = `color-mix(in srgb, #0e5a41 ${Math.round(t * 100)}%, #edf3ec)`;
    cell.style.color = t > 0.68 ? '#fff' : '#17261f';
  }

  function visibleGws() { return state.data.gws.slice(0, Number($('horizon').value)); }
  const total = (p, gws) => gws.reduce((s, g) => s + (p.byGw[g] ? view(p, g).xpts : 0), 0);
  // each later gameweek counts 0.85 times the one before, as in the Planner
  const decayTotal = (p, gws) => gws.reduce((s, g, k) => s + (p.byGw[g] ? Math.pow(0.85, k) * view(p, g).xpts : 0), 0);

  function filtered(gws) {
    const q = foldName($('search').value.trim());
    const team = $('team').value;
    const max = parseFloat($('price').value.replace(',', '.'));
    const value = {
      name: (p) => p.name.toLowerCase(), price: (p) => p.price, xmin: (p) => { const a = avgMins(p, gws).avg; return a === null ? -1 : a; }, total: (p) => total(p, gws), decay: (p) => decayTotal(p, gws),
    }[state.sort] || ((p) => (p.byGw[state.sort] ? view(p, state.sort).xpts : -99));
    const sorted = [...state.data.players].sort((a, b) => { const x = value(a), y = value(b); return (x < y ? -1 : x > y ? 1 : 0) * state.dir; });
    // The Minutes page lists players in this same order.
    if (!FINAL) try { localStorage.setItem('xpoints-order', JSON.stringify({ updatedAt: state.data.updatedAt, ids: sorted.map((p) => p.id) })); } catch (e) { /* the Minutes page falls back to total xPts */ }
    return sorted
      .filter((p) => (!state.pos || p.position === state.pos) && (!team || p.team === team) && (!(max > 0) || p.price <= max)
        && (!q || foldName(p.name).includes(q) || foldName(p.fullName).includes(q)));
  }

  function header(gws) {
    const columns = [['name', 'Player'], ['price', 'Price'], ['total', 'Total'], ['decay', 'Total decay'], ['xmin', 'Avg xMin'], ...gws.map((g) => [String(g), `GW${g}`])];
    $('table').tHead.replaceChildren(el('tr', {}, ...columns.map(([key, label]) => {
      const th = el('th', { scope: 'col' }, el('button', { type: 'button', textContent: label, onclick: () => {
        if (state.sort === key) state.dir *= -1; else { state.sort = key; state.dir = key === 'name' ? 1 : -1; }
        render();
      } }));
      if (state.sort === key) th.setAttribute('aria-sort', state.dir < 0 ? 'descending' : 'ascending');
      return th;
    })));
  }

  function row(p, gws) {
    const meta = el('span', { textContent: `${p.team} ${p.position}` });
    const name = el('td', { className: 'player', title: p.news || p.fullName }, el('b', { textContent: p.name }), meta);
    if (p.role && p.role !== p.position) name.querySelector('b').append(' ', el('span', { className: 'oop', textContent: 'OOP', title: `Listed as ${p.position} but plays as ${p.role}` }));
    if (p.ycWarn) name.querySelector('b').append(' ', el('span', { className: 'oop yc', textContent: p.ycWarn, title: `${p.ycWarn.replace('YC', ' yellow cards')}: one more before the cut-off is a ban (the planner weighs each later match by that chance)` }));
    if (p.news) name.dataset.news = `${p.name}: ${p.news}`;
    if (p.status && p.status !== 'a') meta.append(' ', el('span', { className: 'flag', textContent: 'Flagged' }));
    const cells = gws.map((g) => {
      const d = view(p, g);
      if (!d) return el('td', { className: 'none', textContent: 'Blank' });
      const c = el('td', { className: d.edited ? 'gw edited' : 'gw', title: `${minutesText(p, g)} minutes${d.edited ? ' (yours)' : ''}\n\nChance 90min\n${chanceText(p, g)}\n\nPoints\n${breakdownText(d)}`, tabIndex: 0 }, el('strong', { textContent: f1(d.xpts) }), el('small', { textContent: d.opp.join(', ') }));
      c.dataset.gw = g;
      heat(c, d.xpts / Math.max(1, d.opp.length) * (d.opp.length > 1 ? 1.25 : 1));
      return c;
    });
    const a = avgMins(p, gws);
    const xmin = a.avg !== null ? el('td', { className: a.edited ? 'xmin-ro edited' : 'xmin-ro', textContent: Math.round(a.avg), title: `Average minutes per match, GW${gws[0]}-${gws[gws.length - 1]}${a.edited ? ', with your minutes' : ''}. Edit on the Minutes page.` })
      : el('td', { className: 'none', textContent: '–' });
    const tr = el('tr', {}, name, el('td', { textContent: `£${p.price.toFixed(1)}` }), el('td', { className: 'total', textContent: f1(total(p, gws)) }), el('td', { className: 'total', title: 'Each later gameweek counts 0.85 times the one before', textContent: f1(decayTotal(p, gws)) }), xmin, ...cells);
    tr.dataset.pid = p.id;
    return tr;
  }

  function render() {
    if (!state.data) return;
    const gws = visibleGws();
    if (/^\d+$/.test(state.sort) && !gws.includes(Number(state.sort))) state.sort = 'decay';
    header(gws);
    const list = filtered(gws);
    const body = list.length ? list.map((p) => row(p, gws))
      : [el('tr', {}, el('td', { colSpan: gws.length + 5, className: 'none', textContent: 'No players match these filters. Widen the price, team or position.' }))];
    $('table').tBodies[0].replaceChildren(...body);
  }

  function show(data) {
    state.data = data;
    XMin.setPlayers(data.players, data.penPatterns, data.dcSize);
    $('empty').hidden = true;
    $('wrap').hidden = false;
    const when = new Date(data.updatedAt).toLocaleString('en-GB', { dateStyle: 'short', timeStyle: 'short' });
    $('status').textContent = `From GW${data.gws[0]}, updated ${when}`;
    $('warnings').textContent = data.warnings.join(' ');
    const current = $('team').value;
    $('team').replaceChildren(el('option', { value: '', textContent: 'All' }), ...[...new Set(data.players.map((p) => p.team))].sort().map((t) => el('option', { value: t, textContent: t })));
    $('team').value = current;
    updateEdited();
    render();
  }

  $('filters').addEventListener('input', render);
  $('filters').addEventListener('submit', (e) => e.preventDefault());
  document.querySelectorAll('.seg button').forEach((b) => b.addEventListener('click', () => {
    state.pos = b.dataset.pos;
    document.querySelectorAll('.seg button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    render();
  }));
  const tbody = $('table').tBodies[0];
  tbody.addEventListener('click', (e) => {
    const gwCell = e.target.closest('td.gw');
    if (gwCell) { openGw(findPlayer(gwCell.closest('tr').dataset.pid), Number(gwCell.dataset.gw)); return; }
    const nameCell = e.target.closest('td.player');
    if (nameCell && nameCell.dataset.news) openText(nameCell.dataset.news);
  });
  tbody.addEventListener('keydown', (e) => {
    const td = e.target.closest('td.gw');
    if (td && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openGw(findPlayer(td.closest('tr').dataset.pid), Number(td.dataset.gw)); }
  });
  $('close').addEventListener('click', () => { $('detail').hidden = true; });
  // Minutes edited on the Minutes page in another tab.
  window.addEventListener('storage', (e) => { if (!FINAL && (e.key === null || e.key === 'xmin-overrides')) { state.overrides = XMin.load(); updateEdited(); render(); } });

  const getJson = (f) => window.siteFetch(f, { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); });
  (FINAL ? Promise.all([getJson('data.json'), getJson('xmin_final.json')]).then(([d, fin]) => { buildFinal(d, fin); return d; }) : getJson('data.json'))
    .then(show)
    .catch(() => {
      $('error').textContent = 'Could not load the points. Check the latest run in the GitHub Actions tab, then reload this page.';
      $('error').hidden = false;
      $('status').textContent = 'No data yet';
    });
})();
