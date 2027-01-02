// xPoints > Team strength: each club's attack and defence (team_strength.json), and how the line-up expected in the
// coming gameweek (xMin 0B, xmin_0b.json) compares with the club's usual line-up, player by player.
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const f = (x, d = 3) => (x == null || !isFinite(x) ? '–' : Number(x).toFixed(d));
  const pc = (x) => (x == null || !isFinite(x) ? '–' : `${Math.round(x * 100)}%`);
  let TS = null, XM = null, GW = null, pick = '';

  // expected line-up against usual line-up, for one side (attack: every player; defence: weighted by his share of
  // starts in goal, at the back or in holding/central midfield)
  function side(team, kind) {
    const xm = (XM && XM.gws && XM.gws[String(GW)]) || {};
    const rows = team.players.map((p) => {
      const x = p.now && p.code != null ? +(xm[`c${p.code}`] || 0) : 0;
      const r = kind === 'att' ? p.ra : p.rd;
      const wNext = kind === 'att' ? x : x * p.dshare;
      const wAvg = kind === 'att' ? p.aw : p.dw;
      return { p, r, x, wNext, wAvg };
    }).filter((o) => isFinite(o.r) && (o.wNext > 0 || o.wAvg > 0));
    const sN = rows.reduce((a, o) => a + o.wNext, 0), sA = rows.reduce((a, o) => a + o.wAvg, 0);
    const Rn = sN > 0 ? rows.reduce((a, o) => a + o.r * o.wNext, 0) / sN : NaN;
    const Ra = sA > 0 ? rows.reduce((a, o) => a + o.r * o.wAvg, 0) / sA : NaN;
    rows.forEach((o) => { o.sNext = sN > 0 ? o.wNext / sN : 0; o.sAvg = sA > 0 ? o.wAvg / sA : 0; o.c = (o.sNext - o.sAvg) * (o.r - Ra) / Ra; });
    return { rows, Rn, Ra, ratio: Rn / Ra, minNext: sN, gone: rows.filter((o) => !o.p.now).reduce((a, o) => a + o.sAvg, 0) };
  }

  function reason(s, kind) {
    const up = s.rows.filter((o) => o.c > 0.002).sort((a, b) => b.c - a.c).slice(0, 3);
    const dn = s.rows.filter((o) => o.c < -0.002).sort((a, b) => a.c - b.c).slice(0, 3);
    const one = (o) => `${o.p.name} (${f(o.r, 2)}) ${pc(o.sAvg)}→${pc(o.sNext)}`;
    const upT = kind === 'att' ? 'Stronger: ' : 'Lets in more: ';
    const dnT = kind === 'att' ? 'Weaker: ' : 'Lets in less: ';
    return el('span', {}, up.length ? el('span', { className: kind === 'att' ? 'ts-good' : 'ts-bad' }, upT + up.map(one).join('; ')) : null,
      up.length && dn.length ? el('br') : null,
      dn.length ? el('span', { className: kind === 'att' ? 'ts-bad' : 'ts-good' }, dnT + dn.map(one).join('; ')) : null,
      !up.length && !dn.length ? 'About the usual line-up' : null);
  }

  // sortable table: cols = [[label, key or null, first-click direction]], rows carry the keys; rowFn(o) -> [tr, ...]
  const SORT = {};
  function sortable(id, cols, rows, rowFn, def) {
    const st = SORT[id] || (SORT[id] = { ...def });
    const k = st.key, dir = st.dir;
    const val = (o) => (typeof o[k] === 'string' ? o[k] : (isFinite(o[k]) ? o[k] : -1e9));
    rows = rows.slice().sort((a, b) => { const x = val(a), y = val(b); return (x < y ? -1 : x > y ? 1 : 0) * (dir === 'asc' ? 1 : -1); });
    const head = el('tr', {}, ...cols.map(([label, key, first], i) => {
      const th = el('th', { scope: 'col', className: i === 0 ? 'ts-first' : '' });
      if (!key) { th.append(el('span', { className: 'ts-th', textContent: label })); return th; }
      if (key === k) th.setAttribute('aria-sort', dir === 'asc' ? 'ascending' : 'descending');
      th.append(el('button', { type: 'button', textContent: label, onclick: () => {
        SORT[id] = key === k ? { key, dir: dir === 'asc' ? 'desc' : 'asc' } : { key, dir: first || 'desc' }; draw();
      } }));
      return th;
    }));
    return el('div', { className: 'wrap ts-wrap', tabIndex: 0 }, el('table', { className: 'ts-table' },
      el('thead', {}, head), el('tbody', {}, ...rows.flatMap(rowFn))));
  }

  function table(kind) {
    const rows = Object.entries(TS.teams).map(([short, t]) => {
      const s = side(t, kind), r = t[kind];
      return { short, t, s, g: r.g, x: r.x, mix: r.mix, Rn: s.Rn, Ra: s.Ra, ratio: s.ratio, adj: r.mix * s.ratio };
    });
    const good = (v) => (kind === 'att' ? v > 1.005 : v < 0.995), bad = (v) => (kind === 'att' ? v < 0.995 : v > 1.005);
    const cols = [['Team', 'short', 'asc'], ['Rating', 'mix', kind === 'att' ? 'desc' : 'asc'], ['Adj. ratio', 'ratio'], ['Adj. rating', 'adj', kind === 'att' ? 'desc' : 'asc'], ['Goals', 'g'], ['xG', 'x'], ['XI next', 'Rn'], ['XI usual', 'Ra']];
    return sortable(kind, cols, rows, (o) => [
      el('tr', { className: 'ts-main' },
        el('th', { scope: 'row', className: 'ts-first' }, el('button', { type: 'button', className: 'ts-team', textContent: o.short, onclick: () => { pick = o.short; draw(); $('tsPlayers').scrollIntoView({ behavior: 'smooth' }); } }),
          o.t.promoted ? el('small', { className: 'ts-pro', textContent: 'P' , title: 'promoted' }) : null),
        el('td', { textContent: f(o.mix, 2) }),
        el('td', { className: good(o.ratio) ? 'ts-good' : bad(o.ratio) ? 'ts-bad' : '', textContent: `×${f(o.ratio, 3)}` }),
        el('td', {}, el('b', { textContent: f(o.adj, 2) })), el('td', { textContent: f(o.g, 2) }), el('td', { textContent: f(o.x, 2) }),
        el('td', { textContent: f(o.Rn, 3) }), el('td', { textContent: f(o.Ra, 3) })),
      el('tr', { className: 'ts-sub' }, el('td', { colSpan: cols.length, className: 'ts-reason' }, el('span', {}, el('details', {}, el('summary', { textContent: 'Note' }), reason(o.s, kind)))))],
      kind === 'att' ? { key: 'adj', dir: 'desc' } : { key: 'adj', dir: 'asc' });
  }

  function players() {
    const t = TS.teams[pick];
    if (!t) return el('p', { className: 'muted', textContent: 'Tap a club in either table to see its players.' });
    const a = side(t, 'att'), d = side(t, 'def');
    const all = new Map();
    a.rows.forEach((o) => all.set(o.p.id, { p: o.p, x: o.x, a: o }));
    d.rows.forEach((o) => { const v = all.get(o.p.id) || { p: o.p, x: o.x }; v.d = o; all.set(o.p.id, v); });
    const rows = [...all.values()].map((v) => ({ v, name: v.p.name, pos: v.p.pos, xm: v.p.now ? v.x : NaN,
      ra: v.a ? v.a.r : NaN, aU: v.a ? v.a.sAvg : NaN, aN: v.a ? v.a.sNext : NaN,
      rd: v.d ? v.d.r : v.p.rd, ds: v.p.dshare, dU: v.d ? v.d.sAvg : NaN, dN: v.d ? v.d.sNext : NaN }));
    const cols = [['Player', 'name', 'asc'], ['Pos', 'pos', 'asc'], ['xMin', 'xm'], ['Att /90', 'ra'], ['Usual', 'aU'], ['Next', 'aN'], ['Def /90', 'rd', 'asc'], ['Def starts', 'ds'], ['Usual', 'dU'], ['Next', 'dN']];
    return el('div', {},
      el('h3', { textContent: `${t.name}: attack ×${f(a.ratio)}, defence ×${f(d.ratio)}` }),
      el('p', { className: 'muted', textContent: `Seasons counted: ${t.seasons.join(', ')}. This season's first ${t.normalised} matches divided by the opponent and the venue. Usual / Next = his share of the side's minutes in the usual line-up and in the next one. Players who have left (grey) keep their usual share (${pc(a.gone)} of the attack minutes, ${pc(d.gone)} of the defence minutes) and none of the next.` }),
      sortable('players', cols, rows, (o) => [el('tr', { className: o.v.p.now ? '' : 'ts-gone' },
        el('th', { scope: 'row', className: 'ts-first ts-name', textContent: o.name }), el('td', { textContent: o.pos }),
        el('td', { textContent: isFinite(o.xm) ? f(o.xm, 0) : '–' }),
        el('td', { textContent: f(o.ra, 3) }), el('td', { textContent: pc(o.aU) }), el('td', { textContent: pc(o.aN) }),
        el('td', { textContent: f(o.rd, 2) }), el('td', { textContent: pc(o.ds) }), el('td', { textContent: pc(o.dU) }), el('td', { textContent: pc(o.dN) }))],
      { key: 'xm', dir: 'desc' }));
  }

  function draw() {
    const box = $('strengthBox');
    if (!TS) { box.replaceChildren(el('p', { textContent: 'Loading team strength…' })); return; }
    const S = TS.settings;
    box.replaceChildren(
      el('h2', { textContent: `Team strength, GW${GW}` }),
      el('details', { className: 'ts-how' }, el('summary', { textContent: 'How it is worked out' }),
      el('p', {}, 'Each club\'s ', el('b', { textContent: 'rating' }), ` against the league average (1 = average): ${Math.round(S.goalW * 100)}% real goals, ${Math.round((1 - S.goalW) * 50)}% xG and ${Math.round((1 - S.goalW) * 50)}% non-penalty xG, mixed on the log scale, over its latest ${S.history} matches (a match ${S.halfLife} matches back counts half), padded with ${S.kX} league-average matches for the xG part and ${S.kG} for goals. A promoted club counts only its matches since it came up. This season's first ${S.normUntil} matches of each club are divided by the opponent's rating and home or away. `,
        el('b', { textContent: 'Attack' }), ': goals and xG it scores; a higher rating is better. ', el('b', { textContent: 'Defence' }), ': goals and xG it lets in; a lower rating is better.'),
      el('p', {}, el('b', { textContent: 'Line-up' }), `: each player's own figure per 90 on the same mix (attack: his goals and xG; defence: the goals and xG his side lets in while he is on the pitch), his latest ${S.playerHistory} matches at the club, then the club's latest ${S.club} and ${S.leagueM} league-average matches at ${S.padMin} minutes each (twice that for goals). `,
        el('b', { textContent: 'XI next' }), ' = players\' figures weighted by their xMin 0B for the gameweek; ', el('b', { textContent: 'XI usual' }), ` = weighted by their minutes in the club's latest ${S.history} matches (half-life ${S.halfLife}). Defence counts only starts in goal, at the back or in holding or central midfield, as placed in the Premier League's line-ups (XI next: xMin 0B × his share of such starts in the club's latest 12 matches). `,
        el('b', { textContent: 'Adj. ratio' }), ' = XI next ÷ XI usual (the line-up expected against the club\'s own usual one, not the league); ', el('b', { textContent: 'Adj. rating' }), ' = rating × adj. ratio, against the league average like the rating. Note under each club (tap to open): the players who move it most, with their figure per 90 and their share of the minutes, usual → next. P = promoted. Tap a column name to sort, again to reverse; tap a club for its players. For reference only: the xPoints model does not use the adjustment (tested on 2024-25 and 2025-26 without a gain).')),
      el('p', { className: 'muted', textContent: 'Rating and Adj. rating: against the league average (1 = average). Adj. ratio: the expected line-up against the club\'s usual one. Tap a column name to sort, again to reverse; tap a club for its players. P = promoted.' }),
      el('h3', { textContent: 'Attack' }), table('att'),
      el('h3', { textContent: 'Defence' }), table('def'),
      el('div', { id: 'tsPlayers' }, players()),
      el('p', { className: 'muted', textContent: `Built ${TS.made}; xMin 0B ${XM && XM.made ? XM.made : ''}.` }));
  }

  let loaded = false;
  function load() {
    if (loaded) return;
    loaded = true;
    draw();
    Promise.all([fetch('team_strength.json', { cache: 'no-cache' }).then((r) => (r.ok ? r.json() : null)),
      fetch('xmin_0b.json', { cache: 'no-cache' }).then((r) => (r.ok ? r.json() : null)).catch(() => null)])
      .then(([ts, xm]) => {
        if (!ts) throw new Error('team_strength.json is not there yet');
        TS = ts; XM = xm;
        const g = xm && xm.gws ? Object.keys(xm.gws).map(Number).sort((a, b) => a - b) : [];
        GW = g.includes(ts.gw) ? ts.gw : (g[0] || ts.gw);
        draw();
      })
      .catch((e) => $('strengthBox').replaceChildren(el('p', { className: 'error', textContent: `Could not load team strength (${e.message}).` })));
  }
  document.querySelectorAll('#viewSeg button').forEach((b) => b.addEventListener('click', () => { if (b.dataset.view === 'strength') load(); }));
})();
