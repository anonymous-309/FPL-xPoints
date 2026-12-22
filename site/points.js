// Where a season's points came from, for players in 1%+ of FPL teams in its last gameweek, split like the
// Chance 90min page (points_share.json, tools/points_share.py).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids); return n; };
  const COLORS = {
    'Play under 60': '#a9b5b0', 'Play 60+': '#7c8b85', 'NP goals': '#1b7f4b', 'Pen goals': '#5fb37f', 'Pen misses': '#7a1f1f',
    'Real assists': '#3aa66b', 'Fantasy assists': '#9bd3b0', 'Clean sheets': '#2f6db3', 'Goals conceded': '#8fb0d9', Saves: '#6a4fb3',
    'Pen saves': '#a48fe0', DefCon: '#c58a1a', Bonus: '#b8436a', 'Yellow cards': '#e0c341', 'Red cards': '#c0392b', 'Own goals': '#5b4a3a', Other: '#999',
  };
  const NAMES = { GK: 'goalkeepers', DEF: 'defenders', MID: 'midfielders', FWD: 'forwards' };
  let data = null, pos = 'MID';

  function draw() {
    const p = data.positions[pos];
    // parts that are always 0 for this position are left out (saves for outfield players ...)
    const cats = data.categories.filter((c) => Math.abs(p.sum[c]) > 0.5);
    $('intro').textContent = `${data.season}: the ${p.players.length} ${NAMES[pos]} in 1% or more of all FPL teams in GW${data.lastGw}, their whole season ` +
      `(${Math.round(p.total)} points in all, ${p.perPlayer.toFixed(0)} each). Where those points came from (negative parts take points away):`;
    $('bar').replaceChildren(...cats.filter((c) => p.share[c] > 0).map((c) => el('span', { title: `${c} ${(p.share[c] * 100).toFixed(1)}%`, style: `width:${p.share[c] * 100}%;background:${COLORS[c] || '#999'}` })));
    $('share').tHead.replaceChildren(el('tr', {}, el('th', { scope: 'col', textContent: 'Points from' }), el('th', { scope: 'col', className: 'num', textContent: 'Per player' }), el('th', { scope: 'col', className: 'num', textContent: 'Share' })));
    $('share').tBodies[0].replaceChildren(...cats.map((c) => el('tr', {},
      el('td', {}, el('i', { className: 'ps-dot', style: `background:${COLORS[c] || '#999'}` }), c),
      el('td', { className: 'num', textContent: (p.sum[c] / p.players.length).toFixed(1) }),
      el('td', { className: 'num', textContent: `${(p.share[c] * 100).toFixed(1)}%` }))),
      el('tr', { className: 'ps-total' }, el('td', { textContent: 'Total' }), el('td', { className: 'num', textContent: p.perPlayer.toFixed(1) }), el('td', { className: 'num', textContent: '100%' })));
    $('listTitle').textContent = `The ${p.players.length} ${NAMES[pos]}, points by part`;
    $('players').tHead.replaceChildren(el('tr', {}, el('th', { scope: 'col', className: 'player', textContent: 'Player' }),       el('th', { scope: 'col', className: 'num', textContent: 'Total' }), ...cats.map((c) => el('th', { scope: 'col', className: 'num', textContent: c }))));
    $('players').tBodies[0].replaceChildren(...p.players.map((x) => el('tr', {},
      el('td', { className: 'player' }, el('b', { textContent: x.name }), el('span', { textContent: x.team })),
      el('td', { className: 'num', textContent: String(x.total) }),
      ...cats.map((c) => el('td', { className: 'num', textContent: String(x[c] ?? 0) })))));
  }
  document.querySelectorAll('#posSeg button').forEach((b) => b.addEventListener('click', () => {
    pos = b.dataset.pos;
    document.querySelectorAll('#posSeg button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    if (data) draw();
  }));
  fetch('points_share.json', { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then((d) => { data = d; $('status').textContent = `${d.season}: players in 1% or more of all FPL teams in the last gameweek`; draw(); })
    .catch((e) => { $('error').hidden = false; $('error').textContent = `Could not load the figures (${e.message}).`; });
})();
