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

  function table(kind) {
    const rows = Object.entries(TS.teams).map(([short, t]) => ({ short, t, r: t[kind], s: side(t, kind) }));
    rows.forEach((o) => { o.adj = o.r.mix * o.s.ratio; });
    rows.sort((a, b) => (kind === 'att' ? b.adj - a.adj : a.adj - b.adj));
    const head = ['Team', 'Next', 'Goals', 'xG (½ np)', 'Rating', 'Line-up: next', 'usual', 'Adjustment', 'Adjusted', 'Reason'];
    const body = rows.map((o) => el('tr', {},
      el('th', { scope: 'row' }, el('button', { type: 'button', className: 'ts-team', textContent: o.short, onclick: () => { pick = o.short; draw(); $('tsPlayers').scrollIntoView({ behavior: 'smooth' }); } }),
        o.t.promoted ? el('small', { textContent: ' promoted' }) : null),
      el('td', { textContent: (o.t.next || []).map((n) => (n.home ? n.opp.toUpperCase() : n.opp.toLowerCase())).join(', ') || '–' }),
      el('td', { textContent: f(o.r.g) }), el('td', { textContent: f(o.r.x) }), el('td', {}, el('b', { textContent: f(o.r.mix) })),
      el('td', { textContent: f(o.s.Rn, 3) }), el('td', { textContent: f(o.s.Ra, 3) }),
      el('td', { className: o.s.ratio > 1.005 ? (kind === 'att' ? 'ts-good' : 'ts-bad') : o.s.ratio < 0.995 ? (kind === 'att' ? 'ts-bad' : 'ts-good') : '', textContent: `×${f(o.s.ratio)}` }),
      el('td', {}, el('b', { textContent: f(o.adj) })),
      el('td', { className: 'ts-reason' }, reason(o.s, kind))));
    return el('div', { className: 'wrap', tabIndex: 0 }, el('table', { className: 'ts-table' },
      el('thead', {}, el('tr', {}, ...head.map((h) => el('th', { scope: 'col', textContent: h })))), el('tbody', {}, ...body)));
  }

  function players() {
    const t = TS.teams[pick];
    if (!t) return el('p', { textContent: 'Tap a club in either table to see its players.' });
    const a = side(t, 'att'), d = side(t, 'def');
    const all = new Map();
    a.rows.forEach((o) => all.set(o.p.id, { p: o.p, x: o.x, a: o }));
    d.rows.forEach((o) => { const v = all.get(o.p.id) || { p: o.p, x: o.x }; v.d = o; all.set(o.p.id, v); });
    const list = [...all.values()].sort((u, v) => (v.x - u.x) || ((v.a ? v.a.sAvg : 0) - (u.a ? u.a.sAvg : 0)));
    const head = ['Player', 'Pos', 'xMin 0B', 'Attack /90', 'Share: usual', 'next', 'Defence /90', 'Defensive starts', 'Share: usual', 'next'];
    return el('div', {},
      el('h3', { textContent: `${t.name}: attack ×${f(a.ratio)}, defence ×${f(d.ratio)}` }),
      el('p', { className: 'muted', textContent: `Seasons counted: ${t.seasons.join(', ')}. This season's first ${t.normalised} matches divided by the opponent and the venue. Players who have left keep their usual share (${pc(a.gone)} of the attack minutes, ${pc(d.gone)} of the defence minutes) and none of the next.` }),
      el('div', { className: 'wrap', tabIndex: 0 }, el('table', { className: 'ts-table' },
        el('thead', {}, el('tr', {}, ...head.map((h) => el('th', { scope: 'col', textContent: h })))),
        el('tbody', {}, ...list.map((v) => el('tr', { className: v.p.now ? '' : 'ts-gone' },
          el('th', { scope: 'row', textContent: v.p.name + (v.p.now ? '' : ' (left)') }), el('td', { textContent: v.p.pos }),
          el('td', { textContent: v.p.now ? f(v.x, 0) : '–' }),
          el('td', { textContent: v.a ? f(v.a.r, 3) : '–' }), el('td', { textContent: v.a ? pc(v.a.sAvg) : '–' }), el('td', { textContent: v.a ? pc(v.a.sNext) : '–' }),
          el('td', { textContent: v.d ? f(v.d.r, 3) : f(v.p.rd, 3) }), el('td', { textContent: pc(v.p.dshare) }),
          el('td', { textContent: v.d ? pc(v.d.sAvg) : '–' }), el('td', { textContent: v.d ? pc(v.d.sNext) : '–' })))))));
  }

  function draw() {
    const box = $('strengthBox');
    if (!TS) { box.replaceChildren(el('p', { textContent: 'Loading team strength…' })); return; }
    const S = TS.settings;
    box.replaceChildren(
      el('h2', { textContent: `Team strength, GW${GW}` }),
      el('p', {}, 'Each club\'s ', el('b', { textContent: 'rating' }), ` against the league average (1 = average): ${Math.round(S.goalW * 100)}% real goals, ${Math.round((1 - S.goalW) * 50)}% xG and ${Math.round((1 - S.goalW) * 50)}% non-penalty xG, mixed on the log scale, over its latest ${S.history} matches (a match ${S.halfLife} matches back counts half), padded with ${S.kX} league-average matches for the xG part and ${S.kG} for goals. A promoted club counts only its matches since it came up. This season's first ${S.normUntil} matches of each club are divided by the opponent's rating and home or away. `,
        el('b', { textContent: 'Attack' }), ': goals and xG it scores; a higher rating is better. ', el('b', { textContent: 'Defence' }), ': goals and xG it lets in; a lower rating is better.'),
      el('p', {}, el('b', { textContent: 'Line-up' }), `: each player's own figure per 90 on the same mix (attack: his goals and xG; defence: the goals and xG his side lets in while he is on the pitch), his latest ${S.playerHistory} matches at the club, then the club's latest ${S.club} and ${S.leagueM} league-average matches at ${S.padMin} minutes each (twice that for goals). `,
        el('b', { textContent: 'next' }), ' = players\' figures weighted by their xMin 0B for the gameweek; ', el('b', { textContent: 'usual' }), ` = weighted by their minutes in the club's latest ${S.history} matches (half-life ${S.halfLife}). Defence counts only starts in goal, at the back or in holding or central midfield, as placed in the Premier League's line-ups (next: xMin 0B × his share of such starts in the club's latest 12 matches). `,
        el('b', { textContent: 'Adjustment' }), ' = next ÷ usual; ', el('b', { textContent: 'Adjusted' }), ' = rating × adjustment. Reason: the players who move it most, with their figure per 90 and their share of the minutes, usual → next. For reference only: the xPoints model does not use the adjustment (tested on 2024-25 and 2025-26 without a gain).'),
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
