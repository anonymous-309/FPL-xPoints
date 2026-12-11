// search without accents: Guéhi = guehi, Groß = gross
function foldName(x) { return String(x || '').replace(/ß/g, 'ss').replace(/[øØ]/g, 'o').replace(/[æÆ]/g, 'ae').replace(/[łŁ]/g, 'l').replace(/[đĐ]/g, 'd').replace(/ı/g, 'i').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase(); }
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
  // one row per league match this season, in this order (fpl_xpoints.py export_site)
  const K = ['gw', 'opp', 'mins', 'starts', 'pts', 'g', 'a', 'xg', 'xa', 'xgot', 'pens', 'dc', 'bonus', 'bps', 'cs', 'saves', 'pensave', 'yc', 'rc', 'shots', 'kp', 'sot', 'peng', 'ra', 'penm'];
  const I = Object.fromEntries(K.map((k, i) => [k, i]));
  const NPXG_PEN = 0.79;
  const state = { data: null, pos: '', sort: 'pts', dir: -1, from: 1, to: 1, season: 'cur', venue: '' };
  // a home match has its opponent in capitals (fpl_xpoints.py export_site)
  const isHome = (r) => { const o = String(r[I.opp] || ''); return o !== '' && o === o.toUpperCase(); };
  const venueOk = (r) => !state.venue || (state.venue === 'h') === isHome(r);
  const rowsOf = (p) => (state.season === 'cur' ? p.seasonGw : (p.pastGw || {})[state.season]) || [];
  // [key, label, digits, tooltip, group]: digits null = whole number; group colours the column
  // [key, label, digits, tooltip, group, per90able]: digits null = whole number; group colours the column
  const COLS = [['name', 'Player'], ['apps', 'Matches', null, 'League matches he played in (1+ minutes)'], ['pts', 'Total pts', null, 'FPL points', '', 1],
    ['ppm', 'Pts/match', 2, 'Points per match played'], ['gwPts', 'GW pts', null, 'Points in the last gameweek of the range'], ['price', 'Price', 1],
    ['mins', 'Minutes', null], ['starts', 'Starts', null],
    ['shots', 'Shots', null, 'Non-penalty shots (FPL Core)', 'gls', 1], ['sot', 'SoT', null, 'Non-penalty shots on target (FPL Core)', 'gls', 1],
    ['g', 'G', null, 'Goals', 'gls', 1], ['npg', 'npG', null, 'Non-penalty goals: goals less penalty goals', 'gls', 1], ['peng', 'penG', null, 'Penalty goals (FPL Core)', 'gls', 1], ['penm', 'penMiss', null, 'Penalties missed (FPL): saved or off target', 'gls', 1], ['xg', 'xG', 2, 'Expected goals, penalties included', 'gls', 1], ['npxg', 'npxG', 2, 'Non-penalty xG: xG less 0.79 for each penalty taken', 'gls', 1],
    ['xgot', 'xGoT', 2, 'Expected goals on target: the shot\'s placement counted too', 'gls', 1], ['gmxg', 'G−xG', 2, 'Goals less xG: above 0 = scoring more than his chances', 'gls', 1],
    ['kp', 'Chances created', null, 'Chances created: passes that led to a shot (FPL Core)', 'ast', 1],
    ['a', 'FPL A', null, 'FPL assists: every assist FPL scores, Real assists + Fantasy assists', 'ast', 1], ['ra', 'Real A', null, 'Real assists (Opta): the last pass before a goal, the ones FPL scored too (FPL A = Real A + Fantasy A)', 'ast', 1],
    ['fa', 'Fantasy A', null, 'Fantasy assists: FPL assists that are not Real assists (a deflected pass or cross, a penalty or free kick won, a saved or blocked shot scored from the rebound, and so on)', 'ast', 1], ['xa', 'xA', 2, 'Expected assists', 'ast', 1],
    ['ramxa', 'Real A−xA', 2, 'Real assists less xA: above 0 = more Real assists than his chances created were worth (over the matches whose Real assists are known)', 'ast', 1],
    ['gi', 'G+FPL A', null, 'Goal involvements as FPL scores them: goals + FPL assists', 'gia', 1], ['gra', 'G+Real A', null, 'Goals + Real assists', 'gia', 1], ['npgra', 'npG+Real A', null, 'Non-penalty goals + Real assists', 'gia', 1], ['xgi', 'xGI', 2, 'xG + xA', 'gia', 1], ['npxgxa', 'npxG+xA', 2, 'Non-penalty xG + xA', 'gia', 1],
    ['cs', 'CS', null, 'Clean sheets', 'def', 1], ['dc', 'DefCon', null, 'Defensive contributions (FPL)', 'def', 1],
    ['saves', 'Saves', null, '', 'def', 1], ['pensave', 'Pen saves', null, '', 'def', 1],
    ['bonus', 'Bonus', null, '', 'oth', 1], ['bps', 'BPS', null, 'Bonus Points System score', 'oth', 1], ['yc', 'YC', null, 'Yellow cards', 'oth', 1], ['rc', 'RC', null, 'Red cards', 'oth', 1]];
  const GROUPS = { gls: 'Goals', ast: 'Assists', gia: 'Goals + Assists', def: 'Defence', oth: 'Bonus and cards' };
  // Per 90 switch: every count column divided by his minutes / 90
  const per90On = () => $('per90') && $('per90').getAttribute('aria-pressed') === 'true';
  const shownVal = (p, k, d, can) => {
    const v = p.st[k];
    if (!per90On() || !can || v === null || v === undefined) return [v, d];
    const n90 = p.st.mins / 90;
    return [n90 ? v / n90 : null, 2];
  };
  // Show: all columns, or the player plus one group (match stats = the columns without a group)
  const shownCols = () => {
    const v = $('view') ? $('view').value : '';
    return COLS.filter(([k, , , , grp]) => k === 'name' || !v || (v === 'match' ? !grp : grp === v));
  };
  // header row of groups over the columns
  function groupRow(cols) {
    const cells = [];
    cols.forEach(([, , , , grp]) => {
      const last = cells[cells.length - 1];
      if (last && last.grp === (grp || '')) last.n += 1; else cells.push({ grp: grp || '', n: 1 });
    });
    return el('tr', { className: 'grp-row' }, ...cells.map((c) => el('th', { colSpan: c.n, className: c.grp ? `grp-${c.grp}` : '', textContent: GROUPS[c.grp] || '' })));
  }
  const fmt = (v, d) => (v === null || v === undefined || Number.isNaN(v) ? '–' : d === null || d === undefined ? String(Math.round(v)) : v.toFixed(d));

  // totals over the chosen gameweeks
  function stats(p) {
    const rows = rowsOf(p).filter((r) => r[I.gw] >= state.from && r[I.gw] <= state.to && venueOk(r));
    const s = Object.fromEntries(['mins', 'starts', 'pts', 'g', 'a', 'xg', 'xa', 'dc', 'bonus', 'bps', 'cs', 'saves', 'pensave', 'yc', 'rc'].map((k) => [k, rows.reduce((t, r) => t + (r[I[k]] || 0), 0)]));
    s.apps = rows.filter((r) => r[I.mins] > 0).length;
    s.ppm = s.apps ? s.pts / s.apps : null;
    s.gwPts = rows.filter((r) => r[I.gw] === state.to).reduce((t, r) => t + r[I.pts], 0);
    s.gi = s.g + s.a;
    s.xgi = s.xg + s.xa;
    s.gmxg = s.g - s.xg;
    const core = rows.some((r) => r[I.xgot] !== null);
    s.xgot = core ? rows.reduce((t, r) => t + (r[I.xgot] || 0), 0) : null;
    const pens = rows.reduce((t, r) => t + (r[I.pens] || 0), 0);
    s.npxg = core ? Math.max(0, s.xg - NPXG_PEN * pens) : null;
    s.npxgxa = core ? s.npxg + s.xa : null;
    const n90 = s.mins / 90;
    s.xgi90 = n90 ? s.xgi / n90 : null;
    s.npxgxa90 = n90 && core ? s.npxgxa / n90 : null;
    s.dc90 = n90 ? s.dc / n90 : null;
    s.shots = core ? rows.reduce((t, r) => t + (r[I.shots] || 0), 0) : null;
    s.kp = core ? rows.reduce((t, r) => t + (r[I.kp] || 0), 0) : null;
    s.shots90 = n90 && core ? s.shots / n90 : null;
    s.kp90 = n90 && core ? s.kp / n90 : null;
    s.sot = core ? rows.reduce((t, r) => t + (r[I.sot] || 0), 0) : null;
    s.sot90 = n90 && core ? s.sot / n90 : null;
    s.peng = core ? rows.reduce((t, r) => t + (r[I.peng] || 0), 0) : null;
    s.npg = core ? s.g - s.peng : null;
    s.penm = rows.reduce((t, r) => t + (r[I.penm] || 0), 0);
    // Real and Fantasy assists: over the matches whose goals are known (the rest left out)
    const known = rows.filter((r) => r[I.ra] !== null && r[I.ra] !== undefined);
    s.ra = known.length ? known.reduce((t, r) => t + realA(r), 0) : null;
    s.fa = known.length ? known.reduce((t, r) => t + fantasyA(r), 0) : null;
    s.ramxa = known.length ? s.ra - known.reduce((t, r) => t + (r[I.xa] || 0), 0) : null;
    s.gra = s.ra === null ? null : s.g + s.ra;
    s.npgra = s.ra === null || s.npg === null || s.npg === undefined ? null : s.npg + s.ra;
    s.rows = rows;
    return s;
  }
  const val = (p, k) => { if (k === 'name') return p.name.toLowerCase(); if (k === 'price') return p.price; const c = COLS.find((x) => x[0] === k); return shownVal(p, k, null, c && c[5])[0]; };

  function header() {
    const cols = shownCols();
    $('table').tHead.replaceChildren(groupRow(cols), el('tr', {}, ...cols.map(([k, label, , tip, grp, can]) => {
      const th = el('th', { scope: 'col', title: tip || '', className: grp ? `grp-${grp}` : '' }, el('button', { type: 'button', textContent: per90On() && can ? `${label}/90` : label, onclick: () => {
        if (state.sort === k) state.dir *= -1; else { state.sort = k; state.dir = k === 'name' ? 1 : -1; }
        render();
      } }));
      if (state.sort === k) th.setAttribute('aria-sort', state.dir < 0 ? 'descending' : 'ascending');
      return th;
    })));
  }

  // the player's matches, one row per gameweek, in a popup; columns in the same groups as the table
  const GWCOLS = [['gw', 'GW'], ['opp', 'Opp'], ['mins', 'Min'], ['starts', 'Start'], ['pts', 'Pts'],
    ['shots', 'Shots', null, 'gls'], ['sot', 'SoT', null, 'gls'], ['g', 'G', null, 'gls'], ['npg', 'npG', null, 'gls'], ['peng', 'penG', null, 'gls'], ['penm', 'penMiss', null, 'gls'], ['xg', 'xG', 2, 'gls'], ['npxg', 'npxG', 2, 'gls'], ['xgot', 'xGoT', 2, 'gls'], ['gmxg', 'G−xG', 2, 'gls'],
    ['kp', 'CC', null, 'ast'], ['a', 'FPL A', null, 'ast'], ['ra', 'Real A', null, 'ast'], ['fa', 'Fantasy A', null, 'ast'], ['xa', 'xA', 2, 'ast'], ['ramxa', 'Real A−xA', 2, 'ast'], ['gi', 'G+FPL A', null, 'gia'], ['gra', 'G+Real A', null, 'gia'], ['npgra', 'npG+Real A', null, 'gia'], ['xgi', 'xGI', 2, 'gia'], ['npxgxa', 'npxG+xA', 2, 'gia'],
    ['cs', 'CS', null, 'def'], ['dc', 'DefCon', null, 'def'], ['saves', 'Saves', null, 'def'], ['pensave', 'Pen saves', null, 'def'],
    ['bonus', 'Bonus', null, 'oth'], ['bps', 'BPS', null, 'oth'], ['yc', 'YC', null, 'oth'], ['rc', 'RC', null, 'oth']];
  // Real assists that FPL scored too (an Opta assist FPL did not count, as Justin's for Leeds v Newcastle in 2026-27 GW4,
  // is left out), so that FPL A = Real A + Fantasy A always
  const realA = (r) => (r[I.ra] === null || r[I.ra] === undefined ? null : Math.min(r[I.ra], r[I.a]));
  // Fantasy assists = FPL assists less Real assists
  const fantasyA = (r) => (r[I.ra] === null || r[I.ra] === undefined ? null : r[I.a] - realA(r));
  function gwValue(r, k) {
    if (k === 'gw') return `GW${r[I.gw]}`;
    if (k === 'opp') return r[I.opp];
    if (k === 'starts') return r[I.starts] ? '✓' : '';
    if (k === 'npxg') return r[I.xgot] === null ? null : Math.max(0, r[I.xg] - NPXG_PEN * (r[I.pens] || 0));
    if (k === 'gmxg') return r[I.g] - r[I.xg];
    if (k === 'gi') return r[I.g] + r[I.a];
    if (k === 'gra') return realA(r) === null ? null : r[I.g] + realA(r);
    if (k === 'npgra') return realA(r) === null || r[I.peng] === null || r[I.peng] === undefined ? null : r[I.g] - r[I.peng] + realA(r);
    if (k === 'fa') return fantasyA(r);
    if (k === 'ra') return realA(r);
    if (k === 'ramxa') return r[I.ra] === null || r[I.ra] === undefined ? null : realA(r) - r[I.xa];
    if (k === 'npg') return r[I.peng] === null || r[I.peng] === undefined ? null : r[I.g] - r[I.peng];
    if (k === 'xgi') return r[I.xg] + r[I.xa];
    if (k === 'npxgxa') return r[I.xgot] === null ? null : Math.max(0, r[I.xg] - NPXG_PEN * (r[I.pens] || 0)) + r[I.xa];
    return r[I[k]];
  }
  function openPlayer(p) {
    const cols = GWCOLS.map(([k, l, d, grp]) => [k, l, d, '', grp]);
    const body = p.st.rows.map((r) => el('tr', {}, ...GWCOLS.map(([k, , d, grp]) => {
      const v = gwValue(r, k);
      return el('td', { className: grp ? `grp-${grp}` : '', textContent: typeof v === 'string' ? v : fmt(v, d) });
    })));
    const tot = el('tr', { className: 'total' }, ...GWCOLS.map(([k, , d, grp]) => {
      const map = { gw: 'Total', opp: '', starts: String(p.st.starts), npxg: p.st.npxg, gmxg: p.st.gmxg };
      const v = k in map ? map[k] : p.st[k];
      return el('td', { className: grp ? `grp-${grp}` : '', textContent: typeof v === 'string' ? v : fmt(v, d) });
    }));
    // per 90 minutes: every count over his minutes in the range
    const n90 = p.st.mins / 90;
    const per90 = el('tr', { className: 'total per90' }, ...GWCOLS.map(([k, , , grp]) => {
      const raw = { npxg: p.st.npxg, gmxg: p.st.gmxg }[k] ?? p.st[k];
      const v = k === 'gw' ? 'Per 90' : ['opp', 'mins', 'starts'].includes(k) || !n90 || raw === null || raw === undefined ? '' : (raw / n90).toFixed(2);
      return el('td', { className: grp ? `grp-${grp}` : '', textContent: v });
    }));
    $('pop-title').textContent = `${p.name}, ${p.team} ${p.position} £${p.price.toFixed(1)} · ${state.season !== 'cur' ? state.season + ' ' : ''}GW${state.from}–GW${state.to}${state.venue ? (state.venue === 'h' ? ' · home' : ' · away') : ''}`;
    $('pop-body').replaceChildren(el('table', { className: 'stats inner' },
      el('thead', {}, groupRow(cols), el('tr', {}, ...GWCOLS.map(([, l, , grp]) => el('th', { textContent: l, className: grp ? `grp-${grp}` : '' })))),
      el('tbody', {}, ...body, tot, per90)));
    $('pop').hidden = false;
  }

  function render() {
    if (!state.data) return;
    header();
    const q = foldName($('search').value.trim()), team = $('team').value, max = parseFloat($('price').value.replace(',', '.')), mm = parseFloat($('minmins').value) || 0;
    const list = state.data.players.filter((p) => (!state.pos || p.position === state.pos) && (!team || p.team === team)
      && (!(max > 0) || p.price <= max) && (!q || foldName(p.name).includes(q) || foldName(p.fullName).includes(q)));
    list.forEach((p) => { p.st = stats(p); });
    const shown = list.filter((p) => p.st.mins >= mm)
      .sort((a, b) => { const x = val(a, state.sort) ?? -1, y = val(b, state.sort) ?? -1; return (x < y ? -1 : x > y ? 1 : 0) * state.dir; });
    const body = [];
    // a Total row first: every column added up over the players shown (Pts/match from the totals)
    if (shown.length) {
      const tot = { mins: 0 };
      COLS.forEach(([k]) => {
        if (k === 'name' || k === 'price') return;
        const vs = shown.map((p) => p.st[k]).filter((v) => v !== null && v !== undefined && !Number.isNaN(v));
        tot[k] = vs.length ? vs.reduce((a, v) => a + v, 0) : null;
      });
      tot.ppm = tot.apps ? tot.pts / tot.apps : null;
      const T = { st: tot };
      body.push(el('tr', { className: 'total sum-row' }, ...shownCols().map(([k, , d, , grp]) => {
        if (k === 'name') return el('td', { className: 'player' }, el('b', { textContent: 'Total' }), el('span', { textContent: `${shown.length} player${shown.length > 1 ? 's' : ''}` }));
        if (k === 'price') return el('td', { textContent: '' });
        const [v, dd] = shownVal(T, k, d, COLS.find((x) => x[0] === k)[5]);
        return el('td', { textContent: fmt(v, dd), className: grp ? `grp-${grp}` : '' });
      })));
    }
    shown.forEach((p) => {
      const tr = el('tr', { className: 'stat-row' }, ...shownCols().map(([k, , d, , grp]) => {
        if (k === 'name') return el('td', { className: 'player', title: 'Tap for each gameweek' }, el('b', { textContent: p.name }), el('span', { textContent: `${p.team} ${p.position}` }));
        if (k === 'price') return el('td', { textContent: `£${p.price.toFixed(1)}` });
        const [v, dd] = shownVal(p, k, d, COLS.find((x) => x[0] === k)[5]);
        const td = el('td', { textContent: fmt(v, dd), className: [grp ? `grp-${grp}` : '', k === state.sort ? 'sorted' : ''].join(' ').trim() });
        return td;
      }));
      tr.addEventListener('click', () => openPlayer(p));
      body.push(tr);
    });
    $('table').tBodies[0].replaceChildren(...(body.length ? body : [el('tr', {}, el('td', { colSpan: shownCols().length, className: 'none', textContent: 'No players match these filters.' }))]));
  }

  function fillRange(gws) {
    const opts = (sel) => gws.map((g) => el('option', { value: g, textContent: `GW${g}`, selected: g === sel }));
    $('from').replaceChildren(...opts(state.from));
    $('to').replaceChildren(...opts(state.to));
  }
  // the gameweeks of the chosen season, all of them selected
  function seasonGws() {
    return [...new Set(state.data.players.flatMap((p) => rowsOf(p).map((r) => r[I.gw])))].sort((a, b) => a - b);
  }
  function setSeason() {
    state.season = $('season').value;
    const gws = seasonGws();
    state.from = gws[0] || 1; state.to = gws[gws.length - 1] || 1;
    fillRange(gws);
  }
  $('filters').addEventListener('input', (e) => {
    if (e.target.id === 'season') setSeason();
    if (e.target.id === 'venue') state.venue = $('venue').value;
    if (e.target.id === 'from' || e.target.id === 'to') {
      state.from = Number($('from').value); state.to = Number($('to').value);
      if (state.from > state.to) { [state.from, state.to] = [state.to, state.from]; fillRange([...$('from').options].map((o) => Number(o.value))); }
    }
    render();
  });
  $('filters').addEventListener('submit', (e) => e.preventDefault());
  $('per90').addEventListener('click', () => { $('per90').setAttribute('aria-pressed', String(!per90On())); render(); });
  $('pop-close').addEventListener('click', () => { $('pop').hidden = true; });
  $('pop').addEventListener('click', (e) => { if (e.target === $('pop')) $('pop').hidden = true; });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') $('pop').hidden = true; });
  document.querySelectorAll('.seg button').forEach((b) => b.addEventListener('click', () => {
    state.pos = b.dataset.pos;
    document.querySelectorAll('.seg button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    render();
  }));
  fetch('data.json', { cache: 'no-cache' })
    .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
    .then((d) => {
      state.data = d;
      $('season').replaceChildren(el('option', { value: 'cur', textContent: d.season || 'This season' }),
        ...(d.pastSeasons || []).map((s) => el('option', { value: s, textContent: s })));
      const gws = seasonGws();
      if (!gws.length) throw new Error('no season data');
      state.from = gws[0]; state.to = gws[gws.length - 1];
      fillRange(gws);
      $('status').textContent = `This season to GW${state.to}, updated ${new Date(d.updatedAt).toLocaleString('en-GB', { dateStyle: 'short', timeStyle: 'short' })}`;
      $('team').replaceChildren(el('option', { value: '', textContent: 'All' }), ...[...new Set(d.players.map((p) => p.team))].sort().map((t) => el('option', { value: t, textContent: t })));
      render();
    })
    .catch(() => { $('error').textContent = 'Could not load the statistics. Reload the page to try again.'; $('error').hidden = false; $('status').textContent = 'No data yet'; });
})();
