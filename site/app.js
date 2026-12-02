(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const state = { data: null, pos: '', sort: 'total', dir: -1, overrides: XMin.load() };
  const PARTS = { app: 'Appearance', goal: 'Goals', assist: 'Assists', bonus: 'Bonus', cs: 'Clean sheet', conceded: 'Goals conceded', saves: 'Saves', pensave: 'Penalty saves', penmiss: 'Penalty misses', own: 'Own goals', defcon: 'DefCon', cards: 'Cards' };
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
  const f1 = (x) => x.toFixed(1);

  // Points for a gameweek, rescaled to the minutes set on the Minutes page.
  const view = (p, g) => XMin.view(state.overrides, p, g);
  const minutesText = (p, g) => XMin.join(XMin.minutes(state.overrides, p, g).mins);
  // Average minutes per match over the gameweeks shown, blanks left out (read-only here; edited on the Minutes page).
  function avgMins(p, gws) {
    const all = gws.map((g) => XMin.minutes(state.overrides, p, g)).filter(Boolean);
    const mins = all.flatMap((m) => m.mins);
    return { avg: mins.length ? mins.reduce((a, b) => a + b, 0) / mins.length : null, edited: all.some((m) => m.source !== 'model') };
  }
  // Points per component, leaving out the ones that are zero for this player.
  const breakdownText = (d) => Object.entries(PARTS).filter(([k]) => Math.abs(d.parts[k]) >= 0.005).map(([k, label]) => `${label}: ${d.parts[k] >= 0 ? '+' : ''}${d.parts[k].toFixed(2)}`).join('\n');
  const pct = (v) => `${Math.round(v * 100)}%`;
  // The same figures as the Chance page: everything except appearances assumes a full 90 minutes.
  const CHANCES = [
    ['pStart', 'Start', 'pct'], ['pApp1', 'Appearance 1+', 'pct'], ['pApp60', 'Appearance 60+', 'pct'],
    ['npxGoals', 'Predicted NP goals', 2], ['xPenGoals', 'Predicted pen goals', 2], ['xAssists', 'Predicted fantasy assists', 2],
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
    return { ...d, pStart: XMin.startChance(state.overrides, p, g), npxGoals: np, xPenGoals: pen, pScore: 1 - Math.exp(-(np + pen)), pPenMiss: d.fx ? 1 - Math.exp(-missed) : d.pPenMiss };
  }
  function chanceText(p, g) {
    const d = goalsSplit(p, g);
    const noPen = !(d.xPenGoals >= 0.005);  // no penalty share: no penalty lines
    return CHANCES.filter(([key]) => !(noPen && (key === 'xPenGoals' || key === 'pPenMiss')) && !((key === 'pDefcon' || key === 'xDefcon') && p.position === 'GK') && !((key === 'xSaves' || key === 'pPenSave') && p.position !== 'GK') && d[key] != null)
      .map(([key, label, fmt]) => `${label}: ${fmt === 'pct' ? `${Math.round(d[key] * 100)}%` : fmt === 'pct1' ? `${(d[key] * 100).toFixed(1)}%` : d[key].toFixed(fmt)}`)
      .join('\n');
  }
  const findPlayer = (id) => state.data.players.find((p) => p.id === id);
  function updateEdited() {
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
    const per = (v) => (v === null || v === undefined ? '–' : v.toFixed(2));
    return ['This season', `Starts: ${s.starts} of ${s.matches} matches (${s.apps} played)`, `Minutes: ${s.mins}`,
      `Goals: ${s.goals} (${per(s.mins ? s.goals / (s.mins / 90) : null)} per 90)`, `Assists: ${s.assists} (${per(s.mins ? s.assists / (s.mins / 90) : null)} per 90)`,
      ...(s.npxg === null || s.npxg === undefined ? [`xG: ${s.xg.toFixed(2)} (${per(s.xg90)} per 90)`]
        : [`npxG: ${s.npxg.toFixed(2)} (${per(s.mins ? s.npxg / (s.mins / 90) : null)} per 90)`, ...(s.xg - s.npxg >= 0.005 ? [`Pen xG: ${(s.xg - s.npxg).toFixed(2)} (${per(s.mins ? (s.xg - s.npxg) / (s.mins / 90) : null)} per 90)`] : [])]),
      `xA: ${s.xa.toFixed(2)} (${per(s.xa90)} per 90)`,
      `xGI: ${s.xgi.toFixed(2)} (${per(s.xgi90)} per 90)`, `DefCon: ${s.dc} (${per(s.dc90)} per 90)`,
      ...(s.dch != null && s.apps && p.position !== 'GK' ? [`DefCon hit: ${Math.round((100 * s.dch) / s.apps)}% (${s.dch} in ${s.apps} matches)`] : [])].join('\n');
  }
  // His record as the model weighs it: the latest 38 matches, each counting half as much 12 matches later.
  function decayText(p) {
    const d = p.dec;
    if (!d || !d.n90) return '';
    const per = (x, n) => (x === null || x === undefined || !n ? '–' : (x / n).toFixed(2));
    const t = (x, k = 2) => (x === null || x === undefined ? '–' : x.toFixed(k));
    const lines = ['As the model weighs it (latest 38 matches, a match 12 back counts half)', `90s: ${t(d.n90, 1)}`,
      `NP goals: ${t(d.g)} (${per(d.g, d.n90)} per 90)`, `npxG: ${t(d.xg)} (${per(d.xg, d.n90)} per 90)`];
    if (d.xgot !== null && d.xgk) lines.push(`npxGOT: ${t(d.xgot)} on ${t(d.xgk)} npxG (× ${(d.xgot / d.xgk).toFixed(2)})`);
    if (d.fg !== null && d.fxg) lines.push(`Finishing: ${t(d.fg)} NP goals on ${t(d.fxg)} npxG (× ${(d.fg / d.fxg).toFixed(2)})`);
    lines.push(`Fantasy assists: ${t(d.a)} (${per(d.a, d.n90)} per 90)`);
    if (d.ra !== null) lines.push(`Real assists: ${t(d.ra)} (${per(d.ra, d.n90)} per 90)`);
    lines.push(`xA: ${t(d.xa)} (${per(d.xa, d.n90)} per 90)`);
    if (p.position !== 'GK' && d.dcn) lines.push(`DefCon: ${t(d.dcs, 1)} in ${t(d.dcn, 1)} 90s (${per(d.dcs, d.dcn)} per 90)`);
    if (d.boxn90) lines.push(`Box touches: ${t(d.box, 1)} in ${t(d.boxn90, 1)} 90s (${per(d.box, d.boxn90)} per 90)`);
    return '\n\n' + lines.join('\n');
  }
  function openGw(p, g) {
    const d = view(p, g);
    const mins = `${minutesText(p, g)} minutes${d.edited ? ' (yours)' : ''}`;
    openText(`${p.name}, GW${g} v ${d.opp.join(', ')}\nExpected ${f1(d.xpts)} points, ${mins}\n\nChance 90min\n${chanceText(p, g)}\n\n${seasonText(p)}${decayText(p)}`);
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
    const q = $('search').value.trim().toLowerCase();
    const team = $('team').value;
    const max = parseFloat($('price').value);
    const value = {
      name: (p) => p.name.toLowerCase(), price: (p) => p.price, xmin: (p) => { const a = avgMins(p, gws).avg; return a === null ? -1 : a; }, total: (p) => total(p, gws), decay: (p) => decayTotal(p, gws),
    }[state.sort] || ((p) => (p.byGw[state.sort] ? view(p, state.sort).xpts : -99));
    const sorted = [...state.data.players].sort((a, b) => { const x = value(a), y = value(b); return (x < y ? -1 : x > y ? 1 : 0) * state.dir; });
    // The Minutes page lists players in this same order.
    try { localStorage.setItem('xpoints-order', JSON.stringify({ updatedAt: state.data.updatedAt, ids: sorted.map((p) => p.id) })); } catch (e) { /* the Minutes page falls back to total xPts */ }
    return sorted
      .filter((p) => (!state.pos || p.position === state.pos) && (!team || p.team === team) && (!(max > 0) || p.price <= max)
        && (!q || p.name.toLowerCase().includes(q) || p.fullName.toLowerCase().includes(q)));
  }

  function header(gws) {
    const columns = [['name', 'Player'], ['price', 'Price'], ['xmin', 'Avg xMin'], ...gws.map((g) => [String(g), `GW${g}`]), ['total', 'Total'], ['decay', 'Total decay']];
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
    const tr = el('tr', {}, name, el('td', { textContent: `£${p.price.toFixed(1)}` }), xmin, ...cells, el('td', { className: 'total', textContent: f1(total(p, gws)) }), el('td', { className: 'total', title: 'Each later gameweek counts 0.85 times the one before', textContent: f1(decayTotal(p, gws)) }));
    tr.dataset.pid = p.id;
    return tr;
  }

  function render() {
    if (!state.data) return;
    const gws = visibleGws();
    if (/^\d+$/.test(state.sort) && !gws.includes(Number(state.sort))) state.sort = 'total';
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
  window.addEventListener('storage', (e) => { if (e.key === null || e.key === 'xmin-overrides') { state.overrides = XMin.load(); updateEdited(); render(); } });

  window.siteFetch('data.json', { cache: 'no-cache' })
    .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then(show)
    .catch(() => {
      $('error').textContent = 'Could not load the points. Check the latest run in the GitHub Actions tab, then reload this page.';
      $('error').hidden = false;
      $('status').textContent = 'No data yet';
    });
})();
