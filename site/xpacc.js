// xPoints page, Accuracy tab: xPoints against real FPL points for the owned group (players in 1%+ of FPL teams that gameweek), GW6 to GW33 of last season (backtest.txt).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const p = (...kids) => el('p', {}, ...kids);
  const b = (t) => el('b', { textContent: t });
  const card = (title, ...kids) => el('section', { className: 'acc-card' }, el('h2', { textContent: title }), ...kids);
  const table = (head, rows, opts = {}) => el('div', { className: 'wrap' }, el('table', { className: 'acc-table' },
    el('thead', {}, el('tr', {}, ...head.map((h, k) => el('th', { scope: 'col', className: k && !(opts.text || []).includes(k) ? 'num' : '', textContent: h })))),
    el('tbody', {}, ...rows.map((r) => el('tr', { className: opts.mark && opts.mark(r) ? 'on' : '' }, ...r.map((c, k) => el('td', { className: k && !(opts.text || []).includes(k) ? 'num' : '', textContent: c })))))));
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
  const firstLine = (lines, start) => (lines || []).find((l) => l.startsWith(start)) || '';
  function draw(text) {
    const S = sections(text || '');
    const main = rowsOf(S['xPoints accuracy, owned group']);
    if (!main.length) { $('accBox').replaceChildren(el('p', { className: 'meta', textContent: 'No xPoints accuracy figures yet.' })); return; }
    const intro = firstLine(S['xPoints accuracy, owned group'], 'The owned group');
    const all = main[0];
    const out = [
      card('How accurate xPoints is: the owned group',
        p(`Last season (2025-26), GW6 to GW33 only: the first 5 gameweeks (form not known yet) and the last 5 (end-of-season rotation) are left out. Each player's xPoints was worked out before the match, the same way as now, and checked against his real FPL points. ${intro}.`),
        p(b('Average miss'), ' = how far xPoints was from his real points in one match; ', b('RMSE'), ' = the same, with big misses (a hat-trick, a red card) counting more; ',
          b('Bias'), ' below 0 = xPoints was lower than what he scored; ', b('Correlation'), ' = how well xPoints ranks the matches (0 = no better than chance, 1 = perfect).'),
        table(['Group', 'Matches', 'xPoints per match', 'Real per match', 'Average miss', 'RMSE', 'Bias', 'Correlation'], main, { mark: (r) => r[0] === 'All' }),
        p(`The owned group is every player in 1% or more of all FPL teams in that gameweek: the players managers really pick. A player counts only in the gameweeks he was that widely owned, and the group is set before each gameweek, so good and bad luck even out and a bias near 0 is the target (now ${all[6]}). One match is mostly luck: a goal or a clean sheet swings it by 4 to 10 points, so no forecast gets close to every match.`)),
    ];
    const parts = rowsOf(S['xPoints accuracy, owned group, by part']);
    if (parts.length) out.push(card('Where the points came from',
      p('Per match, each part of xPoints against the real points from that part. A difference below 0 means the part was under-predicted.'),
      table(['Part', 'xPoints per match', 'Real per match', 'Difference'], parts)));
    const cap = rowsOf(S['xPoints accuracy, owned group, captain pick']);
    if (cap.length) out.push(card('Captain pick',
      p(firstLine(S['xPoints accuracy, owned group, captain pick'], 'Each gameweek') + '.'),
      table(['Figure', 'Value'], cap, { mark: (r) => r[0].startsWith("The model's pick") })));
    const cal = rowsOf(S['xPoints accuracy, owned group, by xPoints']);
    if (cal.length) out.push(card('By xPoints: average xPoints against average real points',
      p('Every match grouped by its xPoints: under 2.5, steps of 0.5, then 5.0 and over. If xPoints is right, the real average in each row sits close to the xPoints average; a difference below 0 means those matches scored more than predicted. Rows with few matches swing a lot, so look at the trend.'),
      table(['xPoints', 'Matches', 'xPoints (avg)', 'Real (avg)', 'Difference'], cal, { mark: (r) => Number(r[1]) < 30 ? false : Math.abs(parseFloat(r[4])) >= 0.5 })));
    const rm = S['Owned group, RMSE each gameweek'] || [];
    const tabs = []; let cur = null;
    rm.forEach((l) => { if (!l.includes(' | ')) { cur = null; return; } const r = l.split(' | ').map((c) => c.trim()); if (!cur || r.length !== cur.n) { cur = { n: r.length, rows: [] }; tabs.push(cur); } cur.rows.push(r); });
    if (tabs.length >= 2) out.push(card('The miss each gameweek (RMSE)',
      p(b('RMSE'), ' = the miss in points, big misses counting more; lower is better. It is worked out for the owned players of each gameweek, then averaged over the gameweeks. ',
        b('At real minutes'), ' puts in the minutes he really played (players who played, penalties left out): it takes the minutes guess out and judges the goal, assist, bonus, clean sheet and DefCon figures alone. This is the figure used to test changes to those models.'),
      table(['Measure', 'Player-gameweeks', 'Predicted per match', 'Real per match', 'RMSE, average of the gameweeks', 'RMSE, all together'], tabs[0].rows.slice(1), { text: [0], mark: (r) => r[0].startsWith('xPoints') || r[0].startsWith('At real minutes') }),
      el('details', {}, el('summary', { textContent: 'Each gameweek' }),
        table(['GW', 'Owned players', 'Played', 'RMSE with xMin', 'RMSE at real minutes'], tabs[1].rows.slice(1), { mark: (r) => r[0] === 'Average' }))));
    $('accBox').replaceChildren(...out);
  }
  let loaded = false;
  function show(v) {
    document.querySelectorAll('#viewSeg button').forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.view === v)));
    const acc = v === 'accuracy', stp = v === 'steps', str = v === 'strength';
    $('accBox').hidden = !acc;
    if ($('stepBox')) $('stepBox').hidden = !stp;
    if ($('strengthBox')) $('strengthBox').hidden = !str;
    $('filters').hidden = acc || stp || str;
    document.querySelector('main').hidden = acc || stp || str;
    const ft = document.querySelector('footer'); if (ft) ft.hidden = acc || stp || str;
    if (acc && !loaded) {
      loaded = true;
      fetch('backtest.txt', { cache: 'no-cache' }).then((r) => (r.ok ? r.text() : null)).catch(() => null).then(draw)
        .catch((e) => $('accBox').replaceChildren(el('p', { className: 'error', textContent: `Could not load the figures (${e.message}).` })));
    }
  }
  document.querySelectorAll('#viewSeg button').forEach((x) => x.addEventListener('click', () => show(x.dataset.view)));
})();
