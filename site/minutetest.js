// Minutes test: last season laid out like the Minutes page, one column per gameweek with the minutes played and,
// under them, the xMin given before the match (minutes_test.json, from the backtest: players [{n name, t team,
// p position, m: [[gw, xMin, minutes, started 0/1, known out 0/1, opponent]]}]).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids); return n; };
  const state = { data: [], gws: [], pos: '', sort: 'pts', dir: -1 };
  const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
  const sign = (v) => (v >= 0 ? '+' : '') + v.toFixed(0);

  function summarise(p) {
    const byGw = new Map();
    p.m.forEach((r) => { if (!byGw.has(r[0])) byGw.set(r[0], []); byGw.get(r[0]).push(r); });
    const xm = avg(p.m.map((r) => r[1])), mi = avg(p.m.map((r) => r[2]));
    return { ...p, byGw, k: p.m.length, xm, mi, df: xm - mi, ms: avg(p.m.map((r) => Math.abs(r[1] - r[2]))) };
  }

  const KEYS = [['name', 'Player'], ['pts', 'Points', 'season'], ['xm', 'xMin', 'average'], ['mi', 'Played', 'average'], ['df', 'Diff'], ['ms', 'Miss']];
  function header() {
    const cols = [...KEYS, ...state.gws.map((g) => [`g${g}`, `GW${g}`, 'played'])];
    $('table').tHead.replaceChildren(el('tr', {}, ...cols.map(([key, label, sub]) => {
      const gw = /^g\d/.test(key);
      const th = el('th', { scope: 'col', className: gw ? 'past' : key === 'pts' ? 'keycol' : '' },
        el('button', { type: 'button', onclick: () => {
          if (state.sort === key) state.dir *= -1; else { state.sort = key; state.dir = key === 'name' ? 1 : -1; }
          render();
        } }, label, ...(sub ? [el('small', { textContent: sub })] : [])));
      if (state.sort === key) th.setAttribute('aria-sort', state.dir < 0 ? 'descending' : 'ascending');
      return th;
    })));
  }

  function cell(p, g) {
    const ms = p.byGw.get(g);
    if (!ms) return el('td', { className: 'past none', textContent: '–' });
    const nums = el('span', {});
    ms.forEach(([, , mi, , out], i) => {
      if (i) nums.append('+');
      nums.append(out ? el('b', { className: 'out-zero', textContent: String(mi), title: 'Known to be out (injured, suspended or not in the squad): xMin 0' }) : String(mi));
    });
    return el('td', { className: 'past' }, nums,
      el('small', { textContent: ms.map((r) => r[5]).join(', ') }),
      el('small', { className: 'mt-xmin', textContent: `xMin ${ms.map((r) => r[1]).join('+')}` }));
  }

  function row(p) {
    return el('tr', {},
      el('td', { className: 'player' }, el('b', { textContent: p.n }), el('span', { textContent: `${p.t} ${p.p}` })),
      el('td', { className: 'usual keycol', textContent: p.pts ?? '–' }),
      el('td', { className: 'mt-num', textContent: p.xm.toFixed(0) }),
      el('td', { className: 'mt-num', textContent: p.mi.toFixed(0) }),
      el('td', { className: `mt-num${p.df > 10 ? ' mt-hi' : p.df < -10 ? ' mt-lo' : ''}`, textContent: sign(p.df) }),
      el('td', { className: 'mt-num', textContent: p.ms.toFixed(0) }),
      ...state.gws.map((g) => cell(p, g)));
  }

  const PAGE = 40;
  let pending = [];
  function more() {
    const chunk = pending.splice(0, PAGE);
    if (chunk.length) $('table').tBodies[0].append(...chunk.map(row));
    $('more').hidden = !pending.length;
    $('more').textContent = `Show more (${pending.length} left)`;
  }

  function render() {
    header();
    const q = $('search').value.trim().toLowerCase(), team = $('team').value, minx = +$('minx').value;
    const val = (p) => (state.sort === 'name' ? p.n : /^g\d/.test(state.sort)
      ? (p.byGw.get(+state.sort.slice(1)) || []).reduce((a, r) => a + r[2], -1) : p[state.sort]);
    const list = state.data.filter((p) => (!state.pos || p.p === state.pos) && (!team || p.t === team) && (!q || p.n.toLowerCase().includes(q)) && p.xm >= minx);
    list.sort((a, b) => { const x = val(a), y = val(b); return (x < y ? -1 : x > y ? 1 : 0) * state.dir; });
    const all = list.flatMap((p) => p.m);
    $('sum').textContent = all.length
      ? `${list.length} players, ${all.length} matches: xMin ${avg(all.map((r) => r[1])).toFixed(1)} against ${avg(all.map((r) => r[2])).toFixed(1)} played on average, average miss ${avg(all.map((r) => Math.abs(r[1] - r[2]))).toFixed(1)} minutes, ${Math.round(100 * all.filter((r) => Math.abs(r[1] - r[2]) <= 10).length / all.length)}% within 10.`
      : '';
    pending = list.slice();
    $('table').tBodies[0].replaceChildren(...(list.length ? [] : [el('tr', {}, el('td', { colSpan: KEYS.length + state.gws.length, className: 'none', textContent: 'No players match these filters.' }))]));
    more();
  }

  if ('IntersectionObserver' in window) {
    new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting) && pending.length) more(); }, { rootMargin: '600px' }).observe($('more'));
  }
  $('more').addEventListener('click', more);
  $('filters').addEventListener('input', render);
  $('filters').addEventListener('submit', (e) => e.preventDefault());
  document.querySelectorAll('#filters .seg button').forEach((b) => b.addEventListener('click', () => {
    state.pos = b.dataset.pos;
    document.querySelectorAll('#filters .seg button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    render();
  }));

  fetch('minutes_test.json', { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); }).then((d) => {
    state.data = d.players.map(summarise);
    state.gws = [...new Set(d.players.flatMap((p) => p.m.map((r) => r[0])))].sort((a, b) => a - b);
    $('status').textContent = `Season ${d.season}: minutes played, and the xMin given before each match`;
    [...new Set(state.data.map((p) => p.t))].sort().forEach((t) => $('team').append(el('option', { value: t, textContent: t })));
    $('wrap').hidden = false;
    render();
  }).catch(() => {
    $('error').hidden = false;
    $('error').textContent = 'The minutes test is made by the next site update.';
    $('status').textContent = '';
  });
})();
