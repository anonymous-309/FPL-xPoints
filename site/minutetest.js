// search without accents: Guéhi = guehi, Groß = gross
function foldName(x) { return String(x || '').replace(/ß/g, 'ss').replace(/[øØ]/g, 'o').replace(/[æÆ]/g, 'ae').replace(/[łŁ]/g, 'l').replace(/[đĐ]/g, 'd').replace(/ı/g, 'i').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase(); }
// Minutes test: last season laid out as on the Minutes page, one column per weekend (Friday to Monday) and midweek
// (Tuesday to Thursday), the league match with the minutes he played and, smaller, the xMin given before it, then his
// cup, European and international matches as chips (minutes_test.json, from the backtest: players [{n name,
// t team, p position, pts season points, m: [[gw, xMin, minutes, started, known out, opponent, kick-off]],
// x: [[kick-off, competition code, opponent, minutes, started, competition name, his side]]}]).
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids); return n; };
  const state = { data: [], slots: [], pos: '', sort: 'pts', dir: -1 };
  const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
  const sign = (v) => (v >= 0 ? '+' : '') + v.toFixed(0);
  // short names as FPL writes them: "Erling Haaland" E.Haaland, "Virgil van Dijk" V.van Dijk
  const shortName = (n) => {
    const w = String(n).trim().split(/\s+/);
    if (w.length < 2) return n;
    let i = w.length - 1;
    while (i > 1 && /^(van|von|de|da|do|dos|das|del|della|di|le|la|el|al|ter|ten|bin|ben)$/i.test(w[i - 1])) i -= 1;
    return `${w[0][0]}.${w.slice(i).join(' ')}`;
  };
  const CUP_NAME = { UCL: 'Champions League', UEL: 'Europa League', UECL: 'Conference League', EFL: 'EFL Cup', FAC: 'FA Cup', INT: 'International' };
  const COMP_BTNS = Object.entries(CUP_NAME);
  let compsOn = new Set(Object.keys(CUP_NAME));
  let eplOnly = false;
  try { const v = JSON.parse(localStorage.getItem('mintest-comps') || 'null'); if (Array.isArray(v)) compsOn = new Set(v); } catch (e) { /* private mode */ }
  try { eplOnly = localStorage.getItem('mintest-epl-only') === '1'; } catch (e) { /* private mode */ }

  // ---- weekends and midweeks, by the date in England, as on the Minutes page ----
  const UK = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', year: 'numeric', month: 'numeric', day: 'numeric' });
  const ukDay = (d) => { const q = Object.fromEntries(UK.formatToParts(d).map((x) => [x.type, x.value])); return Date.UTC(+q.year, +q.month - 1, +q.day); };
  const slotKey = (t) => { const ms = ukDay(new Date(t)); const wd = new Date(ms).getUTCDay(); return ms - { 5: 0, 6: 1, 0: 2, 1: 3, 2: 0, 3: 1, 4: 2 }[wd] * 864e5; };
  const nextKey = (k) => k + (new Date(k).getUTCDay() === 2 ? 3 : 4) * 864e5;
  const dShort = (ms) => new Date(ms).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
  const when = (t) => (t ? new Date(t).toLocaleString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '');
  const natCode = (n) => (n || 'INT').normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^A-Za-z ]/g, '').trim().slice(0, 3).toUpperCase();

  function buildSlots(players) {
    const per = {}, days = new Map();
    const addDay = (t) => { const k = slotKey(t); if (!days.has(k)) days.set(k, new Set()); days.get(k).add(ukDay(new Date(t))); return k; };
    players.forEach((p) => {
      p.m.forEach((r) => { if (!r[6]) return; const k = addDay(r[6]); per[r[0]] = per[r[0]] || {}; per[r[0]][k] = (per[r[0]][k] || 0) + 1; });
      p.x.forEach((r) => addDay(r[0]));
    });
    const gwSlot = {};
    Object.entries(per).forEach(([g, by]) => { gwSlot[g] = Number(Object.entries(by).sort((x, y) => y[1] - x[1])[0][0]); });
    const keys = [...days.keys()].sort((a, b) => a - b);
    const out = [];
    if (!keys.length) return { slots: out, gwSlot };
    // from the first match of the season (a summer European qualifier, or GW1) to the last
    let k = keys[0];
    for (; k <= keys[keys.length - 1]; k = nextKey(k)) {
      const kind = new Date(k).getUTCDay() === 2 ? 'mid' : 'wkd';
      const gws = Object.keys(gwSlot).filter((g) => gwSlot[g] === k).map(Number).sort((a, b) => a - b);
      const d = [...(days.get(k) || [])].sort((x, y) => x - y);
      out.push({ key: k, kind, gws, first: d[0], last: d[d.length - 1], empty: !d.length });
    }
    return { slots: out, gwSlot };
  }

  function summarise(p, gwSlot) {
    const xm = avg(p.m.map((r) => r[1])), mi = avg(p.m.map((r) => r[2]));
    const bySlot = new Map();
    const add = (k, item) => { if (!bySlot.has(k)) bySlot.set(k, { lg: [], cup: [] }); bySlot.get(k)[item.lg ? 'lg' : 'cup'].push(item); };
    p.m.forEach((r) => add(r[6] ? slotKey(r[6]) : gwSlot[r[0]], { lg: true, gw: r[0], xm: r[1], mi: r[2], st: r[3], out: r[4], o: r[5], t: r[6] }));
    p.x.forEach((r) => add(slotKey(r[0]), { t: r[0], c: r[1], o: r[2], mi: r[3], st: r[4], comp: r[5], side: r[6] }));
    bySlot.forEach((v) => { v.lg.sort((a, b) => (a.t < b.t ? -1 : 1)); v.cup.sort((a, b) => (a.t < b.t ? -1 : 1)); });
    return { ...p, bySlot, k: p.m.length, xm, mi, df: xm - mi, ms: avg(p.m.map((r) => Math.abs(r[1] - r[2]))) };
  }

  const shownSlots = () => (eplOnly ? state.slots.filter((s) => s.gws.length) : state.slots);
  const KEYS = [['name', 'Player'], ['pts', 'Points', 'season'], ['xm', 'xMin', 'average'], ['mi', 'Played', 'average'], ['df', 'Diff'], ['ms', 'Miss']];
  function slotHead(s) {
    const kids = [el('span', { className: 'gwn', textContent: s.kind === 'mid' ? 'Midweek' : 'Weekend' })];
    kids.push(s.gws.length ? el('span', { className: 'gwt', textContent: s.gws.map((g) => 'GW' + g).join(', ') })
      : el('span', { className: 'gwb', textContent: 'No league round' }));
    return kids;
  }
  function header() {
    const cells = KEYS.map(([key, label, sub]) => {
      const th = el('th', { scope: 'col', className: key === 'pts' ? 'keycol' : '' },
        el('button', { type: 'button', onclick: () => { if (state.sort === key) state.dir *= -1; else { state.sort = key; state.dir = key === 'name' ? 1 : -1; } render(); } },
          label, ...(sub ? [el('small', { textContent: sub })] : [])));
      if (state.sort === key) th.setAttribute('aria-sort', state.dir < 0 ? 'descending' : 'ascending');
      return th;
    });
    shownSlots().forEach((s) => {
      const key = `s${s.key}`;
      const th = el('th', { scope: 'col', className: `fx-gw ${s.kind} past done`, title: `${s.kind === 'mid' ? 'Midweek' : 'Weekend'} ${s.first != null ? (s.first === s.last ? dShort(s.first) : `${dShort(s.first)} – ${dShort(s.last)}`) : dShort(s.key)}` },
        el('button', { type: 'button', onclick: () => { if (state.sort === key) state.dir *= -1; else { state.sort = key; state.dir = -1; } render(); } }, ...slotHead(s)));
      if (state.sort === key) th.setAttribute('aria-sort', state.dir < 0 ? 'descending' : 'ascending');
      cells.push(th);
    });
    $('table').tHead.replaceChildren(el('tr', {}, ...cells));
  }

  function slotCell(p, s) {
    const v = p.bySlot.get(s.key) || { lg: [], cup: [] };
    const td = el('td', { className: `fx-cell mslot ${s.kind} past` });
    const items = [];
    v.lg.forEach((m) => {
      const tip = `GW${m.gw} v ${m.o}: ${m.mi} minutes${m.out ? ' (known to be out: xMin 0)' : m.st ? ' (started)' : m.mi ? ' (came on)' : ''}, xMin ${m.xm}`;
      items.push(el('div', { className: 'mitem lg', title: tip },
        el('span', {}, m.out ? el('b', { className: 'out-zero', textContent: String(m.mi) }) : String(m.mi)),
        el('small', { textContent: m.o }),
        el('small', { className: 'mt-xmin', textContent: `xMin ${m.xm}` })));
    });
    if (!eplOnly) {
      v.cup.filter((m) => compsOn.has(m.c)).forEach((m) => {
        const tip = `${m.c === 'INT' ? `${m.side}, ${m.comp}` : CUP_NAME[m.c]} v ${m.o}, ${when(m.t)}: ${m.mi} minutes${m.mi ? (m.st ? ' (started)' : ' (came on)') : ''}`;
        items.push(el('div', { className: 'mitem cup', title: tip }, el('span', { textContent: String(m.mi) }),
          el('small', { className: `cuptag c-${m.c}` }, el('b', { textContent: m.c === 'INT' ? natCode(m.side) : m.c }), ` ${m.o}`)));
      });
    }
    if (items.length) td.append(el('div', { className: 'mrow' }, ...items));
    return td;
  }

  function row(p) {
    return el('tr', {},
      el('td', { className: 'player', title: p.n }, el('b', { textContent: shortName(p.n) }), el('span', { textContent: `${p.t} ${p.p}` })),
      el('td', { className: 'usual keycol', textContent: p.pts ?? '–' }),
      el('td', { className: 'mt-num', textContent: p.xm.toFixed(0) }),
      el('td', { className: 'mt-num', textContent: p.mi.toFixed(0) }),
      el('td', { className: `mt-num${p.df > 10 ? ' mt-hi' : p.df < -10 ? ' mt-lo' : ''}`, textContent: sign(p.df) }),
      el('td', { className: 'mt-num', textContent: p.ms.toFixed(0) }),
      ...shownSlots().map((s) => slotCell(p, s)));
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
    const q = foldName($('search').value.trim()), team = $('team').value, minx = +$('minx').value;
    const val = (p) => {
      if (state.sort === 'name') return p.n;
      if (state.sort[0] === 's') { const v = p.bySlot.get(Number(state.sort.slice(1))); return v ? v.lg.reduce((a, m) => a + m.mi, 0) : -1; }
      return p[state.sort];
    };
    const list = state.data.filter((p) => (!state.pos || p.p === state.pos) && (!team || p.t === team) && (!q || foldName(p.n).includes(q)) && p.xm >= minx);
    list.sort((a, b) => { const x = val(a), y = val(b); return (x < y ? -1 : x > y ? 1 : 0) * state.dir; });
    const all = list.flatMap((p) => p.m);
    $('sum').textContent = all.length
      ? `${list.length} players, ${all.length} league matches: xMin ${avg(all.map((r) => r[1])).toFixed(1)} against ${avg(all.map((r) => r[2])).toFixed(1)} played on average, average miss ${avg(all.map((r) => Math.abs(r[1] - r[2]))).toFixed(1)} minutes, ${Math.round(100 * all.filter((r) => Math.abs(r[1] - r[2]) <= 10).length / all.length)}% within 10.`
      : '';
    pending = list.slice();
    $('table').tBodies[0].replaceChildren(...(list.length ? [] : [el('tr', {}, el('td', { colSpan: KEYS.length + shownSlots().length, className: 'none', textContent: 'No players match these filters.' }))]));
    more();
  }

  function compButtons() {
    const box = document.querySelector('.fx-comps');
    box.style.display = eplOnly ? 'none' : '';
    box.replaceChildren(...COMP_BTNS.map(([c, n]) => {
      const b = el('button', { type: 'button', className: `toggle fx-tog c-${c}`, textContent: n });
      b.setAttribute('aria-pressed', String(compsOn.has(c)));
      b.addEventListener('click', () => {
        compsOn.has(c) ? compsOn.delete(c) : compsOn.add(c);
        try { localStorage.setItem('mintest-comps', JSON.stringify([...compsOn])); } catch (e) { /* private mode */ }
        b.setAttribute('aria-pressed', String(compsOn.has(c)));
        render();
      });
      return b;
    }));
    $('eplOnly').textContent = eplOnly ? 'Show all fixtures' : 'Show only EPL';
    $('eplOnly').setAttribute('aria-pressed', String(eplOnly));
  }
  $('eplOnly').addEventListener('click', () => {
    eplOnly = !eplOnly;
    try { localStorage.setItem('mintest-epl-only', eplOnly ? '1' : '0'); } catch (e) { /* private mode */ }
    compButtons();
    render();
  });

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

  const SEASON = new URLSearchParams(location.search).get('season');
  fetch(SEASON && /^\d{4}-\d{2}$/.test(SEASON) ? `minutes_test_${SEASON}.json` : 'minutes_test.json', { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); }).then((d) => {
    d.players.forEach((p) => { p.x = p.x || []; });
    const cal = buildSlots(d.players);
    state.slots = cal.slots;
    state.data = d.players.map((p) => summarise(p, cal.gwSlot));
    document.querySelector('h1').textContent = `Test: Minute ${d.season}`;
    document.title = `Test: Minute ${d.season} FPL`;
    $('status').textContent = `Season ${d.season}: minutes played, and the xMin given before each league match`;
    [...new Set(state.data.map((p) => p.t))].sort().forEach((t) => $('team').append(el('option', { value: t, textContent: t })));
    $('wrap').hidden = false;
    compButtons();
    render();
  }).catch(() => {
    $('error').hidden = false;
    $('error').textContent = 'The minutes test is made by the next site update.';
    $('status').textContent = '';
  });
})();
