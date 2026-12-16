// Admin, Benchmark tab: this site against the public models on FPL Bench (fplbench.com), as FPL Bench lays it out:
// Free Hit points, RMSE and MAE (players owned by 1%+), NDCG@15 and Top 15 (every player with a fixture).
// bench.json holds FPL Bench's numbers for each gameweek (read off the site) and this site's own.
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids); return n; };
  const HIGH = { fh: true, rmse: false, mae: false, ndcg: true, top: true };
  const HELP = {
    fh: 'Before each gameweek, each source\'s predictions pick the best Free Hit-style squad (100.0m, 3 a club, captain and bench). Points are what that squad really scored. Higher is better.',
    rmse: 'Root mean squared error of predicted points, players owned by at least 1% of managers. Big misses count more. Lower is better.',
    mae: 'Mean absolute error of predicted points, players owned by at least 1% of managers. Lower is better.',
    ndcg: 'How well the predicted order ranks the gameweek\'s top 15 point scorers (every player with a fixture). 1 is a perfect order. Higher is better.',
    top: 'Share of the real top 15 point scorers that were in the predicted top 15 (every player with a fixture). Higher is better.',
  };
  let data = null;
  const state = { metric: 'fh', gw: 0, from: 1 };

  const fmt = (m, v, d = 3) => (v == null || Number.isNaN(v) ? '–' : m === 'fh' ? String(Math.round(v)) : m === 'top' && d === 3 ? `${Math.round(v * 15)}/15` : v.toFixed(d));
  const rows = () => data.providers.concat([Object.assign({ ours: true }, data.ours)]).filter((p) => Array.isArray(p[state.metric]));
  const summary = (p) => {
    const v = p[state.metric].slice(state.from - 1, data.gws);
    const s = v.reduce((a, b) => a + b, 0);
    return state.metric === 'fh' ? s : s / v.length;
  };
  const better = (a, b) => (HIGH[state.metric] ? b - a : a - b);

  function render() {
    const m = state.metric, g = state.gw;
    $('benchHelp').textContent = HELP[m];
    const list = rows().map((p) => ({ p, gwv: p[m][g - 1], sum: summary(p) })).sort((a, b) => better(a.sum, b.sum));
    const total = m === 'fh' ? 'Total' : 'Average';
    const span = state.from > 1 ? ` GW${state.from}-${data.gws}` : '';
    $('benchTable').tHead.replaceChildren(el('tr', {}, el('th', { scope: 'col', textContent: 'Rank' }), el('th', { scope: 'col', textContent: 'Provider' }),
      el('th', { scope: 'col', textContent: `GW${g}` }), el('th', { scope: 'col', textContent: total + span })));
    const gwRank = (v) => 1 + list.filter((x) => better(x.gwv, v) < 0).length;
    $('benchTable').tBodies[0].replaceChildren(...list.map((x, i) => {
      const liveFh = m === 'fh' && x.p.ours && (data.ours.liveFh || []).includes(g);
      const tr = el('tr', { className: x.p.ours ? 'bench-ours' : '' },
        el('td', { textContent: String(i + 1) }),
        el('td', { textContent: x.p.name }),
        el('td', {}, fmt(m, x.gwv), el('small', { textContent: `#${gwRank(x.gwv)}${x.p.ours ? (liveFh ? ' · live' : ' · replay') : ''}` })),
        el('td', { textContent: fmt(m, x.sum, 4) }));
      return tr;
    }));
    // every gameweek
    const gws = Array.from({ length: data.gws }, (_, i) => i + 1);
    const all = rows().sort((a, b) => better(summary(a), summary(b)));
    const best = gws.map((k) => all.map((p) => p[m][k - 1]).reduce((a, b) => (better(a, b) <= 0 ? a : b)));
    $('benchGrid').tHead.replaceChildren(el('tr', {}, el('th', { scope: 'col', textContent: 'Provider' }), ...gws.map((k) => el('th', { scope: 'col', textContent: `GW${k}` })),
      el('th', { scope: 'col', textContent: total + span })));
    $('benchGrid').tBodies[0].replaceChildren(...all.map((p) => el('tr', { className: p.ours ? 'bench-ours' : '' },
      el('th', { scope: 'row', textContent: p.name }),
      ...gws.map((k) => {
        const v = p[m][k - 1];
        const td = el('td', { className: v === best[k - 1] ? 'bench-best' : '' }, fmt(m, v));
        if (p.ours) td.append(el('small', { textContent: `#${1 + all.filter((q) => better(q[m][k - 1], v) < 0).length}` }));
        return td;
      }),
      el('td', { textContent: fmt(m, summary(p), 4) }))));
  }

  function setup() {
    const opts = (id, first) => $(id).replaceChildren(...Array.from({ length: data.gws }, (_, i) => el('option', { value: String(i + 1), textContent: i === 0 && first ? first : `GW${i + 1}` })));
    opts('benchGw');
    opts('benchFrom', 'Full season');
    Array.from($('benchFrom').options).forEach((o, i) => { if (i) o.textContent = `From GW${i + 1}`; });
    state.gw = data.gws;
    $('benchGw').value = String(state.gw);
    const live = (data.ours.liveFh || []).map((g) => `GW${g}`).join(' and ');
    $('benchNote').textContent = `Other models: FPL Bench (fplbench.com), read on ${data.fetched}; each gameweek is worked out from its "From gameweek" totals and averages, so RMSE, MAE and NDCG may be off by about 0.005. This site: Free Hit ${live ? `${live} as picked before the deadline, the rest ` : ''}from replays (today's formulas, only what was known before each deadline, today's prices); the other measures from replays for every gameweek. FPL Bench collects each model's predictions within 24 hours of the deadline.`;
    $('benchMetric').addEventListener('change', (e) => { state.metric = e.target.value; render(); });
    $('benchGw').addEventListener('change', (e) => { state.gw = +e.target.value; render(); });
    $('benchFrom').addEventListener('change', (e) => { state.from = +e.target.value; render(); });
    $('benchPick').addEventListener('submit', (e) => e.preventDefault());
    render();
  }

  window.loadBench = function () {
    if (data) return;
    fetch('bench.json', { cache: 'no-cache' }).then((r) => r.json()).then((d) => { data = d; setup(); })
      .catch(() => { $('benchNote').textContent = 'Could not load bench.json.'; });
  };
})();
