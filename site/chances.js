(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
  const state = { data: null, pos: '', sort: 'order', dir: 1, hideOut: true, overrides: XMin.load() };
  // key, header, value at full colour, format ('pct', 'pct1' or number of decimals)
  const METRICS = [
    ['pStart', 'Start', 1, 'pct'], ['pApp1', 'Appearance 1+', 1, 'pct'], ['pApp60', 'Appearance 60+', 1, 'pct'], ['pUnder60', 'Under 60', 1, 'pct'], ['pNotPlay', 'Not playing', 1, 'pct'],
    ['pScore', 'Score 1+', 0.6, 'pct'], ['npxGoals', 'Predicted NP goals', 0.8, 2], ['xPenGoals', 'Predicted pen goals', 0.15, 2], ['pAssist', 'Fantasy assist 1+', 0.35, 'pct'], ['xAssists', 'Predicted fantasy assists', 0.45, 2],
    ['pCs', 'Clean sheet', 0.6, 'pct'], ['xConceded', 'Conceded', 2.4, 2], ['pDefcon', 'DefCon', 0.7, 'pct'], ['xDefcon', 'DefCon actions', 14, 1], ['xSaves', 'Saves', 4.5, 1],
    ['pPenSave', 'Pen save', 0.03, 'pct1'], ['pPenMiss', 'Pen miss', 0.03, 'pct1'], ['pOwnGoal', 'Own goal', 0.03, 'pct1'],
    ['pRed', 'Red card', 0.02, 'pct1'], ['pYellow', 'Yellow card', 0.4, 'pct'], ['xBps', 'BPS', 32, 0], ['bonus', 'Bonus', 1.5, 2],
  ];
  // (i) on each column: what it is, where it comes from, how xPoints uses it
  const INFO = {
   "pApp1": [
    "Appearance 1+",
    "Chance he plays at least 1 minute",
    "Share of matches he played, weighted 5-4-3-2-1, times the FPL flag",
    "+1 point × this chance"
   ],
   "pApp60": [
    "Appearance 60+",
    "Chance he plays 60+ minutes",
    "As above, counting matches with 60+ minutes",
    "+1 more point × this chance. Also the factor for clean sheet and goals conceded."
   ],
   "pScore": [
    "Score 1+",
    "Chance he scores at least once, penalties included",
    "1 − e<sup>−(Predicted NP goals + Predicted pen goals)</sup>",
    "For reference only; xPoints uses Predicted NP goals and Predicted pen goals"
   ],
   "npxGoals": [
    "NPxGoals",
    "Expected open-play goals (no penalties) over 90 minutes",
    "Non-penalty goals per 90, built in steps. (1) Baseline: his own non-penalty xG per 90 over up to 38 matches (weight halving every 12 gameweeks), padded with one 90 at the average of his roles: six roles from where he starts in FotMob line-ups (goalkeeper, centre-back, full-back or wing-back, holding or central midfielder, attacking midfielder or winger, forward), mixed by his latest 5 starts (3 as attacking midfielder and 2 as holding midfielder: 60% and 40%). (2) Finishing: his non-penalty goals (50%) and xG on target (25%) against his xG, trusted only after about 15 xG. (3) A Poisson model adds recent form, his team's attack, the opponent's defence and home or away. (4) Scaled to his team's expected goals in the match. Shots and chances created are not used: xG already counts them. NPxG = FPL's xG minus 0.79 per penalty taken.",
    "(Predicted NP goals + Predicted pen goals) × xMin/90 × goal points (FWD 4, MID 5, DEF 6, GK 10)"
   ],
   "xPenGoals": [
    "Pen goals",
    "Expected penalty goals over 90 minutes",
    "Team penalties per match × his pen share × 0.79 (a penalty's xG: about 21% are missed or saved). His pen share: the number 1 takes every penalty while he is on the pitch; the number 2 takes those left while the number 1 is off, and so on (the chance each is on the pitch comes from his minutes). The Pen share on the <a href=\"setpieces.html\">Set pieces</a> page is this share times xMin/90. If you edit the xMin of a taker above him on the Minutes page, this follows.",
    "Added to Predicted NP goals as above"
   ],
   "xAssists": [
    "xAssists",
    "Expected assists over 90 minutes",
    "The same way as Predicted NP goals: baseline his own xA per 90 padded with 10 90s at his role's average, then how his fantasy assists compare with his xA, recent form, his team's attack, the opponent's defence and home or away, and his team's expected goals in the match. Shots and chances created are not used: xA already counts the chances.",
    "xAssists × xMin/90 × 3"
   ],
   "pAssist": [
    "Fantasy assist 1+",
    "Chance of at least one FPL assist",
    "1 − e<sup>−Predicted fantasy assists</sup>",
    "For reference only"
   ],
   "pCs": [
    "Clean sheet",
    "Chance his team keeps a clean sheet",
    "e<sup>−Conceded</sup>: the chance of conceding 0",
    "Appearance 60+ × the chance of no goal while he is on (his minutes in a 60+ match, not always 90) × clean sheet points (GK/DEF 4, MID 1, FWD 0)"
   ],
   "xConceded": [
    "Conceded",
    "Goals his team is expected to concede",
    "His team's defence and the opponent's attack (real goals 70%, xG 30%), home or away",
    "GK/DEF: −1 point per 2 goals conceded, as the expected value of (goals conceded while he is on ÷ 2, rounded down), times Appearance 60+"
   ],
   "xDefcon": [
    "DefCon actions",
    "Defensive actions FPL counts (clearances, blocks, interceptions, tackles; recoveries too for MID and FWD)",
    "His own DefCon actions per 90 (recent matches count more: half as much 12 matches later; padded with 1 match at his position's average: centre-backs and full-backs apart, central and other midfielders apart, from the FotMob line-ups) × the opponent ratio to the power 0.5 (how many DefCon actions sides make against that opponent, over the league average: Arsenal above 1, Sunderland below; data from 2025-26)",
    "Used for DefCon"
   ],
   "pDefcon": [
    "DefCon",
    "Chance of reaching the DefCon threshold: 10 actions for DEF, 12 for MID and FWD",
    "From DefCon actions: the chance of reaching the threshold with that many expected over 90 (a count a little more spread than Poisson, checked on 2025-26 full-90 matches)",
    "2 points × (Appearance 60+ × the chance in his minutes when he plays 60+ + the chance of a short appearance × the chance in those minutes): his DefCon actions × minutes/90 is what he is expected to make, and the chance of reaching 10 or 12 with that many falls fast with fewer minutes (not for GK)."
   ],
   "xSaves": [
    "Saves",
    "Expected saves (GK only)",
    "His save record, his team's defence, the opponent's attack",
    "+1 point per 3 saves: the expected value of (saves ÷ 3, rounded down) × xMin/90"
   ],
   "pPenSave": [
    "Pen save",
    "Chance he saves a penalty (GK only)",
    "Penalties the opponent is expected to win (league rate × the opponent's attack) × the share of penalties saved (about 12%)",
    "Expected number × xMin/90 × 5"
   ],
   "pPenMiss": [
    "Pen miss",
    "Chance he misses a penalty",
    "Penalties he takes × the league miss rate",
    "Expected number × xMin/90 × (−2)"
   ],
   "pOwnGoal": [
    "Own goal",
    "Chance of an own goal",
    "His own rate, pulled hard towards the average because own goals are rare",
    "Expected number × xMin/90 × (−2)"
   ],
   "pRed": [
    "Red card",
    "Chance of a red card",
    "The average for his position; red cards are too rare to judge players one by one",
    "Expected number × xMin/90 × (−3)"
   ],
   "pYellow": [
    "Yellow card",
    "Chance of a yellow card",
    "His yellow card rate over about his last 114 matches, pulled towards the position average",
    "Expected number × xMin/90 × (−1)"
   ],
   "xBps": [
    "BPS",
    "Expected BPS score over 90 minutes",
    "His BPS record, form, his team and the opponent",
    "Used for Bonus"
   ],
   "bonus": [
    "Bonus",
    "Expected bonus points over 90 minutes",
    "The average of two methods. (1) A per-player model from his past bonus and BPS. (2) Each match simulated 2,000 times: goals go to scorers by Predicted NP goals + Predicted pen goals and to assisters by Predicted fantasy assists, clean sheets are added, plus each player's base BPS. The top 3 BPS from both teams get 3, 2 and 1.",
    "Bonus × xMin/90"
   ],
   "pStart": [
    "Start",
    "Chance he starts the match",
    "The share of his last 5 matches he started, weighted 5-4-3-2-1 (newest first, the same matches as his usual minutes), times the share of his usual minutes he is expected to play now (FPL flags, your edits on the Minutes page)",
    "Not used directly; it places the penalty takers on the pitch (Predicted pen goals)"
   ],
   "pUnder60": [
    "Under 60",
    "Chance he plays 1 to 59 minutes",
    "Appearance 1+ minus Appearance 60+",
    "1 appearance point; no clean sheet; DefCon in his short-match minutes"
   ],
   "pNotPlay": [
    "Not playing",
    "Chance he does not come on",
    "100% minus Appearance 1+",
    "No points (your bench player comes on instead)"
   ]
  };
  const LEAGUE_MISS = 0.22;
  const cache = new Map();
  // Goals split into open play (Predicted NP goals) and penalties. The penalty share follows the minutes set on the Minutes
  // page for the takers above him, so Score 1+, Predicted pen goals and Pen miss move with them.
  function figures(p, g) {
    if (!p.byGw[g]) return null;
    const d = XMin.withEdits(state.overrides, p, g, p.byGw[g]);
    const key = `${p.id}|${g}`;
    if (cache.has(key)) return cache.get(key);
    const miss = p.penMiss == null ? LEAGUE_MISS : p.penMiss;
    let penModel = 0, pen = 0, missed = 0;
    (d.fx || []).forEach((_, j) => {
      const tp = d.tp ? d.tp[j] : 0;
      penModel += (d.pc ? d.pc[j] : 0) * tp * (1 - miss);
      const pens = XMin.penCond(state.overrides, p, g, j) * tp;
      pen += pens * (1 - miss);
      missed += pens * miss;
    });
    const np = Math.max(0, d.xGoals - penModel);
    const out = { ...d, pUnder60: Math.max(0, d.pApp1 - d.pApp60), pNotPlay: 1 - d.pApp1, pStart: XMin.startChance(state.overrides, p, g), npxGoals: np, xPenGoals: pen, pScore: 1 - Math.exp(-(np + pen)), pPenMiss: d.fx ? 1 - Math.exp(-missed) : d.pPenMiss };
    cache.set(key, out);
    return out;
  }
  // One match of a double gameweek on its own: the same figures for that match only.
  function matchFigures(p, g, j) {
    const d = p.byGw[g], m = XMin.withEdits(state.overrides, p, g, d.byMatch[j], j);
    const miss = p.penMiss == null ? LEAGUE_MISS : p.penMiss;
    const tp = d.tp ? d.tp[j] : 0;
    const penModel = (d.pc ? d.pc[j] : 0) * tp * (1 - miss);
    const pens = XMin.penCond(state.overrides, p, g, j) * tp;
    const np = Math.max(0, m.xGoals - penModel), pen = pens * (1 - miss);
    return { ...m, opp: [m.opp], pUnder60: Math.max(0, m.pApp1 - m.pApp60), pNotPlay: 1 - m.pApp1, pStart: XMin.startChanceAt(state.overrides, p, g, j), npxGoals: np, xPenGoals: pen,
      pScore: 1 - Math.exp(-(np + pen)), pPenMiss: 1 - Math.exp(-pens * miss), match: j + 1, of: d.byMatch.length };
  }
  // the rows of a player in gameweek g: one, or one per match in a double gameweek
  const rowsOf = (p, g) => (p.byGw[g].byMatch && p.byGw[g].byMatch.length > 1 ? p.byGw[g].byMatch.map((_, j) => matchFigures(p, g, j)) : [figures(p, g)]);
  const isChance = (fmt) => fmt === 'pct' || fmt === 'pct1';
  const notApplicable = (p, key) => ((key === 'pDefcon' || key === 'xDefcon') && p.position === 'GK') || ((key === 'xSaves' || key === 'pPenSave') && p.position !== 'GK');

  function heat(cell, t) {
    const v = Math.max(0, Math.min(1, t));
    cell.style.background = `color-mix(in srgb, #0e5a41 ${Math.round(v * 100)}%, #edf3ec)`;
    cell.style.color = v > 0.68 ? '#fff' : '#17261f';
  }

  function showInfo(key) {
    const [label, what, from, use] = INFO[key];
    let pop = document.getElementById('infoPop');
    if (!pop) {
      pop = el('div', { id: 'infoPop', className: 'info-pop', role: 'dialog' });
      document.body.append(pop);
      document.addEventListener('click', (e) => { if (!pop.hidden && !e.target.closest('#infoPop') && !e.target.closest('.info-btn')) pop.hidden = true; });
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape') pop.hidden = true; });
    }
    const para = (t, h) => { const n = el('p', {}); n.innerHTML = `<b>${t}</b> ${h}`; return n; };
    pop.replaceChildren(el('div', { className: 'info-head' }, el('b', { textContent: label }),
      el('button', { type: 'button', className: 'info-close', textContent: '×', 'aria-label': 'Close', onclick: () => { pop.hidden = true; } })),
      para('What it is:', what), para('Where it comes from:', from), para('In xPoints:', use));
    pop.hidden = false;
  }
  function header() {
    const cols = [['name', 'Player'], ['price', 'Price'], ['opp', 'Opponent'], ...METRICS.map(([k, l]) => [k, l])];
    $('table').tHead.replaceChildren(el('tr', {}, ...cols.map(([key, label]) => {
      const th = el('th', { scope: 'col' }, el('button', { type: 'button', textContent: label, onclick: () => {
        if (state.sort === key) state.dir *= -1; else { state.sort = key; state.dir = key === 'name' || key === 'opp' ? 1 : -1; }
        render();
      } }));
      if (INFO[key]) th.append(el('button', { type: 'button', className: 'info-btn', textContent: 'i', 'aria-label': `About ${label}`, onclick: (e) => { e.stopPropagation(); showInfo(key); } }));
      if (state.sort === key) th.setAttribute('aria-sort', state.dir < 0 ? 'descending' : 'ascending');
      return th;
    })));
  }

  function row(p, d) {
    const name = el('td', { className: 'player', title: p.news || p.fullName }, el('b', { textContent: p.name }), el('span', { textContent: `${p.team} ${p.position}` }));
    if (p.role && p.role !== p.position) name.querySelector('b').append(' ', el('span', { className: 'oop', textContent: 'OOP', title: `Listed as ${p.position} but plays as ${p.role}` }));
    const cells = METRICS.map(([key, , full, fmt]) => {
      if (notApplicable(p, key)) return el('td', { className: 'none', textContent: '–' });
      const v = d[key];
      const text = fmt === 'pct' ? `${Math.round(v * 100)}%` : fmt === 'pct1' ? `${(v * 100).toFixed(1)}%` : v.toFixed(fmt);
      const c = el('td', { className: 'gw prob' }, el('strong', { textContent: text }));
      heat(c, v / full);
      return c;
    });
    const opp = el('td', { className: 'opp', textContent: d.opp.join(', ') });
    if (d.match) opp.append(el('span', { className: 'dgw-tag', textContent: ` (${d.match} of ${d.of})` }));
    return el('tr', { className: d.match > 1 ? 'dgw-next' : '' }, name, el('td', { textContent: `£${p.price.toFixed(1)}` }), opp, ...cells);
  }

  function render() {
    if (!state.data) return;
    header();
    $('order').setAttribute('aria-pressed', String(state.sort === 'order'));
    const gw = $('gw').value, q = $('search').value.trim().toLowerCase(), team = $('team').value, max = parseFloat($('price').value);
    const rank = state.sort === 'order' ? XMin.order(state.data, state.overrides) : null;
    const value = (p, d) => (rank ? rank(p) : state.sort === 'name' ? p.name.toLowerCase() : state.sort === 'price' ? p.price : state.sort === 'opp' ? d.opp.join() : d[state.sort]);
    const list = state.data.players
      .filter((p) => p.byGw[gw] && !(state.hideOut && Math.round(p.byGw[gw].pApp1 * 100) === 0 && Math.round(p.byGw[gw].pApp60 * 100) === 0) && (!state.pos || p.position === state.pos) && (!team || p.team === team) && (!(max > 0) || p.price <= max)
        && (!q || p.name.toLowerCase().includes(q) || p.fullName.toLowerCase().includes(q)))
      .flatMap((p) => rowsOf(p, gw).map((d) => [p, d]))
      .sort(([a, da], [b, db]) => { const x = value(a, da), y = value(b, db); return (x < y ? -1 : x > y ? 1 : 0) * state.dir || (da.match || 0) - (db.match || 0); });
    $('table').tBodies[0].replaceChildren(...(list.length ? list.map(([p, d]) => row(p, d))
      : [el('tr', {}, el('td', { colSpan: METRICS.length + 3, className: 'none', textContent: 'No players match these filters. Widen the price, team or position.' }))]));
  }

  $('filters').addEventListener('input', render);
  $('order').addEventListener('click', () => { state.sort = 'order'; state.dir = 1; render(); });
  window.addEventListener('storage', (e) => { if (e.key === null || e.key === 'xmin-overrides') { state.overrides = XMin.load(); cache.clear(); render(); } });
  $('hide-out').addEventListener('click', () => {
    state.hideOut = !state.hideOut;
    $('hide-out').setAttribute('aria-pressed', String(state.hideOut));
    render();
  });
  $('filters').addEventListener('submit', (e) => e.preventDefault());
  document.querySelectorAll('#filters .seg button').forEach((b) => b.addEventListener('click', () => {
    state.pos = b.dataset.pos;
    document.querySelectorAll('#filters .seg button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    render();
  }));

  fetch('data.json', { cache: 'no-cache' })
    .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then((data) => {
      state.data = data;
      XMin.setPlayers(data.players, data.penPatterns, data.dcSize);
      $('gw').replaceChildren(...data.gws.map((g) => el('option', { value: String(g), textContent: `GW${g}` })));
      $('team').append(...[...new Set(data.players.map((p) => p.team))].sort().map((t) => el('option', { value: t, textContent: t })));
      const when = new Date(data.updatedAt).toLocaleString('en-GB', { dateStyle: 'short', timeStyle: 'short' });
      $('status').textContent = `Updated ${when}`;
      $('wrap').hidden = false;
      render();
    })
    .catch(() => {
      $('error').textContent = 'Could not load the data. Check the latest run in the GitHub Actions tab, then reload this page.';
      $('error').hidden = false;
      $('status').textContent = 'No data yet';
    });

  // Accuracy tab: the Chance 90min figures tested on last season's matches where the player played the full 90
  let accLoaded = false;
  function showView(v) {
    document.querySelectorAll('#viewSeg button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === v)));
    const acc = v === 'accuracy';
    $('accBox').hidden = !acc;
    $('filters').hidden = acc;
    document.querySelector('main').hidden = acc;
    const notes = document.querySelector('footer'); if (notes) notes.hidden = acc;
    if (acc && !accLoaded) {
      accLoaded = true;
      fetch('backtest.txt', { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(r.status); return r.text(); })
        .then(drawAcc)
        .then(() => fetch('steps.json', { cache: 'no-cache' }).then((r) => (r.ok ? r.json() : null)).catch(() => null))
        .then((st) => { if (st) $('accBox').prepend(el('section', { className: 'acc-card' }, el('p', {}, 'One player\'s NP goals, fantasy assists and DefCon actions, step by step: ', el('a', { href: 'explain.html', textContent: 'How it works' }), '.'))); }).catch((e) => $('accBox').replaceChildren(el('p', { className: 'error', textContent: `Could not load the accuracy figures (${e.message}).` })));
    }
  }
  // One player, step by step: how his NP goals, fantasy assists and DefCon actions per 90 are built (steps.json)
  const FEAT = {
    blend_g50: 'His finishing record: goals 50%, xG 25%, xG on target 25%', form_xg: 'Recent form (xG in his latest matches against his usual)',
    l_xa: 'His xA per 90 (step 3)', form_xa: 'Recent form (xA in his latest matches against his usual)', creat: 'His fantasy assists against his xA',
    l_shots: 'His shots per 90 against his role', l_kp: 'His chances created per 90 against his role',
    l_team_att: "His team's attack", gap_team_att: "His team's goals against its xG", l_opp_def: "Opponent's defence (goals it lets in)",
    gap_opp_def: "Opponent's goals let in against its xG let in", was_home: 'Home (1) or away (0)', is_DEF: 'Defender', is_MID: 'Midfielder', is_FWD: 'Forward',
  };
  const ROLE = { CB: 'centre-backs', FB: 'full-backs', DEF: 'defenders', CM: 'central midfielders', OM: 'other midfielders', MID: 'midfielders', FWD: 'forwards' };
  function stepCardFor(steps) {
    const f2 = (x, d = 3) => (x == null ? '–' : Number(x).toFixed(d));
    const gf = steps.gf || [], af = steps.af || [];
    steps = steps.players || {};
    const box = el('div', {});
    const input = el('input', { type: 'search', placeholder: 'Type a player', autocomplete: 'off' });
    input.setAttribute('list', 'stepPlayers');
    const list = el('datalist', { id: 'stepPlayers' });
    const ids = Object.keys(steps).sort((a, b) => steps[a].name.localeCompare(steps[b].name));
    const lab = (id) => `${steps[id].name} · ${steps[id].team} ${steps[id].position}`;
    list.replaceChildren(...ids.map((id) => el('option', { value: lab(id) })));
    const match = el('select', {});
    match.setAttribute('aria-label', 'Match');
    let cur = null;
    const rowsTable = (rows) => el('div', { className: 'wrap' }, el('table', { className: 'acc-table step-table' },
      el('thead', {}, el('tr', {}, el('th', { scope: 'col', textContent: 'Step' }), el('th', { scope: 'col', className: 'num', textContent: 'His value' }), el('th', { scope: 'col', className: 'num', textContent: 'Per 90' }))),
      el('tbody', {}, ...rows.map(([a, b, c, strong]) => el('tr', { className: strong ? 'step-total' : '' }, el('td', { textContent: a }), el('td', { className: 'num', textContent: b }), el('td', { className: 'num', textContent: c }))))));
    const model = (x, what, names) => [
      [`4. Model start: an average player`, '', f2(x.start)],
      ...x.f.map(([val, fac], i) => [`   × ${FEAT[names[i]] || names[i]}`, val == null ? '–' : Number(val).toFixed(2), `×${f2(fac, 2)}`]),
      [`= Model ${what}`, '', f2(x.glm), true],
      ["5. × Team scale: his team's expected goals in this match against its players' sum", '', `×${f2(x.ts, 2)}`],
      [`= ${what} per 90 shown on the site`, '', f2(x.final), true],
    ];
    function draw() {
      const p = steps[cur];
      const m = p && p.m[Number(match.value) || 0];
      if (!m) { box.replaceChildren(); return; }
      const g = m.g, a = m.a, dc = m.dc;
      const parts = [
        el('h3', { textContent: `${p.name} (${p.team} ${p.position}), GW${m.gw} v ${m.opp}: NP goals` }),
        rowsTable([
          [`1. His own non-penalty xG per 90 (over ${f2(g.n90, 1)} weighted 90s; his NP goals per 90: ${f2(g.ownG)})`, '', f2(g.ownXg)],
          [`2. Average xG per 90 of his roles, mixed by where he started his latest 5 matches (${m.role6 || 'his FPL position'})`, '', f2(g.prior)],
          ['3. Baseline: his own figure padded with one 90 at that average', '', f2(g.shrunk), true],
          ...model(g, 'NP goals', gf),
        ]),
        el('h3', { textContent: 'Fantasy assists' }),
        rowsTable([
          [`1. His own xA per 90 (over ${f2(a.n90, 1)} weighted 90s; his fantasy assists per 90: ${f2(a.ownA)})`, '', f2(a.ownXa)],
          ["2. Average xA per 90 of players in his role", '', f2(a.prior)],
          ['3. Baseline: his own figure padded with 10 90s at that average (fewer 90s: closer to it)', '', f2(a.shrunk), true],
          ...model(a, 'fantasy assists', af),
        ]),
      ];
      if (dc) {
        parts.push(el('h3', { textContent: 'DefCon actions' }), rowsTable([
          [`1. His own DefCon actions per 90 (over ${f2(dc.n, 1)} weighted matches)`, '', f2(dc.own, 2)],
          [`2. Average of ${ROLE[dc.role] || dc.role} (from where he starts in FotMob line-ups)`, '', f2(dc.avg, 2)],
          [`3. Own figure padded with ${dc.k} match at that average`, '', f2(dc.shrunk, 2), true],
          [`4. × Opponent: DefCon actions sides make against them, against the league (${f2(dc.opp, 2)}) to the power ${dc.pow}`, f2(dc.opp, 2), `×${f2(Math.pow(dc.opp, dc.pow), 3)}`],
          ['= DefCon actions per 90 shown on the site', '', f2(dc.final, 2), true],
        ]));
      }
      parts.push(el('p', { className: 'meta', textContent: 'Each × is how much that input moves the figure against an average player (×1.00 = no change). His value is on the model\'s scale (most are logs: 0 = average). The model learnt these weights from past seasons. The figures are per 90 minutes, before minutes and penalties.' }));
      box.replaceChildren(...parts);
    }
    input.addEventListener('change', () => {
      const q = input.value.trim().toLowerCase();
      cur = ids.find((id) => lab(id).toLowerCase() === q) || ids.find((id) => steps[id].name.toLowerCase() === q) || null;
      match.replaceChildren(...(cur ? steps[cur].m.map((m, i) => el('option', { value: String(i), textContent: `GW${m.gw} v ${m.opp}` })) : []));
      draw();
    });
    match.addEventListener('change', draw);
    return el('section', { className: 'acc-card' },
      el('h2', { textContent: 'One player, step by step' }),
      el('p', { textContent: 'Pick a player and an upcoming match to see how his NP goals, fantasy assists and DefCon actions per 90 are worked out, step by step.' }),
      el('div', { className: 'filters step-pick' }, el('label', {}, 'Player ', input), list, el('label', {}, 'Match ', match)), box);
  }

  function drawAcc(text) {
    const sec = {};
    let cur = null;
    text.split('\n').forEach((line) => {
      const m = line.match(/^=== (.+?) ===/);
      if (m) { cur = m[1]; sec[cur] = []; return; }
      if (cur && line.includes(' | ')) sec[cur].push(line.split(' | ').map((x) => x.trim()));
    });
    const table = (head, rows) => el('div', { className: 'wrap' }, el('table', { className: 'acc-table' },
      el('thead', {}, el('tr', {}, ...head.map((h, k) => el('th', { scope: 'col', className: k ? 'num' : '', textContent: h })))),
      el('tbody', {}, ...rows.map((r) => el('tr', {}, ...r.map((c, k) => el('td', { className: k ? 'num' : '', textContent: c })))))));
    const block = (name, title, intro) => {
      // the expected numbers (as the page's Predicted NP goals and Predicted fantasy assists columns) first
      const first = (f) => (/^Predicted (NP goals|fantasy assists|DefCon actions)/.test(f) ? 0 : 1);
      const main = (sec[name] || []).slice(1).sort((x, y) => first(x[0]) - first(y[0]));
      const bands = (sec[`${name}, by predicted chance`] || []).slice(1);
      if (!main.length) return null;
      // predicted numbers (goals, assists, saves) in their own table, with the correlation; then the chances
      const isNum = (r) => /^corr /.test(r[5] || '') || ['', '|', '–'].includes((r[5] || '').trim()) || /^Save points/.test(r[0]);
      const short = { 'Predicted NP goals': 'NP goals', 'Predicted fantasy assists': 'Fantasy assists', 'Predicted DefCon actions': 'DefCon actions', 'Predicted saves': 'Saves', 'Save points (1 per 3 saves)': 'Save points (1 per 3 saves)' };
      const nums = main.filter(isNum).map((r) => [short[r[0]] || r[0], r[1], r[2], r[3], r[4], (r[5] || '').replace(/^corr /, '')].map((c) => (['|', ''].includes(String(c).trim()) ? '–' : c)));
      const chances = main.filter((r) => !isNum(r));
      const out = [el('h2', { textContent: title }), ...intro.map((t) => el('p', { textContent: t }))];
      if (nums.length) out.push(el('h3', { textContent: 'Predicted numbers' }), table(['Figure', 'Matches', 'Predicted', 'Real', 'Skill', 'Corr.'], nums));
      if (chances.length) out.push(el('h3', { textContent: 'Chances' }), table(['Figure', 'Matches', 'Predicted', 'Real', 'Skill', 'AUC'], chances));
      const byFig = {};
      bands.forEach((r) => { (byFig[r[0]] = byFig[r[0]] || []).push(r.slice(1)); });
      Object.entries(byFig).sort((x, y) => first(x[0]) - first(y[0])).forEach(([fig, rows]) => {
        const num = { Saves: 'saves', 'Predicted NP goals': 'NP goals', 'Predicted fantasy assists': 'fantasy assists', 'Predicted DefCon actions': 'DefCon actions' }[fig];
        out.push(el('h3', { textContent: num ? `${fig}: by predicted number` : `${fig}: by predicted chance` }),
          table(num ? [`Predicted ${num}`, 'Predicted', 'Real', 'Matches'] : ['Predicted chance', 'Predicted', 'Real', 'Matches'], rows));
      });
      const ym = (sec[`${name}, yellow card by minutes played`] || []).slice(1);
      if (ym.length) out.push(el('h3', { textContent: 'Yellow card: by minutes he played' }), table(['Minutes', 'Predicted', 'Real', 'Matches'], ym));
      return el('section', { className: 'acc-card' }, ...out);
    };
    const explain = 'Predicted = the average chance the model gave (for the predicted numbers of NP goals, fantasy assists, DefCon actions and saves: the average number); Real = how often it happened (for those: the real average number). Skill: how much better than giving every player his position\'s average (0 = no better, 1 = perfect). AUC: how well it puts the matches where it happened above those where it did not (0.5 = a coin flip, 1 = perfect). Corr.: how closely the predicted numbers follow the real ones, match by match (0 = not at all, 1 = exactly).';
    const cards = [
      block('Chance 90min at real minutes', 'How accurate the Chance 90min figures are: at the minutes he really played, every match', [
        'Tested on last season (2025-26): every figure was worked out before each match, the same way as now, and checked against what happened. Every match he played (1 minute or more) is used. Each per-90 figure is scaled to the minutes he really played in that match (a 30-minute cameo gets a third of the 90-minute rate; DefCon uses his expected actions for those minutes). This tests the per-90 rates on all matches, still without any minutes guess.', explain]),
      block('Chance 90min on full-90 matches', 'How accurate the Chance 90min figures are: full-90 matches only', [
        'Only matches where the player played the full 90 minutes are used, because that is exactly what this page shows (every column assumes 90 minutes), so no minutes guess gets in the way.', explain]),
    ].filter(Boolean);
    // The three main figures, step by step: what each step of the formula adds (every match he played, at his real minutes)
    const steps = (sec['Step by step'] || []).slice(1);
    const stepCard = steps.length ? el('section', { className: 'acc-card' },
      el('h2', { textContent: 'Step by step: NP goals, fantasy assists, DefCon actions' }),
      el('p', { textContent: 'Each figure is built in steps. Every row checks the figure as it stands after that step, on every match of last season (2025-26) where the player played, worked out before the match and scaled to the minutes he really played. If a step makes Skill or Corr. go down, that step hurts.' }),
      el('p', { className: 'meta', textContent: 'Predicted / Real: average per match. Skill: how much better than giving every player his position\'s average (0 = no better, below 0 = worse); it also drops when the level is off (predicted too high or too low on average). Corr.: how well the predicted numbers follow the real ones, match by match, whatever the level (0 = not at all, 1 = exactly).' }),
      ...['NP goals', 'Fantasy assists', 'DefCon actions'].flatMap((m) => {
        const rows = steps.filter((r) => r[0] === m).map((r) => [r[1], r[3], r[4], r[5], r[6]]);
        return rows.length ? [el('h3', { textContent: `${m} (${steps.find((r) => r[0] === m)[2]} matches)` }), table(['Step', 'Predicted', 'Real', 'Skill', 'Corr.'], rows)] : [];
      })) : null;
    if (stepCard) {
      // everything else is secondary: folded away under the step-by-step tables
      const more = el('details', { className: 'acc-more' }, el('summary', { textContent: 'Other figures (chances, bands, yellow cards, saves)' }), ...cards);
      $('accBox').replaceChildren(stepCard, more);
      return;
    }
    if (!cards.length) { $('accBox').replaceChildren(el('p', { className: 'meta', textContent: 'No accuracy figures yet.' })); return; }
    if (cards.length > 1) {
      // two tests on this tab: say so at the top, with a jump to the second
      cards[1].id = 'acc-full90';
      cards.unshift(el('p', { className: 'meta' }, 'Two tests below: every match at the minutes he really played, then ',
        el('a', { href: '#acc-full90', textContent: 'full-90 matches only' }), '.'));
    }
    cards.push(el('p', { className: 'meta', textContent: 'Groups with few matches move a lot by luck alone: a group of 100 matches at 20% can come out anywhere from about 12% to 28%.' }));
    $('accBox').replaceChildren(...cards);
  }
  document.querySelectorAll('#viewSeg button').forEach((b) => b.addEventListener('click', () => showView(b.dataset.view)));
})();
