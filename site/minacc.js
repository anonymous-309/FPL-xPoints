// Minutes page, Accuracy tab: the minutes chances and minutes against what happened, all players and the owned group (players in 1%+ of FPL teams that gameweek; backtest.txt).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const f = (x, d = 1) => (Number.isFinite(x) ? x.toFixed(d) : '–');
  const p = (...kids) => el('p', {}, ...kids);
  const b = (t) => el('b', { textContent: t });
  const card = (title, ...kids) => el('section', { className: 'acc-card' }, el('h2', { textContent: title }), ...kids);
  const table = (head, rows, opts = {}) => el('div', { className: 'wrap' }, el('table', { className: 'acc-table' },
    el('thead', {}, el('tr', {}, ...head.map((h, k) => el('th', { scope: 'col', className: k ? 'num' : '', textContent: h })))),
    el('tbody', {}, ...rows.map((r) => el('tr', { className: opts.mark && opts.mark(r) ? 'on' : '' }, ...r.map((c, k) => el('td', { className: k ? 'num' : '', textContent: c })))))));
  let loaded = false;
  function sections(text) {
    const sec = {};
    let cur = null;
    text.split('\n').forEach((line) => {
      const m = line.match(/^=== (.+?) ===/);
      if (m) { cur = m[1]; sec[cur] = []; return; }
      if (cur && line.trim()) sec[cur].push(line);
    });
    return sec;
  }
  const rowsOf = (lines) => (lines || []).filter((l) => l.includes(' | ')).slice(1).map((l) => l.split(' | ').map((x) => x.trim()));
  // Part 1 (all players) and Part 2 (owned group): the chances and the minutes, from backtest.txt
  const CH_HEAD = ['Figure', 'Matches', 'Predicted', 'Real', 'Skill', 'AUC'];
  const MIN_HEAD = ['Figure', 'Matches', 'Predicted (avg)', 'Real (avg)', 'Average miss', 'Bias', 'Within 10 min'];
  const legend = () => p(b('Chances'), ': ', b('Predicted'), ' = the average chance, ', b('Real'), ' = how often it happened, ', b('Skill'),
    ' = how much better than giving every match the same average chance (0 = no better, 1 = perfect), ', b('AUC'),
    ' = how well it ranks the matches where it happened above those where it did not (0.5 = a coin flip, 1 = perfect). ', b('Minutes'), ': ',
    b('Average miss'), ' = how far the prediction was from his real minutes, ', b('Bias'), ' above 0 = predicted too high. ',
    b('Minutes when under 60'), ' and ', b('Minutes when 60-89'), ' compare his predicted minutes for that case (MinU60, Min6089) with what he played in the matches where it happened.');
  function part(title, intro, ch, mins) {
    if (!ch.length && !mins.length) return null;
    return card(title, p(intro),
      ch.length ? el('h3', { textContent: 'Chances' }) : null, ch.length ? table(CH_HEAD, ch) : null,
      mins.length ? el('h3', { textContent: 'Minutes' }) : null, mins.length ? table(MIN_HEAD, mins) : null);
  }
  function drawParts(text) {
    const S = sections(text);
    const intro = ((S['Minutes chances'] || []).find((l) => l.startsWith('Every')) || '').replace(/^Every test-season match/, 'Every match');
    const ci = (S['Minutes chances, owned group'] || []).find((l) => l.startsWith('The owned group')) || '';
    const lead = 'Last season (2025-26), GW6 to GW33 only: the first 5 gameweeks (form not known yet) and the last 5 (end-of-season rotation) are left out. Each figure was worked out before the match, the same way as now, and checked against what happened.';
    const out = [p(lead), legend(),
      part('Part 1. All players', `${intro}.`, rowsOf(S['Minutes chances']), rowsOf(S['Minutes, all players'])),
      part('Part 2. Owned group (players in 1%+ of FPL teams that gameweek)', `${ci}.`, rowsOf(S['Minutes chances, owned group']), rowsOf(S['Minutes, owned group']))].filter(Boolean);
    return { parts: out };
  }
  function draw([text]) {
    const P = text ? drawParts(text) : { parts: [] };
    $('accBox').replaceChildren(...(P.parts.length ? P.parts : [el('p', { className: 'meta', textContent: 'No minutes accuracy figures yet.' })]));
  }
  function show(v) {
    document.querySelectorAll('#viewSeg button').forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.view === v)));
    const acc = v === 'accuracy';
    $('accBox').hidden = !acc;
    $('filters').hidden = acc;
    document.querySelector('main').hidden = acc;
    const ft = document.querySelector('footer'); if (ft) ft.hidden = acc;
    if (acc && !loaded) {
      loaded = true;
      Promise.all([fetch('backtest.txt', { cache: 'no-cache' }).then((r) => (r.ok ? r.text() : null)).catch(() => null)]).then(draw)
        .catch((e) => $('accBox').replaceChildren(el('p', { className: 'error', textContent: `Could not load the figures (${e.message}).` })));
    }
  }
  document.querySelectorAll('#viewSeg button').forEach((x) => x.addEventListener('click', () => show(x.dataset.view)));
})();
