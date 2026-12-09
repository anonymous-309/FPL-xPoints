// Team odds > Steps: how one team's expected goals and clean sheet chance for a match are worked out, step by step
// (team_steps.json, written with the site).
(function () {
  'use strict';
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const f2 = (x) => (x === null || x === undefined || Number.isNaN(x) ? '-' : Number(x).toFixed(2));
  const f3 = (x) => Number(x).toFixed(3);
  const pct = (x) => `${(x * 100).toFixed(1)}%`;
  let data = null;
  let pick = null;
  const card = (title, ...kids) => el('section', { className: 'acc-card' }, el('h3', { textContent: title }), ...kids);
  const p = (...kids) => el('p', {}, ...kids);
  const b = (t) => el('b', { textContent: t });
  const row = (...cells) => el('tr', {}, ...cells.map((c, i) => el(i ? 'td' : 'th', { className: i ? 'num' : '', scope: i ? undefined : 'row', textContent: c })));
  const tbl = (head, rows) => el('div', { className: 'wrap' }, el('table', { className: 'acc-table' },
    el('thead', {}, el('tr', {}, ...head.map((h, i) => el('th', { scope: 'col', className: i ? 'num' : '', textContent: h })))), el('tbody', {}, ...rows)));

  // one rating (attack or defence) worked out: real matches + made-up matches -> against the league
  function rating(T, kind) {
    const att = kind === 'att';
    const x = { sum: att ? T.sumXg : T.sumXga, k: T.fakeX, lg: T.leagueXg, out: att ? T.att : T.def };
    const g = { sum: att ? T.sumGf : T.sumGa, k: T.fakeG, lg: T.leagueGoals, out: att ? T.attG : T.defG };
    const belief = att ? T.beliefAtt : T.beliefDef;
    const realX = T.realWeight > 0 ? x.sum / T.realWeight : null;
    const realG = T.realWeight > 0 ? g.sum / T.realWeight : null;
    const line = (lab, s, real, k, lg, out) => row(lab, f2(T.realWeight), f2(real), f2(real !== null ? real / lg : null), f2(k), f2(belief), f2(lg), f2(out));
    return tbl(['', 'Real matches (weighted)', `Real ${att ? 'scored' : 'conceded'} a match`, 'Real vs league', 'Made-up matches', 'Made-up level', 'League a match', 'Rating'],
      [line(att ? 'xG' : 'xG against', x.sum, realX, x.k, x.lg, x.out), line(att ? 'Goals' : 'Goals against', g.sum, realG, g.k, g.lg, g.out)]);
  }

  function render(box, gw) {
    if (!data) {
      box.replaceChildren(el('p', { className: 'meta', textContent: 'Loading' }));
      fetch('team_steps.json', { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then((d) => { data = d; render(box, gw); })
        .catch((e) => box.replaceChildren(el('p', { className: 'error', textContent: `Could not load the steps (${e.message}).` })));
      return;
    }
    const ms = data.matches.filter((m) => String(m.gw) === String(gw));
    const teams = [...new Set(ms.map((m) => m.team))].sort();
    if (!teams.length) { box.replaceChildren(el('p', { className: 'meta', textContent: `No matches in GW${gw}.` })); return; }
    if (!teams.includes(pick)) pick = teams.includes('Hull City') ? 'Hull City' : teams[0];
    const sel = el('select', { onchange: (e) => { pick = e.target.value; render(box, gw); } }, ...teams.map((t) => el('option', { value: t, textContent: t, selected: t === pick })));
    const w = data.mixGoals;
    const c = data.conc || {};
    const S = data.settings || {};
    const out = [el('label', { className: 'steps-pick' }, 'Team ', sel)];
    ms.filter((m) => m.team === pick).forEach((m) => {
      const T = data.teams[m.team] || {};
      const O = data.teams[m.opp] || {};
      const back = data.matches.find((x) => x.gw === m.gw && x.team === m.opp && x.opp === m.team);
      const defMix = m.defG ** w * m.defX ** (1 - w);
      const attMix = m.oppAttG ** w * m.oppAttX ** (1 - w);
      const base = Math.exp(c.a || 0);
      const fd = defMix ** (c.def || 0);
      const fa = attMix ** (c.att || 0);
      const fh = Math.exp((c.home || 0) * (m.home ? 1 : 0));
      const lam = base * fd * fa * fh;
      const made = (X) => (X.promoted ? `promoted side: ${S.promotedK} made-up matches at ${f2(X.beliefAtt)} attack / ${f2(X.beliefDef)} defence, kept as its oldest matches and decayed like the real ones; the oldest goes every ${S.promotedKStep} real matches, none left after ${S.promotedK * S.promotedKStep} (now worth ${f2(X.fakeX)} matches)`
        : `made-up matches at the league average (1.00): ${S.kTeam} for xG, ${S.kTeamGoals} for goals`);
      out.push(el('h2', { textContent: `GW${m.gw}: ${m.team} v ${m.opp} (${m.home ? 'home' : 'away'})` }),
        card(`Step 1. ${m.team}'s defence`,
          p(`Its latest matches (half-life ${S.halfLife}: each match back counts ${f3(0.5 ** (1 / S.halfLife))} times the one after), ${made(T)}. `,
            T.adjusted ? `It has played ${Math.round(T.played)} of its first ${S.adjustUntil} this season, so this season's matches are first put level for the opponents and home or away.` : '',
            ' Rating = (real total + made-up matches x level x league) / (real matches + made-up matches) / league. 1.00 = league average; above 1 concedes more.'),
          rating(T, 'def')),
        card(`Step 2. ${m.opp}'s attack`, p(`The same way, ${made(O)}. Above 1 scores more than average.`), rating(O, 'att')),
        card('Step 3. Goals and xG mixed',
          p(b(`${Math.round(w * 100)}% real goals, ${Math.round((1 - w) * 100)}% xG`), ' (multiplied, as the model works in logs):'),
          tbl(['', 'xG rating', 'Goals rating', 'Mixed'], [
            row(`${m.team} defence`, f2(m.defX), f2(m.defG), f3(defMix)),
            row(`${m.opp} attack`, f2(m.oppAttX), f2(m.oppAttG), f3(attMix))])),
        card('Step 4. Goals conceded and clean sheet',
          p('A Poisson model fitted on past matches turns the two ratings and home or away into expected goals against:'),
          tbl(['Part', 'Value', 'Weight', 'Factor'], [
            row('Base (an average side against an average attack, away)', '', '', f3(base)),
            row(`${m.team} defence`, f3(defMix), f2(c.def), f3(fd)),
            row(`${m.opp} attack`, f3(attMix), f2(c.att), f3(fa)),
            row(m.home ? 'At home' : 'Away', m.home ? '1' : '0', f2(c.home), f3(fh)),
            row('Expected goals against (base x factors)', '', '', f3(lam))]),
          p(`${m.team} is expected to concede `, b(f2(m.conc)), ` and score `, b(back ? f2(back.conc) : '-'), ' (what the same steps give '
            , `${m.opp} conceding). Clean sheet = e^(-${f2(m.conc)}) = `, b(pct(m.cs)), '.'),
          Math.abs(lam - m.conc) > 0.03 ? el('p', { className: 'meta', textContent: `Step 4 gives ${f2(lam)}; the site's figure ${f2(m.conc)} also has its later adjustments (the model's other inputs).` }) : null));
    });
    box.replaceChildren(...out);
  }
  window.TeamSteps = { render };
})();
