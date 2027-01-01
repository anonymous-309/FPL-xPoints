// How it works: one player's predicted NP goals, FPL assists and DefCon actions over 90, step by step (steps.json).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const f = (x, d = 3) => (x == null || !isFinite(x) ? '–' : Number(x).toFixed(d));
  const FEAT = {
    blend_g50: 'his baseline (step 3) with his finishing (goals against his xG)',
    form_xg: 'recent form: his xG in the latest matches against his usual',
    l_xa: 'his baseline (step 3)',
    blend_a50: 'his baseline (step 3) times his Real assists against his xA',
    form_xa: 'recent form: his xA in the latest matches against his usual',
    creat: 'his Real assists against his xA',
    l_team_att: "his team's attack (xG per match against the league)",
    gap_team_att: "his team's goals against its xG",
    l_opp_def: "the opponent's defence (goals and xG it lets in against the league: 30% real goals, 70% xG)",
    gap_opp_def: "the opponent's goals let in against its xG let in",
    was_home: 'home or away',
    is_DEF: 'defender', is_MID: 'midfielder', is_FWD: 'forward',
  };
  const ROLE = { CB: 'centre-backs', FB: 'full-backs and wing-backs', DEF: 'defenders', CM: 'central midfielders', OM: 'other midfielders (wide, attacking)', MID: 'midfielders', FWD: 'forwards', DM: 'holding and central midfielders', AM: 'attacking midfielders and wingers', GK: 'goalkeepers' };
  const ROLE6 = { GK: 'goalkeeper', CB: 'centre-back', FB: 'full-back / wing-back', DM: 'holding / central midfielder', AM: 'attacking midfielder / winger', FWD: 'forward' };
  const mixText = (m) => (m ? m.split(' ').reduce((a, x, i, arr) => (i % 2 ? a : a.concat(`${arr[i + 1]} ${ROLE6[x] || x}`)), []).join(', ') : '');

  let steps = null, cur = null;

  // One input's line: how its factor comes out of his value, the average in the model's training data and the weight
  function inputText(c, val, fac, prm, x, isGoals) {
    const [mu, sd, coef] = prm || [0, 1, 0];
    const w = coef / sd;  // weight per unit of the input's own scale (for log inputs: the power on the ratio)
    const R = Math.exp(val), Ra = Math.exp(mu), rel = Math.exp(val - mu);
    const pw = `${f(rel, 3)} to the power ${f(w, 2)} (the weight the model learnt for this input) = ×${f(fac, 2)}`;
    const ratio = (his, avg, what) => `${what}: ${his} for him; ${avg} for the average player in the model's data. ${his} ÷ ${avg} = ${f(rel, 3)}. `;
    switch (c) {
      case 'l_xa': case 'l_xg':
        return `His baseline. ` + ratio(f(R), f(Ra), 'Baseline (step 3), per 90') + pw + `. With this weight a baseline twice as high gives ${f(Math.pow(2, w), 2)} times the prediction.`;
      case 'blend_g50': case 'blend_a50':
        return `His baseline with ${c === 'blend_a50' ? 'Real assists' : 'finishing'} (step 4). ` + ratio(f(R), f(Ra), 'Per 90') + pw + `. With this weight a figure twice as high gives ${f(Math.pow(2, w), 2)} times the prediction.`;
      case 'form_xa': case 'form_xg':
        return `Recent form. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, `${c === 'form_xa' ? 'xA' : 'xG'} per 90 in the latest matches against the usual`) + pw + '.';
      case 'creat_r':
        return `His Real assists against his xA. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, `Real assists against xA (both padded with ${steps.ka} 90s at his role's xA)`) + pw + '.';
      case 'creat':
        return `His FPL assists against his xA. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, 'FPL assists against xA (both padded)') + pw + '.';
      case 'l_team_att':
        return `His team's attack. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, "Team's xG per match against the league") + pw + '.';
      case 'gap_team_att':
        return `His team's goals against its xG. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, "Team's goals against its xG rating") + pw + '.';
      case 'l_opp_def':
        return `The opponent's defence. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, "Opponent's goals let in per match against the league: 30% real goals, 35% xG, 35% non-penalty xG, mixed on the log scale") + pw + '.';
      case 'gap_opp_def':
        return `The opponent's goals let in against its xG let in. ` + ratio(`${f(R, 2)}×`, `${f(Ra, 2)}×`, "Opponent's goals let in against its xG rating") + pw + '.';
      case 'was_home':
        return `${val >= 0.5 ? 'Playing at home' : 'Playing away'}. The model learnt that a home match gives ${f(Math.exp(w), 2)} times an away match. The average player in its data plays ${f(mu * 100, 0)}% of matches at home, so ${val >= 0.5 ? 'home' : 'away'} against that average: e^(${f(w, 3)} × (${val >= 0.5 ? 1 : 0} − ${f(mu, 3)})) = ×${f(fac, 2)}.`;
      default:
        return `${c}: ×${f(fac, 2)}.`;
    }
  }

  // The model as two steps: (1) his baseline against the average player, damped by the learnt weight, with the
  // position correction that puts each position back on its own average; (2) this match: team, opponent, home or away.
  function model(x, names, prms, what, pos, pm) {
    let posFac = 1, base = null;
    const match = [];
    const bName = names.find((n) => /^(l_xa|l_xg|blend_)/.test(n));
    const bw = bName && prms[bName] ? prms[bName][2] / prms[bName][1] : 1;
    x.f.forEach(([val, fac], i) => {
      if (fac == null) return;
      const n = names[i];
      if (/^is_/.test(n)) { posFac *= fac; return; }
      if (n === bName) { base = { fac, val, mu: (prms[n] || [0])[0] }; return; }
      match.push({ fac, text: inputText(n, val, fac, prms[n], x) });
    });
    const sub = x.start * (base ? base.fac : 1) * posFac;
    const m = pm && base ? pm[pos] : undefined;
    let step1;
    if (base && m !== undefined && m !== null) {
      // the same figure written against his position: a MID with a MID's average baseline, then his baseline against that
      const posStart = x.start * posFac * Math.exp(bw * (m - base.mu));
      const rel = Math.exp(base.val - m), facP = Math.exp(bw * (base.val - m));
      step1 = el('li', {},
        el('b', { textContent: `Against the average ${pos}, damped. ` }),
        el('ul', {},
          el('li', { textContent: `The average ${pos} (a ${pos} with a ${pos}'s average baseline, ${f(Math.exp(m))}) in the data the model learnt from (all matches of the past seasons): ${f(posStart)} ${what} over 90.` }),
          el('li', { textContent: `His baseline ${bName === 'blend_g50' ? 'with finishing (step 4)' : bName === 'blend_a50' ? 'with Real assists (step 4)' : '(step 3)'}: ${f(Math.exp(base.val))} against that ${f(Math.exp(m))}, ${f(rel, 3)} times as much. The model does not take that in full: it takes it to the power ${f(bw, 2)} (learnt from past seasons: players far above or below their position's average move part of the way back towards it in the next matches), so ${f(rel, 3)}^${f(bw, 2)} = ×${f(facP, 2)}. A baseline twice as high gives ${f(Math.pow(2, bw), 2)} times the prediction, not 2.` })),
        el('p', {}, `${f(posStart)} × ${f(facP, 2)} = `, el('b', { textContent: f(sub) }), ` ${what} over 90 against an average match.`),
        el('p', { className: 'meta', textContent: `(How the model writes it: the average player of all positions ${f(x.start)} × his baseline against theirs, ${f(Math.exp(base.val - base.mu), 2)}^${f(bw, 2)} = ×${f(base.fac, 2)}, × a ${pos} correction ×${f(posFac, 2)}; the same ${f(sub)}.)` }));
    } else {
      step1 = el('li', {},
      el('b', { textContent: 'Against the average player, damped. ' }),
      `The model starts from the average player in the data it learnt from (all matches of the past seasons): ${f(x.start)} ${what} over 90.`,
      el('ul', {},
        base ? el('li', { textContent: `His baseline ${bName === 'blend_g50' ? 'with finishing (step 4)' : bName === 'blend_a50' ? 'with Real assists (step 4)' : '(step 3)'}: ${f(Math.exp(base.val))} against the average player's ${f(Math.exp(base.mu))}, ${f(Math.exp(base.val - base.mu), 3)} times as much. The model does not take that in full: it takes it to the power ${f(bw, 2)}, so ×${f(base.fac, 2)}. A baseline twice as high gives ${f(Math.pow(2, bw), 2)} times the prediction, not 2.` }) : null,
        el('li', { textContent: `His FPL position (${pos}): a correction that puts each position back on its own average. For a ${pos}: ×${f(posFac, 2)}.` })),
      el('p', {}, `${f(x.start)} × ${base ? f(base.fac, 2) + ' × ' : ''}${f(posFac, 2)} = `, el('b', { textContent: f(sub) }), ` ${what} over 90 against an average match.`));
    }
    const step2 = el('li', {},
      el('b', { textContent: 'This match. ' }), 'Each input: (his figure ÷ the average player\'s) to the power of the weight the model learnt for it; ×1.00 = no change.',
      el('ul', {}, ...match.map((l) => el('li', { textContent: l.text }))),
      el('p', {}, `${f(sub)} × ${match.map((l) => f(l.fac, 2)).join(' × ') || '1'} = `, el('b', { textContent: f(x.glm) }), ` ${what} over 90.`));
    return [step1, step2];
  }

  function draw() {
    const p = steps && steps.players[cur];
    const m = p && p.m[Number($('stepMatch').value) || 0];
    if (!m) { $('stepOut').replaceChildren(); return; }
    const g = m.g, a = m.a, dc = m.dc, fill = steps.fill || 0;
    // made-up 90s: the usual number, or more for a player new to the league (padded up to `fill` 90s)
    const kOf = (k, n) => Math.round(Math.max(k, fill - (n || 0)) * 10) / 10;
    const kg = kOf(steps.kg, g && g.n90), ka = kOf(steps.ka, a && a.n90);
    const out = [el('h3', { textContent: `${p.name} (${p.team} ${p.position}), GW${m.gw} v ${m.opp}` })];

    const fin = g.fin || [], kf = steps.kFin || 15;
    const fg = fin.length ? (fin[0] + kf) / (fin[1] + kf) : null, fo = fin.length ? (fin[2] + kf) / (fin[3] + kf) : null;
    const [wG, wO] = steps.finG || [0.5, 0.25];
    const gFin = fg != null ? g.shrunk * Math.pow(fg, wG) * (wO ? Math.pow(fo, wO) : 1) : null;
    const pw = (x, w) => `${f(x, 3)}${w === 1 ? '' : '^' + w}`;
    out.push(el('h4', { textContent: 'Predicted NP goals' }),
      el('p', { className: 'meta', textContent: 'A. His baseline (steps 1–4); B. the model: against the average player of his position, damped (step 5), then this match (step 6). Over 90 minutes; penalties come apart.' }),
      el('h5', { textContent: 'A. His baseline' }), el('ol', {},
      el('li', { textContent: `His own non-penalty xG per 90: ${f(g.ownXg)}, over ${f(g.n90, 1)} weighted 90s (his latest ${steps.hist || 76} matches; a match counts half as much ${steps.hl || 24} gameweeks later). His real non-penalty goals per 90 over the same matches: ${f(g.ownG)}.${(g.mv || 0) >= 0.01 ? ` Matches for another club count as 10 minutes each (a ninth): before that, ${Math.round(g.mv * 100)}% of his record was there.` : ''}` }),
      g.chainN != null ? el('li', { textContent: `Then ${p.team}'s latest ${steps.chainClub || 38} matches in his roles${m.role6 ? ` (${mixText(m.role6)})` : ''} (every ${p.team} player who started there), then ${steps.chainLeague || 38} matches at the league's average for those roles, each counted as ${steps.chainMin || 10} minutes, placed after his own matches and weighted the same way: together ${f(g.chainN, 2)} 90s with ${f(g.chainX, 3)} npxG.` }) : el('li', { textContent: g.clubRole
        ? `${p.team}'s own non-penalty xG per 90 in his roles${m.role6 ? ` (${mixText(m.role6)}, from his latest 5 starts)` : ''}: every ${p.team} player who started there, the club's latest ${steps.clubRoleN || 76} gameweeks, padded with ${steps.clubRoleK || 10} 90s at the league's average for the role: ${f(g.prior)}.`
        : `The average non-penalty xG per 90 of his roles${m.role6 ? ` (${mixText(m.role6)}, from his latest 5 starts)` : ''}` + (g.club != null && g.club !== 1
        ? `: ${f(g.prior / g.club)} × his club's factor ${f(g.club, 2)} (xG per 90 of every ${p.team} ${p.position} in our data, all seasons, against the league's; padded with ${steps.kClub || 20} 90s at the league's) = ${f(g.prior)}.`
        : `: ${f(g.prior)}.`) }),
      g.chainN != null ? el('li', {}, `Baseline: (his npxG ${f(g.ownXg * g.n90, 2)} + ${f(g.chainX, 3)}) ÷ (his 90s ${f(g.n90, 1)} + ${f(g.chainN, 2)}) = `, el('b', { textContent: f(g.shrunk) }), '.') : el('li', {}, `Padded with ${kg === 1 ? 'one 90' : `${kg} 90s`} at that average${kg > steps.kg ? ' (new to the league: padded up to ' + fill + ' 90s)' : ''}: (${f(g.ownXg)} × ${f(g.n90, 1)} + ${f(g.prior)} × ${kg}) ÷ (${f(g.n90, 1)} + ${kg}) = `, el('b', { textContent: f(g.shrunk) }), '.'),
      fin.length ? el('li', {}, `His finishing, each side padded with ${kf} xG so a few lucky or unlucky shots move it little: goals against xG (${f(fin[0], 2)} + ${kf}) ÷ (${f(fin[1], 2)} + ${kf}) = ${f(fg, 3)}${wO ? `; xG on target against xG (${f(fin[2], 2)} + ${kf}) ÷ (${f(fin[3], 2)} + ${kf}) = ${f(fo, 3)}` : ''}. ${f(g.shrunk)} × ${pw(fg, wG)}${wO ? ' × ' + pw(fo, wO) : ''} = `, el('b', { textContent: f(gFin) }), '.') : null),
      el('h5', { textContent: 'B. The model' }), el('ol', { start: 5 },
      ...model(g, steps.gf, steps.gm || {}, 'non-penalty goals', p.position, steps.gpm),
      (Math.abs((g.ts ?? 1) - 1) < 1e-6 ? null : el('li', {}, `His team's expected goals in this match against the sum of its players' figures: × ${f(g.ts, 2)} = `, el('b', { textContent: f(g.final) }), ' non-penalty goals over 90.'))));

    if (m.r) {
      // two parts: Real (Opta) assists from their own model, and Fantasy assists (deflected passes, earned penalties, shots)
      const r = m.r, fa = r.fa || {}, [sp, se, ss] = steps.faShares || [0.11, 0.071, 0.079], mix = steps.faMix ?? 0.5;
      const pos = p.position;
      const part = (rate, his, lg, rel, label, what) => el('li', { textContent: `${label}: ${pos}s got ${f(rate, 4)} per 90 last season; × (${f(mix, 2)} + ${f(1 - mix, 2)} × ${what} ${f(his, 3)} ÷ the ${pos} average ${f(lg, 3)}) = ${f(rate * rel, 4)}. ${f(mix * 100, 0)}% of it is the same for every ${pos}, ${f((1 - mix) * 100, 0)}% follows ${what}.` });
      const faSum = fa.fa_pass * fa.fa_rpass + fa.fa_pen * fa.fa_rpen + fa.fa_shot * fa.fa_rshot;
      // Real assists built like goals: his xA baseline x (Real assists against xA, each side padded with kf xA)^0.5
      const rFin = r.fin && r.fin[0] != null && r.fin[1] != null ? r.fin : null;
      const rW = r.finW != null ? r.finW : 0.5;
      const ra = rFin ? (rFin[0] + kf) / (rFin[1] + kf) : null, aFin = rFin ? a.shrunk * Math.pow(ra, rW) : null;
      out.push(el('h4', { textContent: 'Predicted FPL assists' }),
        el('p', { textContent: 'FPL assists = Real assists (Opta: the last pass before a goal) + Fantasy assists (the other assists FPL gives: a deflected pass or cross, an earned penalty, a shot saved, blocked or turned into an own goal and scored on the rebound).' }),
        el('h5', { textContent: 'Part 1: Real assists' }),
        el('p', { className: 'meta', textContent: rFin ? 'A. His baseline (steps 1–4); B. the model: against the average player of his position, damped (step 5), then this match (step 6). Over 90 minutes.' : 'A. His baseline (steps 1–3); B. the model: against the average player of his position, damped (step 4), then this match (step 5).' }),
        rFin ? el('h5', { textContent: 'A. His baseline' }) : null, el('ol', {},
          el('li', { textContent: `His own xA per 90: ${f(a.ownXa)}, over ${f(a.n90, 1)} weighted 90s (his latest ${steps.hist || 76} matches; a match counts half as much ${steps.hl || 24} gameweeks later). His Real assists per 90 over the same matches: ${f(r.ownRa)} (FPL assists: ${f(a.ownA)}).${(a.mv || 0) >= 0.01 ? ` Matches for another club count as 10 minutes each (a ninth): before that, ${Math.round(a.mv * 100)}% of his record was there.` : ''}` }),
          a.chainN != null ? el('li', { textContent: `Then ${p.team}'s latest ${steps.chainClub || 38} matches in his roles${m.role6 ? ` (${mixText(m.role6)})` : ''} (every ${p.team} player who started there), then ${steps.chainLeague || 38} matches at the league's average for those roles, each counted as ${steps.chainMin || 10} minutes, placed after his own matches and weighted the same way: together ${f(a.chainN, 2)} 90s with ${f(a.chainX, 3)} xA.` }) : el('li', { textContent: a.clubRole
            ? `${p.team}'s own xA per 90 in his roles${m.role6 ? ` (${mixText(m.role6)})` : ''}: the club's latest ${steps.clubRoleN || 76} gameweeks, padded with ${steps.clubRoleK || 10} 90s at the league's average for the role: ${f(a.prior)}.`
            : `The average xA per 90 of his roles${m.role6 ? ` (${mixText(m.role6)})` : ''}` + (a.club != null && a.club !== 1
            ? `: ${f(a.prior / a.club)} × his club's factor ${f(a.club, 2)} (xA per 90 of every ${p.team} ${p.position}, against the league's) = ${f(a.prior)}.`
            : `: ${f(a.prior)}.`) }),
          a.chainN != null ? el('li', {}, `Baseline: (his xA ${f(a.ownXa * a.n90, 2)} + ${f(a.chainX, 3)}) ÷ (his 90s ${f(a.n90, 1)} + ${f(a.chainN, 2)}) = `, el('b', { textContent: f(a.shrunk) }), '.') : el('li', {}, `Baseline: his xA padded with ${ka} 90s at that average${ka > steps.ka ? ' (new to the league: padded up to ' + fill + ' 90s)' : ''}: (${f(a.ownXa)} × ${f(a.n90, 1)} + ${f(a.prior)} × ${ka}) ÷ (${f(a.n90, 1)} + ${ka}) = `, el('b', { textContent: f(a.shrunk) }), '.'),
          rFin ? el('li', {}, `His Real assists against his xA, each side padded with ${kf} xA so a few lucky or unlucky passes move it little: (${f(rFin[0], 2)} + ${kf}) ÷ (${f(rFin[1], 2)} + ${kf}) = ${f(ra, 3)}. ${f(a.shrunk)} × ${f(ra, 3)}${rW === 1 ? '' : '^' + rW} = `, el('b', { textContent: f(aFin) }), '.') : null),
        rFin ? el('h5', { textContent: 'B. The model' }) : null, el('ol', { start: rFin ? 5 : 4 },
          ...model(r, steps.rf, steps.rm || {}, 'Real assists', p.position, steps.rpm),
          (Math.abs((a.ts ?? 1) - 1) < 1e-6 ? null : el('li', {}, `His team's expected goals in this match against the sum of its players' figures: × ${f(a.ts, 2)} = `, el('b', { textContent: f(r.final) }), ' Real assists over 90.'))),
        el('h5', { textContent: 'Part 2: Fantasy assists' }), el('ol', {},
          (() => {
            const b = (steps.faPos || {})[pos];
            if (!b) return el('li', { textContent: `Last season 27% of all FPL assists were Fantasy assists (not Real assists). Each kind is taken from his position (${pos}) and handed out by what goes with it.` });
            const fsum = b.pass + b.pen + b.shot;
            return el('li', {}, `Baseline for a ${pos}, per 90 last season: FPL assists ${f(b.all, 4)} = Real assists ${f(b.real, 4)} + Fantasy assists ${f(b.all - b.real, 4)} (${f((b.all - b.real) / b.all * 100, 0)}%). The Fantasy assists by kind: deflected pass or cross ${f(b.pass, 4)}, earned penalty ${f(b.pen, 4)}, shot ${f(b.shot, 4)} (together ${f(fsum, 4)}; the rest, about ${f(b.all - b.real - fsum, 4)}, were won free kicks and the like). Each kind is handed out by what goes with it:`);
          })(),
          part(fa.fa_pass, fa.fa_xa, fa.fa_xalg, fa.fa_rpass, 'Deflected pass or cross', 'his xA per 90'),
          part(fa.fa_pen, fa.fa_box, fa.fa_boxlg, fa.fa_rpen, 'Earned penalty', 'his touches in the opposition box per 90'),
          part(fa.fa_shot, fa.fa_unc, fa.fa_unclg, fa.fa_rshot, 'Shot saved, blocked or turned into an own goal, then scored', 'his xG per 90 (baseline)'),
          el('li', {}, `Together ${f(faSum, 4)}; × ${f(fa.fa_ctx, 2)} for the match (his team's attack, the opponent's defence, home or away)${Math.abs((a.ts ?? 1) - 1) < 1e-6 ? '' : ` × ${f(a.ts, 2)} for his team's expected goals`} = `, el('b', { textContent: f(r.faFinal) }), ' Fantasy assists over 90.')),
        el('h5', { textContent: 'Total' }), el('p', {}, `FPL assists over 90: Real ${f(r.final)} + Fantasy ${f(r.faFinal)} = `, el('b', { textContent: f(a.final) }), '.'));
    } else {
  out.push(el('h4', { textContent: 'Predicted FPL assists' }), el('ol', {},
        el('li', { textContent: `His own xA per 90: ${f(a.ownXa)}, over ${f(a.n90, 1)} weighted 90s. His FPL assists per 90 over the same matches: ${f(a.ownA)}.` }),
        a.chainN != null ? el('li', { textContent: `Then ${p.team}'s latest ${steps.chainClub || 38} matches in his roles${m.role6 ? ` (${mixText(m.role6)})` : ''} (every ${p.team} player who started there), then ${steps.chainLeague || 38} matches at the league's average for those roles, each counted as ${steps.chainMin || 10} minutes, placed after his own matches and weighted the same way: together ${f(a.chainN, 2)} 90s with ${f(a.chainX, 3)} xA.` }) : el('li', { textContent: `The average xA per 90 of players in his role: ${f(a.prior)}.` }),
        a.chainN != null ? el('li', {}, `Baseline: (his xA ${f(a.ownXa * a.n90, 2)} + ${f(a.chainX, 3)}) ÷ (his 90s ${f(a.n90, 1)} + ${f(a.chainN, 2)}) = `, el('b', { textContent: f(a.shrunk) }), '.') : el('li', {}, `Baseline: his xA padded with ${ka} 90s at that average: (${f(a.ownXa)} × ${f(a.n90, 1)} + ${f(a.prior)} × ${ka}) ÷ (${f(a.n90, 1)} + ${ka}) = `, el('b', { textContent: f(a.shrunk) }), '.'),
        ...model(a, steps.af, steps.am || {}, 'FPL assists', p.position),
        (Math.abs((a.ts ?? 1) - 1) < 1e-6 ? null : el('li', {}, `His team's expected goals in this match against the sum of its players' figures: × ${f(a.ts, 2)} = `, el('b', { textContent: f(a.final) }), ' FPL assists over 90.'))));

    }

    if (dc) {
      const opp = Math.pow(dc.opp, dc.pow);
      out.push(el('h4', { textContent: 'Predicted DefCon actions' }), el('ol', {},
        el('li', { textContent: `His own DefCon actions per 90: ${f(dc.own, 2)}, over ${f(dc.n, 1)} weighted matches.` }),
        dc.cn != null ? null : el('li', { textContent: `The average of ${ROLE[dc.role] || mixText(dc.role) || dc.role}: ${f(dc.avg, 2)} per 90.` }),
        dc.cn != null
          ? el('li', {}, `Then his club's latest 38 matches in his roles and 38 at the league's average for them, each counted as 10 minutes, after his own matches and weighted the same way: together ${f(dc.cn, 2)} 90s with ${f(dc.cs, 2)} DefCon actions. Baseline: (${f(dc.own, 2)} × ${f(dc.n, 1)} + ${f(dc.cs, 2)}) ÷ (${f(dc.n, 1)} + ${f(dc.cn, 2)}) = `, el('b', { textContent: f(dc.shrunk, 2) }), '.')
          : el('li', {}, `Baseline: padded with ${dc.k} match at that average: (${f(dc.own, 2)} × ${f(dc.n, 1)} + ${f(dc.avg, 2)} × ${dc.k}) ÷ (${f(dc.n, 1)} + ${dc.k}) = `, el('b', { textContent: f(dc.shrunk, 2) }), '.'),
        el('li', {}, `Opponent: teams make ${f(dc.opp, 2)} times the league's DefCon actions against them; to the power ${dc.pow}: × ${f(opp, 3)}. ${f(dc.shrunk, 2)} × ${f(opp, 3)} = `, el('b', { textContent: f(dc.final, 2) }), ' DefCon actions over 90.')));
    }
    out.push(el('p', { className: 'meta', textContent: 'All figures are over 90 minutes. For a match the site multiplies them by his expected minutes ÷ 90; penalty goals are added for penalty takers (Predicted pen goals); the chance of 1+ is 1 − e^(−expected number).' }));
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
