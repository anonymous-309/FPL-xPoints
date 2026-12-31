// Minutes shared by the xPoints and Minutes pages: the model's minutes per match, the viewer's own edits
// (saved in this browser), and the points rescaled to those minutes.
window.XMin = (function () {
  'use strict';
  const STORE = 'xmin-overrides';
  const GOAL_PTS = { GK: 10, DEF: 6, MID: 5, FWD: 4 };
  const CS_PTS = { GK: 4, DEF: 4, MID: 1, FWD: 0 };
  let dcSize = null;  // DefCon: spread of the count of defensive actions (negative binomial size, same as the model)
  const DC_THR = { DEF: 10, MID: 12, FWD: 12 };
  // chance of thr or more actions when mu are expected (negative binomial, size r)
  function nbAtLeast(thr, mu, r) {
    if (mu <= 0) return 0;
    let pmf = r ? Math.pow(r / (r + mu), r) : Math.exp(-mu), cdf = 0;  // r 0: Poisson
    for (let k = 0; k < thr; k++) { cdf += pmf; pmf *= r ? (k + r) / (k + 1) * mu / (r + mu) : mu / (k + 1); }
    return Math.max(0, 1 - cdf);
  }
  const PEN_TAKE_ON_PITCH = 1;  // same as the model: the listed taker takes them while he is on the pitch
  let takers = {};  // team -> players with an FPL penalty order, first taker first
  let fkTakers = {};  // team -> players on FPL's free kick or corner list
  const PARTS = ['goal', 'assist', 'bonus', 'cs', 'conceded', 'saves', 'pensave', 'penmiss', 'own', 'defcon', 'cards'];

  function load() { try { return JSON.parse(localStorage.getItem(STORE)) || {}; } catch (e) { return {}; } }
  function save(overrides) { try { localStorage.setItem(STORE, JSON.stringify(overrides)); } catch (e) { /* edits still work for this visit */ } }
  // Empty text clears an edit (null); anything that is not a number is ignored (undefined).
  function parse(text) {
    if (String(text).trim() === '') return null;
    const n = Number(text);
    return Number.isFinite(n) ? Math.round(Math.max(0, Math.min(90, n))) : undefined;
  }
  function tidy(overrides, id) {
    const o = overrides[id];
    if (o && o.gw && !Object.keys(o.gw).length) delete o.gw;
    if (o) delete o.all;  // the old "every gameweek" edit (Adjust min) is gone
    if (o && !o.gw) delete overrides[id];
  }

  // Model minutes per match in gameweek g, and the share of his usual minutes the injury and ban logic leaves him.
  function model(p, g) {
    const d = p.byGw[g];
    const n = d.opp.length;
    const mins = d.mins && d.mins.length === n ? d.mins : Array(n).fill(d.xmin / n);
    const share = mins.map((m) => (p.minUsual > 0 ? Math.min(1, m / p.minUsual) : 1));
    return { mins, share };
  }

  // Later gameweeks are built up one at a time, as the model does: each gameweek's minutes join his matches as if
  // played, and his usual minutes are worked out again (weights 0.7 decay over 12: adding a match x to a
  // weighted average U of total weight T gives (x + 0.7 T U) / (1 + 0.7 T)). An edit of one gameweek so moves the
  // ones after it; the share of his usual minutes the injury and flag logic leaves him stays the model's.
  const ROLL_R = 0.7, ROLL_T = (1 - Math.pow(0.7, 12)) / (1 - 0.7);
  function rolled(o, p) {
    const out = {};
    let U = null, dirty = false;
    Object.keys(p.byGw).map(Number).sort((a, b) => a - b).forEach((g) => {
      const d = p.byGw[g], m = model(p, g), us = d.us && d.us.length === m.mins.length ? d.us : null;
      const edit = o.gw && o.gw[g] !== undefined ? o.gw[g] : undefined;
      const mins = m.mins.map((x, j) => {
        if (!dirty || U === null) U = us ? us[j] : p.minUsual;
        let v = x;
        if (edit !== undefined) v = edit;
        else if (dirty && us && us[j] > 0) v = Math.round(Math.min(90, U * x / us[j]));
        if (v >= 0.5) U = (v + ROLL_R * ROLL_T * U) / (1 + ROLL_R * ROLL_T);
        return v;
      });
      if (edit !== undefined) dirty = true;
      out[g] = { mins, moved: dirty && edit === undefined };
    });
    return out;
  }

  // Minutes per match for gameweek g: an edit of that gameweek, else the model's, built up again after an earlier edit.
  function minutes(overrides, p, g) {
    if (!p.byGw[g]) return null;
    const m = model(p, g);
    const o = overrides[p.id];
    if (o && o.gw && o.gw[g] !== undefined) return { mins: m.mins.map(() => o.gw[g]), source: 'gw' };
    if (o && o.gw && Object.keys(o.gw).some((k) => Number(k) < Number(g))) {
      const r = rolled(o, p)[g];
      if (r && r.moved && r.mins.some((x, j) => Math.abs(x - m.mins[j]) >= 0.5)) return { mins: r.mins, source: 'roll' };
    }
    return { mins: m.mins, source: 'model' };
  }

  // Call once with all players so penalty shares can follow edited minutes of the takers above.
  let patterns = {};  // team -> [{ ids, pats: [[weight, started flags]] }]: who started together in recent matches
  function setPlayers(players, pats, slope) {
    if (slope !== undefined) dcSize = slope;
    patterns = pats || {};
    takers = {};
    fkTakers = {};
    players.filter((p) => p.penOrder != null).forEach((p) => { (takers[p.team] = takers[p.team] || []).push(p); });
    players.filter((p) => p.fkOrder != null || p.cornerOrder != null).forEach((p) => { (fkTakers[p.team] = fkTakers[p.team] || []).push(p); });
    Object.values(takers).forEach((list) => list.sort((a, b) => a.penOrder - b.penOrder));
  }

  // Minutes of player t in the match of fixture fx (gameweek g), or null if not in it.
  function matchMins(overrides, t, g, fx) {
    const k = t.byGw[g] && t.byGw[g].fx ? t.byGw[g].fx.indexOf(fx) : -1;
    return k < 0 ? null : Math.min(90, minutes(overrides, t, g).mins[k]);
  }
  // How he is on the pitch (same as the model): the chance he starts, his minutes when he starts (from the kick-off)
  // and when he does not (at the end), and the chance he is there at all, his minutes over his usual ones.
  function pitch(overrides, t, g, fx) {
    const m = matchMins(overrides, t, g, fx);
    if (m === null) return null;
    if (minutes(overrides, t, g).source === 'gw') {
      // minutes set by the viewer are what happens: 60+ = he starts and plays them, 1-59 = he comes on for them
      const st = m >= 60 ? 1 : 0;
      return { id: t.id, start: st, ms: st ? m : 0, mb: st ? 0 : m, there: m > 0 ? 1 : 0, edited: true };
    }
    const u = t.pitch || { start: m >= 60 ? 1 : 0, ms: m, mb: 0 };
    const usual = t.minUsual || 0;
    const there = usual > 0 ? Math.min(1, m / usual) : 0;
    const q = usual > 0 && m > usual ? m / usual : 1;  // minutes set above his usual: longer on the pitch
    return { id: t.id, start: u.start, ms: Math.min(90, u.ms * q), mb: Math.min(90, u.mb * q), there };
  }
  const GRID = Array.from({ length: 90 }, (_, i) => i + 0.5);
  // Every case of who starts among the listed takers with its chance: each starts as often as his Start says; the
  // club's recent start patterns decide who starts together (fitted to those chances, as the model does).
  function startCases(starts, pats) {
    const k = starts.length;
    const cells = Array.from({ length: 1 << k }, (_, b) => starts.map((_, i) => (b >> i) & 1));
    const indep = cells.map((c) => c.reduce((a, f, i) => a * (f ? starts[i] : 1 - starts[i]), 1));
    if (!pats || !pats.length) return cells.map((c, n) => [indep[n], c]).filter(([w]) => w > 0);
    const seen = cells.map(() => 0);
    pats.forEach(([w, fl]) => { const n = fl.reduce((a, f, i) => a + (f ? 1 << i : 0), 0); seen[n] += w; });
    const ss = seen.reduce((a, v) => a + v, 0) || 1;
    let p = cells.map((_, n) => 0.9 * seen[n] / ss + 0.1 * indep[n] + 1e-9);
    const norm = () => { const t = p.reduce((a, v) => a + v, 0); p = p.map((v) => v / t); };
    norm();
    for (let it = 0; it < 60; it++) {
      starts.forEach((st, i) => {
        const m = p.reduce((a, v, n) => a + (cells[n][i] ? v : 0), 0);
        if (m > 0 && m < 1) p = p.map((v, n) => v * (cells[n][i] ? st / m : (1 - st) / (1 - m)));
        norm();
      });
    }
    return cells.map((c, n) => [p[n], c]).filter(([w]) => w > 1e-9);
  }
  // Share of the team's penalties each player takes while on the pitch, minute by minute (as the model does it):
  // the first listed taker on the pitch takes them, and when none is on, the free kick and corner takers on it.
  function shares(listed, fks, pats) {
    const k = listed.length;
    const onS = listed.map((x) => GRID.map((t) => (t < x.ms ? 1 : 0)));
    const onB = listed.map((x) => GRID.map((t) => (t >= 90 - x.mb ? 1 : 0)));
    const cases = startCases(listed.map((x) => x.start), pats);
    const took = Array(k).fill(0), onT = Array(k).fill(0), free = Array(k).fill(0), unc = Array(90).fill(0);
    cases.forEach(([w, fl]) => {
      for (let there = 0; there < 1 << k; there++) {
        const wt = w * listed.reduce((a, x, i) => a * ((there >> i) & 1 ? x.there : 1 - x.there), 1);
        if (wt <= 0) continue;
        const cov = Array(90).fill(0);
        for (let i = 0; i < k; i++) {
          const on = (there >> i) & 1 ? (fl[i] ? onS[i] : onB[i]) : null;
          let fr = 0, tk = 0, o = 0;
          for (let t = 0; t < 90; t++) { fr += 1 - cov[t]; if (on && on[t]) { o += 1; if (!cov[t]) { tk += 1; cov[t] = 1; } } }
          free[i] += wt * fr / 90; took[i] += wt * tk / 90; onT[i] += wt * o / 90;
        }
        for (let t = 0; t < 90; t++) unc[t] += wt * (1 - cov[t]);
      }
    });
    const out = {};
    listed.forEach((x, i) => { out[x.id] = PEN_TAKE_ON_PITCH * (onT[i] > 1e-9 ? took[i] / onT[i] : free[i]); });
    if (fks.length) {
      // while no listed taker is on: the free kick and corner takers, split by their minutes (starting or not)
      const left = unc.reduce((a, v) => a + v, 0) / 90;
      const mins = fks.reduce((a, x) => a + x.m, 0);
      fks.forEach((x) => { if (x.m > 0 && mins > 0) out[x.id] = Math.min(1, (out[x.id] || 0) + left / mins); });
    }
    return out;
  }

  // His share of the team's penalties while he is on the pitch in match j of gameweek g. Who starts with whom
  // matters: two takers who start together leave the next one the minutes after both have gone off; two who take
  // turns to start always leave one of them on.
  function penCond(overrides, p, g, j) {
    const d = p.byGw[g];
    if (!d || !d.fx) return 0;
    const fx = d.fx[j];
    // listed takers: Start above 50% -> on from the kick-off for his minutes, else on at the end for them
    const listed = (takers[p.team] || []).map((t) => {
      const x = pitch(overrides, t, g, fx);
      if (!x) return null;
      const len = Math.min(90, (t.minUsual || 0) * (t.minUsual > 0 ? Math.max(1, matchMins(overrides, t, g, fx) / t.minUsual) : 1));
      return { ...x, start: (x.edited || !t.pitch ? x.start : t.pitch.start) > 0.5 ? 1 : 0, ms: len, mb: len };
    }).filter(Boolean);
    const fks = (fkTakers[p.team] || []).filter((t) => t.penOrder == null).map((t) => { const m = matchMins(overrides, t, g, fx); return m ? { id: t.id, m: m / 90 } : null; }).filter(Boolean);
    if (!listed.some((x) => x.id === p.id) && !fks.some((x) => x.id === p.id)) return 0;
    return shares(listed, fks, null)[p.id] || 0;
  }

  // The chance he starts in gameweek g (at least one start in a double): his Start times the share of his usual
  // minutes he is expected to play.
  function startChanceAt(overrides, p, g, j) {
    const d = p.byGw[g];
    if (!d || !d.fx || (!p.pitch && !applied(overrides, p, g))) return null;
    const x = pitch(overrides, p, g, d.fx[j]);
    return x ? x.start * x.there : 0;
  }
  function startChance(overrides, p, g) {
    const d = p.byGw[g];
    if (!d || !d.fx || (!p.pitch && !applied(overrides, p, g))) return null;
    return 1 - d.fx.reduce((a, fx) => { const x = pitch(overrides, p, g, fx); return a * (1 - (x ? x.start * x.there : 0)); }, 1);
  }

  // Minutes set by the viewer count as what happens: Appearance 1+ and 60+ become 100% or 0% (per match in
  // match[j]); null when he uses the model's minutes.
  function applied(overrides, p, g) {
    const m = p.byGw[g] ? minutes(overrides, p, g) : null;
    if (!m || m.source === 'model' || m.source === 'roll') return null;
    const match = m.mins.map((x) => ({ pApp1: x > 0 ? 1 : 0, pApp60: x >= 60 ? 1 : 0, pFull: x >= 90 ? 1 : 0 }));
    const any = (k) => 1 - match.reduce((a, o) => a * (1 - o[k]), 1);
    return { pApp1: any('pApp1'), pApp60: any('pApp60'), pFull: any('pFull'), match };
  }
  // Gameweek figures (and one match of a double) with the viewer's minutes applied to the appearance chances.
  function withEdits(overrides, p, g, d, j) {
    const a = applied(overrides, p, g);
    if (!a) return d;
    const x = j == null ? a : a.match[j];
    return { ...d, pApp1: x.pApp1, pApp60: x.pApp60, pFull: x.pFull };
  }

  // Change in his full-90 goal, penalty miss and xG figures for match j when the penalty share moves.
  function penShift(overrides, p, g, j) {
    const d = p.byGw[g];
    if (!d.pc || !d.tp || p.penMiss == null) return { goal: 0, penmiss: 0, xg: 0 };
    const pens = (penCond(overrides, p, g, j) - d.pc[j]) * d.tp[j];
    return { goal: pens * (1 - p.penMiss) * GOAL_PTS[p.position], penmiss: -2 * pens * p.penMiss, xg: pens * (1 - p.penMiss) };
  }

  // Gameweek figures, rescaled when the viewer has set minutes. Appearance points follow FPL rules per match.
  // Penalties move to the next taker when a taker above him has fewer minutes (or back when more).
  function view(overrides, p, g) {
    const d = p.byGw[g];
    if (!d) return null;
    const m = minutes(overrides, p, g);
    const shifts = p.penOrder != null && d.fx ? d.fx.map((_, j) => penShift(overrides, p, g, j)) : [];
    const moved = shifts.some((s) => Math.abs(s.goal) > 0.005 || Math.abs(s.penmiss) > 0.005);
    if (m.source === 'roll') {
      // built up again after an earlier edit: the model's figures scaled to the new minutes
      const k = m.mins.reduce((a, b) => a + b, 0) / Math.max(1e-9, d.mins.reduce((a, b) => a + b, 0));
      const parts = {};
      Object.keys(d.parts).forEach((x) => { parts[x] = d.parts[x] * k; });
      return { ...d, parts, xpts: Object.values(parts).reduce((a, b) => a + b, 0), xmin: d.xmin * k, mins: m.mins, xg: d.xg * k, xa: d.xa * k, edited: 'roll' };
    }
    if (m.source === 'model' && !moved) return d;
    if (m.source === 'model') {
      // only the penalty share changed: add it per match at his model minutes
      const parts = { ...d.parts };
      let xg = d.xg;
      shifts.forEach((s, j) => { const w = m.mins[j] / 90; parts.goal += s.goal * w; parts.penmiss += s.penmiss * w; xg += s.xg * w; });
      return { ...d, parts, xg, xpts: Object.values(parts).reduce((a, b) => a + b, 0), penMoved: true };
    }
    const f = { ...d.full };
    shifts.forEach((s) => { f.goal += s.goal; f.penmiss += s.penmiss; f.xg += s.xg; });
    const r = m.mins.reduce((a, b) => a + b, 0) / m.mins.length / 90;
    const parts = { app: m.mins.reduce((a, x) => a + (x > 0 ? 1 : 0) + (x >= 60 ? 1 : 0), 0) };
    PARTS.forEach((k) => { parts[k] = f[k] * r; });
    if (f.cards && d.pYellow != null) {
      // yellow cards: a short match counts its minutes + 22 x (1 - minutes / 90) (late minutes carry more cards; the
      // model's CARD rule), red cards in proportion to the minutes
      const y = -Math.log(1 - Math.min(0.99, d.pYellow)), rd = -Math.log(1 - Math.min(0.99, d.pRed || 0));
      const ys = y + 3 * rd > 0 ? y / (y + 3 * rd) : 1;
      const cm = m.mins.reduce((a, x) => a + (x > 0 ? Math.min(90, x) + 22 * (1 - Math.min(90, x) / 90) : 0), 0) / m.mins.length / 90;
      parts.cards = f.cards * (ys * cm + (1 - ys) * r);
    }
    // Clean sheet and goals conceded count only for matches with 60+ minutes (FPL rule), and only the goals while
    // he is on the pitch; DefCon is much harder to reach in fewer minutes (same rules as the model).
    const full60 = m.mins.filter((x) => x >= 60).length / m.mins.length;
    if (d.cc && d.cc.length === m.mins.length) {
      const gkdef = p.position === 'GK' || p.position === 'DEF';
      parts.cs = 0; parts.conceded = 0;
      m.mins.forEach((x, j) => {
        if (x < 60) return;
        const on = d.cc[j] * x / 90;
        parts.cs += Math.exp(-on) * CS_PTS[p.position];
        if (gkdef) parts.conceded -= (on - (1 - Math.exp(-2 * on)) / 2) / 2;
      });
    } else {
      parts.cs = f.cs * full60;
      parts.conceded = f.conceded * full60;
    }
    if (d.dm && d.dm.length === m.mins.length && dcSize != null && p.position !== 'GK') {
      // his defensive actions over 90 x minutes / 90, then the chance of reaching the threshold
      parts.defcon = m.mins.reduce((a, x, j) => a + (x > 0 ? 2 * nbAtLeast(DC_THR[p.position], d.dm[j] * Math.min(90, x) / 90, dcSize) : 0), 0);
    }
    return { ...withEdits(overrides, p, g, d), parts, xpts: Object.values(parts).reduce((a, b) => a + b, 0), xmin: r * 90 * m.mins.length, mins: m.mins, xg: f.xg * r, xa: f.xa * r, edited: m.source };
  }

  const join = (mins) => mins.map((x) => Math.round(x)).join('+');
  // Player order of the xPoints page: the order it last showed (saved there, same data update only), else its
  // default, total xPts over the first 8 gameweeks with this viewer's minutes. Returns rank (lower is higher).
  function order(data, overrides) {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem('xpoints-order')); } catch (e) { saved = null; }
    if (saved && saved.updatedAt === data.updatedAt && Array.isArray(saved.ids) && saved.ids.length) {
      const rank = new Map(saved.ids.map((id, i) => [id, i]));
      return (p) => (rank.has(p.id) ? rank.get(p.id) : saved.ids.length);
    }
    const gws = data.gws.slice(0, 8).map(String), score = new Map();
    data.players.forEach((p) => score.set(p.id, gws.reduce((a, g) => { const d = view(overrides, p, g); return a + (d ? d.xpts : 0); }, 0)));
    return (p) => -(score.get(p.id) || 0);
  }

  // The same text as a gameweek cell on the xPoints page: expected points, minutes, Chance 90min and points by part.
  // The same figures as the xPoints page's player pop-up: Chance 90min as on the Chance page (goals split into open
  // play and penalties, with the Minutes page edits), then this season so far.
  const CHANCES = [
    ['pStart', 'Start', 'pct'], ['pNotPlay', 'Not playing', 'pct'], ['pUnder60', 'Play under 60', 'pct'], ['p6089', 'Play 60-89', 'pct'], ['pFull', 'Play full', 'pct'],
    ['npxGoals', 'Predicted NP goals', 2], ['xPenGoals', 'Predicted pen goals', 2], ['xRealA', 'Predicted Real assists', 2], ['xFantasyA', 'Predicted Fantasy assists', 2],
    ['pCs', 'Clean sheet', 'pct'], ['xConceded', 'Conceded', 2], ['pDefcon', 'DefCon', 'pct'], ['xDefcon', 'DefCon actions', 1], ['xSaves', 'Saves', 1],
    ['pPenSave', 'Pen save', 'pct1'], ['pPenMiss', 'Pen miss', 'pct1'], ['pOwnGoal', 'Own goal', 'pct1'],
    ['pRed', 'Red card', 'pct1'], ['pYellow', 'Yellow card', 'pct'], ['xBps', 'BPS', 0], ['bonus', 'Bonus', 2],
  ];
  function chanceFigures(overrides, p, g) {
    const d = withEdits(overrides, p, g, p.byGw[g]);
    const miss = p.penMiss == null ? 0.22 : p.penMiss;
    let penModel = 0, pen = 0, missed = 0;
    (d.fx || []).forEach((_, j) => {
      const tp = d.tp ? d.tp[j] : 0;
      penModel += (d.pc ? d.pc[j] : 0) * tp * (1 - miss);
      const pens = penCond(overrides, p, g, j) * tp;
      pen += pens * (1 - miss);
      missed += pens * miss;
    });
    const np = Math.max(0, d.xGoals - penModel);
    return { ...d, pUnder60: Math.max(0, d.pApp1 - d.pApp60), p6089: Math.max(0, d.pApp60 - (d.pFull || 0)), pFull: d.pFull || 0, pNotPlay: 1 - d.pApp1, pStart: startChance(overrides, p, g), npxGoals: np, xPenGoals: pen, pScore: 1 - Math.exp(-(np + pen)), pPenMiss: d.fx ? 1 - Math.exp(-missed) : d.pPenMiss };
  }
  function seasonText(p) {
    const s = p.season;
    if (!s || !s.matches) return 'This season\nNo league matches yet';
    const n90 = s.mins ? s.mins / 90 : 0;
    const per = (v) => (v === null || v === undefined || !n90 ? '–' : (v / n90).toFixed(2));
    const line = (label, v, k = 0) => (v === null || v === undefined ? null : `${label}: ${k ? v.toFixed(k) : v} (${per(v)} per 90)`);
    const penXg = s.npxg === null || s.npxg === undefined ? null : Math.max(0, s.xg - s.npxg);
    return ['This season', `Played: ${s.apps} of ${s.matches} (${s.starts} starts)`, `Minutes: ${s.mins}`,
      // each expected figure right under the real one it goes with
      line('Goals', s.goals), ...(s.npxg === null || s.npxg === undefined ? [line('xG', s.xg, 2)] : []),
      line('NP goals', s.peng === null || s.peng === undefined ? null : s.goals - s.peng), s.npxg === null || s.npxg === undefined ? null : line('npxG', s.npxg, 2),
      line('Pen goals', s.peng), line('Pen xG', penXg, 2),
      line('FPL assists', s.assists), line('Real assists', s.ra), line('xA', s.xa, 2), line('Fantasy assists', s.fa),
      line('G+FPL A', s.gi), line('xGI', s.xgi, 2), line('DefCon', s.dc),
      s.dch != null && s.apps && p.position !== 'GK' ? `DefCon hit: ${Math.round((100 * s.dch) / s.apps)}% (${s.dch} in ${s.apps} matches)` : null]
      .filter((x) => x !== null).join('\n');
  }
  // His record as the model weighs it: the latest 76 matches, each counting half as much 24 matches later.
  function decayText(p) {
    const d = p.dec;
    if (!d || !d.n90) return '';
    const t = (x, k = 2) => (x === null || x === undefined ? '–' : x.toFixed(k));
    // every figure over his weighted 90s; one over a different stretch says which
    const over = (x, n, own) => (x === null || x === undefined || !n ? '–'
      : `${t(x, own ? 1 : 2)} (${(x / n).toFixed(2)} per 90${own && Math.abs(n - d.n90) > 0.05 ? `; over ${t(n, 1)} × 90s` : ''})`);
    const lines = [`As the model weighs it (latest 76 matches, a match 24 back counts half): ${t(d.n90, 1)} × 90s`,
      `NP goals: ${over(d.g, d.n90)}`, `npxG: ${over(d.xg, d.n90)}`];
    if (d.xgot !== null && d.xgk) lines.push(`npxGOT: ${t(d.xgot)} (${d.n90 ? (d.xgot / d.n90).toFixed(2) + ' per 90; ' : ''}× ${(d.xgot / d.xgk).toFixed(2)} his npxG${Math.abs(d.xgk - d.xg) > 0.05 ? `; over the matches with shot data, ${t(d.xgk)} npxG` : ''})`);
    lines.push(`FPL assists: ${over(d.a, d.n90)}`);
    if (d.ra !== null && d.ra !== undefined) lines.push(`Real assists: ${over(d.ra, d.n90)}`);
    lines.push(`xA: ${over(d.xa, d.n90)}`);
    if (d.ra !== null && d.ra !== undefined && d.a !== null && d.a !== undefined) lines.push(`Fantasy assists: ${over(Math.max(0, d.a - d.ra), d.n90)}`);
    if (p.position !== 'GK' && d.dcn) lines.push(`DefCon: ${over(d.dcs, d.dcn, true)}`);
    if (d.boxn90) lines.push(`Box touches: ${over(d.box, d.boxn90, true)}`);
    return '\n\n' + lines.join('\n');
  }
  function detailText(overrides, p, g) {
    const d = view(overrides, p, g), raw = p.byGw[g];
    if (!d || !raw) return `${p.name}, GW${g}: no match\n\n${seasonText(p)}${decayText(p)}`;
    const m = minutes(overrides, p, g);
    const f = chanceFigures(overrides, p, g);
    const noPen = !(f.xPenGoals >= 0.005);  // no penalty share: no penalty lines
    const chances = CHANCES.filter(([key]) => f[key] != null && !(noPen && (key === 'xPenGoals' || key === 'pPenMiss')) && !((key === 'pDefcon' || key === 'xDefcon') && p.position === 'GK') && !((key === 'xSaves' || key === 'pPenSave') && p.position !== 'GK'))
      .map(([key, label, fmt]) => `${label}: ${fmt === 'pct' ? `${Math.round(f[key] * 100)}%` : fmt === 'pct1' ? `${(f[key] * 100).toFixed(1)}%` : f[key].toFixed(fmt)}`)
      .filter((line) => !/: 0(\.0)?%$/.test(line)).join('\n');  // a chance shown as 0% is left out
    return `${p.name}, GW${g} v ${d.opp.join(', ')}\nExpected ${d.xpts.toFixed(1)} points, ${join(m.mins)} minutes${d.edited ? ' (yours)' : ''}\n\nChance 90min\n${chances}\n\n${seasonText(p)}${decayText(p)}`;
  }

  return { load, save, parse, tidy, model, minutes, view, join, setPlayers, penCond, startChance, startChanceAt, applied, withEdits, order, detailText, decayText };
})();
