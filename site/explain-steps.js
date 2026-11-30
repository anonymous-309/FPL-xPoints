// How it works: one player's predicted NP goals, fantasy assists and DefCon actions over 90, step by step (steps.json).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const f = (x, d = 3) => (x == null || !isFinite(x) ? '–' : Number(x).toFixed(d));
  const FEAT = {
    blend_g50: 'his baseline (step 3) with his finishing: goals (50%) and xG on target (25%) against his xG',
    form_xg: 'recent form: his xG in the latest matches against his usual',
    l_xa: 'his baseline (step 3)',
    form_xa: 'recent form: his xA in the latest matches against his usual',
    creat: 'his fantasy assists against his xA',
    l_team_att: "his team's attack (xG per match against the league)",
    gap_team_att: "his team's goals against its xG",
    l_opp_def: "the opponent's defence (xG it lets in against the league)",
    gap_opp_def: "the opponent's goals let in against its xG let in",
    was_home: 'home or away',
    is_DEF: 'defender', is_MID: 'midfielder', is_FWD: 'forward',
  };
  const ROLE = { CB: 'centre-backs', FB: 'full-backs and wing-backs', DEF: 'defenders', CM: 'central midfielders', OM: 'other midfielders (wide, attacking)', MID: 'midfielders', FWD: 'forwards', DM: 'holding and central midfielders', AM: 'attacking midfielders and wingers', GK: 'goalkeepers' };
  const ROLE6 = { GK: 'goalkeeper', CB: 'centre-back', FB: 'full-back / wing-back', DM: 'holding / central midfielder', AM: 'attacking midfielder / winger', FWD: 'forward' };
  const mixText = (m) => (m ? m.split(' ').reduce((a, x, i, arr) => (i % 2 ? a : a.concat(`${arr[i + 1]} ${ROLE6[x] || x}`)), []).join(', ') : '');

  let steps = null, cur = null;

  function model(x, names, what, pos) {
    // the three position inputs together: his position against the average player
    let posFac = 1;
    const all = [];
    x.f.forEach(([val, fac], i) => {
      if (fac == null) return;
      if (/^is_/.test(names[i])) { posFac *= fac; return; }
      const name = names[i] === 'was_home' ? (val >= 0.5 ? 'playing at home' : 'playing away') : (FEAT[names[i]] || names[i]);
      all.push({ name, val, fac });
    });
    all.push({ name: `his position (${pos})`, fac: posFac });
    const parts = all.filter((p) => Math.abs(p.fac - 1) >= 0.005);
    const same = all.length - parts.length;
    return el('li', {},
      `The model starts from an average player, ${f(x.start)}, and multiplies by each input (×1.00 = no change; the model learnt these weights from past seasons):`,
      el('ul', {}, ...parts.map((p) => el('li', { textContent: `× ${f(p.fac, 2)} for ${p.name}` }))),
      same ? el('p', { className: 'meta', textContent: `${same} other input${same > 1 ? 's' : ''} at about ×1.00.` }) : null,
      el('p', {}, `${f(x.start)} × ${parts.map((p) => f(p.fac, 2)).join(' × ') || '1'} = `, el('b', { textContent: f(x.glm) }), ` ${what} over 90.`));
  }

  function draw() {
    const p = steps && steps.players[cur];
    const m = p && p.m[Number($('stepMatch').value) || 0];
    if (!m) { $('stepOut').replaceChildren(); return; }
    const g = m.g, a = m.a, dc = m.dc, kg = steps.kg, ka = steps.ka;
    const out = [el('h3', { textContent: `${p.name} (${p.team} ${p.position}), GW${m.gw} v ${m.opp}` })];

    out.push(el('h4', { textContent: 'Predicted NP goals' }), el('ol', {},
      el('li', { textContent: `His own non-penalty xG per 90: ${f(g.ownXg)}, over ${f(g.n90, 1)} weighted 90s (a match counts half as much 12 gameweeks later). His real non-penalty goals per 90 over the same matches: ${f(g.ownG)}.` }),
      el('li', { textContent: `The average non-penalty xG per 90 of his roles${m.role6 ? ` (${mixText(m.role6)}, from his latest 5 starts)` : ''}: ${f(g.prior)}.` }),
      el('li', {}, `Baseline: his xG padded with ${kg === 1 ? 'one 90' : `${kg} 90s`} at that average: (${f(g.ownXg)} × ${f(g.n90, 1)} + ${f(g.prior)} × ${kg}) ÷ (${f(g.n90, 1)} + ${kg}) = `, el('b', { textContent: f(g.shrunk) }), '.'),
      model(g, steps.gf, 'non-penalty goals', p.position),
      el('li', {}, `His team's expected goals in this match against the sum of its players' figures: × ${f(g.ts, 2)} = `, el('b', { textContent: f(g.final) }), ' non-penalty goals over 90.')));

    out.push(el('h4', { textContent: 'Predicted fantasy assists' }), el('ol', {},
      el('li', { textContent: `His own xA per 90: ${f(a.ownXa)}, over ${f(a.n90, 1)} weighted 90s. His real fantasy assists per 90 over the same matches: ${f(a.ownA)}.` }),
      el('li', { textContent: `The average xA per 90 of players in his role: ${f(a.prior)}.` }),
      el('li', {}, `Baseline: his xA padded with ${ka} 90s at that average: (${f(a.ownXa)} × ${f(a.n90, 1)} + ${f(a.prior)} × ${ka}) ÷ (${f(a.n90, 1)} + ${ka}) = `, el('b', { textContent: f(a.shrunk) }), '.'),
      model(a, steps.af, 'fantasy assists', p.position),
      el('li', {}, `His team's expected goals in this match against the sum of its players' figures: × ${f(a.ts, 2)} = `, el('b', { textContent: f(a.final) }), ' fantasy assists over 90.')));

    if (dc) {
      const opp = Math.pow(dc.opp, dc.pow);
      out.push(el('h4', { textContent: 'Predicted DefCon actions' }), el('ol', {},
        el('li', { textContent: `His own DefCon actions per 90: ${f(dc.own, 2)}, over ${f(dc.n, 1)} weighted matches.` }),
        el('li', { textContent: `The average of ${ROLE[dc.role] || mixText(dc.role) || dc.role}: ${f(dc.avg, 2)} per 90.` }),
        el('li', {}, `Baseline: padded with ${dc.k} match at that average: (${f(dc.own, 2)} × ${f(dc.n, 1)} + ${f(dc.avg, 2)} × ${dc.k}) ÷ (${f(dc.n, 1)} + ${dc.k}) = `, el('b', { textContent: f(dc.shrunk, 2) }), '.'),
        el('li', {}, `Opponent: teams make ${f(dc.opp, 2)} times the league's DefCon actions against them; to the power ${dc.pow}: × ${f(opp, 3)}. ${f(dc.shrunk, 2)} × ${f(opp, 3)} = `, el('b', { textContent: f(dc.final, 2) }), ' DefCon actions over 90.')));
    }
    out.push(el('p', { className: 'meta', textContent: 'All figures are over 90 minutes. The site then multiplies them by his expected minutes; penalty goals are added for penalty takers.' }));
    $('stepOut').replaceChildren(...out);
  }

  const label = (id) => `${steps.players[id].name} · ${steps.players[id].team} ${steps.players[id].position}`;
  const fold = (x) => x.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  function choose(id) {
    cur = id;
    $('stepPlayer').value = label(id);
    $('stepHits').replaceChildren();
    $('stepMatch').replaceChildren(...steps.players[cur].m.map((m, i) => el('option', { value: String(i), textContent: `GW${m.gw} v ${m.opp}` })));
    draw();
  }
  // typing a few letters lists the players that match (name or club); tap one to see his steps
  function pick() {
    const q = fold($('stepPlayer').value.trim());
    if (!q) { $('stepHits').replaceChildren(); return; }
    const ids = Object.keys(steps.players);
    const exact = ids.find((id) => fold(label(id)) === q) || ids.find((id) => fold(steps.players[id].name) === q);
    if (exact) { choose(exact); return; }
    const hits = ids.filter((id) => fold(steps.players[id].name).includes(q) || fold(steps.players[id].team) === q)
      .sort((x, y) => fold(steps.players[x].name).indexOf(q) - fold(steps.players[y].name).indexOf(q) || steps.players[x].name.localeCompare(steps.players[y].name))
      .slice(0, 12);
    if (hits.length === 1) { choose(hits[0]); return; }
    $('stepHits').replaceChildren(...(hits.length ? hits.map((id) => el('button', { type: 'button', className: 'toggle', textContent: label(id), onclick: () => choose(id) }))
      : [el('span', { className: 'meta', textContent: 'No player matches.' })]));
  }

  fetch('steps.json', { cache: 'no-cache' })
    .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then((json) => {
      steps = json;
      const ids = Object.keys(steps.players).sort((x, y) => steps.players[x].name.localeCompare(steps.players[y].name));
      $('stepPlayers').replaceChildren(...ids.map((id) => el('option', { value: label(id) })));
      $('stepPlayer').addEventListener('input', pick);
      $('stepPlayer').addEventListener('change', pick);
      $('stepMatch').addEventListener('change', draw);
    })
    .catch((e) => { $('stepOut').textContent = `Could not load the steps (${e.message}).`; });
})();
