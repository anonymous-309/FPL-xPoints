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
  const state = { metric: 'fh', from: 1, to: 1 };

  const fmt = (m, v, d = 3) => (v == null || Number.isNaN(v) ? '–' : m === 'fh' ? String(Math.round(v)) : m === 'top' && d === 3 ? `${Math.round(v * 15)}/15` : v.toFixed(d));
  // a provider is ranked only if it has every gameweek of the range (some joined FPL Bench mid-season)
  const rows = () => data.providers.concat([Object.assign({ ours: true }, data.ours)]).filter((p) => Array.isArray(p[state.metric])
    && p[state.metric].slice(state.from - 1, state.to).length === state.to - state.from + 1 && p[state.metric].slice(state.from - 1, state.to).every((v) => v != null));
  const summary = (p) => {
    const v = p[state.metric].slice(state.from - 1, state.to);
    const s = v.reduce((a, b) => a + b, 0);
    return state.metric === 'fh' ? s : s / v.length;
  };
  const better = (a, b) => (HIGH[state.metric] ? b - a : a - b);

  function render() {
    const m = state.metric;
    $('benchHelp').textContent = HELP[m];
    const total = m === 'fh' ? 'Total' : 'Average';
    const span = state.from === state.to ? ` GW${state.from}` : ` GW${state.from}-${state.to}`;
    const list = rows().map((p) => ({ p, sum: summary(p) })).sort((a, b) => better(a.sum, b.sum));
    $('benchTable').tHead.replaceChildren(el('tr', {}, el('th', { scope: 'col', textContent: 'Rank' }), el('th', { scope: 'col', textContent: 'Provider' }),
      el('th', { scope: 'col', textContent: total + span })));
    $('benchTable').tBodies[0].replaceChildren(...list.map((x, i) => el('tr', { className: x.p.ours ? 'bm-ours' : '' },
      el('td', {}, i < 3 ? el('span', { className: `medal m${i + 1}`, textContent: String(i + 1) }) : String(i + 1)), el('td', { textContent: x.p.name }), el('td', { textContent: fmt(m, x.sum, 4) }))));
    // every gameweek in the range
    const gws = Array.from({ length: state.to - state.from + 1 }, (_, i) => state.from + i);
    const all = list.map((x) => x.p);
    const best = gws.map((k) => all.map((p) => p[m][k - 1]).reduce((a, b) => (better(a, b) <= 0 ? a : b)));
    $('benchGrid').tHead.replaceChildren(el('tr', {}, el('th', { scope: 'col', textContent: 'Provider' }), ...gws.map((k) => el('th', { scope: 'col', textContent: `GW${k}` })),
      el('th', { scope: 'col', textContent: total + span })));
    const live = data.ours.liveFh || [];
    $('benchGrid').tBodies[0].replaceChildren(...all.map((p) => el('tr', { className: p.ours ? 'bm-ours' : '' },
      el('th', { scope: 'row', textContent: p.name }),
      ...gws.map((k, j) => {
        const v = p[m][k - 1];
        const td = el('td', { className: v === best[j] ? 'bm-best' : '' }, fmt(m, v));
        if (p.ours) td.append(el('small', { textContent: `#${1 + all.filter((q) => better(q[m][k - 1], v) < 0).length}${m === 'fh' && live.includes(k) ? ' · live' : ''}` }));
        return td;
      }),
      el('td', { textContent: fmt(m, summary(p), 4) }))));
  }

  function setup() {
    const opts = (id) => $(id).replaceChildren(...Array.from({ length: data.gws }, (_, i) => el('option', { value: String(i + 1), textContent: `GW${i + 1}` })));
    opts('benchFrom');
    opts('benchTo');
    // default range: the gameweeks FPL Bench has for most models (this site may already have a newer one)
    state.to = Math.min(data.gws, Math.max(...data.providers.map((p) => (p.rmse || []).length)) || data.gws);
    $('benchTo').value = String(state.to);
    const live = (data.ours.liveFh || []).map((g) => `GW${g}`).join(' and ');
    $('benchNote').textContent = `Other models: FPL Bench (fplbench.com), read on ${data.fetched}; ${data.exact ? 'each model\'s own numbers for each gameweek, as FPL Bench\'s page carries them. ' : 'each gameweek is worked out from its "From gameweek" totals and averages, so RMSE, MAE and NDCG may be off by about 0.005. '}This site: Free Hit ${live ? `${live} as picked before the deadline, the rest ` : ''}from replays (today's formulas, only what was known before each deadline, today's prices); the other measures from replays for every gameweek. FPL Bench collects each model's predictions within 24 hours of the deadline.`;
    $('benchMetric').addEventListener('change', (e) => { state.metric = e.target.value; render(); });
    $('benchFrom').addEventListener('change', (e) => { state.from = +e.target.value; if (state.to < state.from) { state.to = state.from; $('benchTo').value = String(state.to); } render(); });
    $('benchTo').addEventListener('change', (e) => { state.to = +e.target.value; if (state.from > state.to) { state.from = state.to; $('benchFrom').value = String(state.from); } render(); });
    $('benchPick').addEventListener('submit', (e) => e.preventDefault());
    render();
  }

  // the replay run the Update button starts (public: no token needed)
  window.benchRunState = function () {
    const repo = window.benchRepo || 'anonymous-309/FPL-xPoints';
    fetch(`https://api.github.com/repos/${repo}/actions/workflows/replay.yml/runs?per_page=1`, { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then((j) => {
      const run = j && j.workflow_runs && j.workflow_runs[0];
      if (!run) return;
      const t = new Date(run.created_at).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' });
      if (run.status !== 'completed') $('benchStatus').textContent = `Running since ${t} (about 40 minutes in all). Reopen this tab when it is done.`;
      else if (run.conclusion !== 'success') $('benchStatus').textContent = `The last run (${t}) did not finish (${run.conclusion}). Press Update to try again.`;
    }).catch(() => {});
  };

  window.loadBench = function () {
    window.benchRunState();
    if (data) return;
    // the repo's copy first: the button's run saves it there, and the site's own copy only follows at the next update
    const repo = window.benchRepo || 'anonymous-309/FPL-xPoints';
    fetch(`https://raw.githubusercontent.com/${repo}/main/site/bench.json?t=${Date.now()}`, { cache: 'no-store' }).then((r) => (r.ok ? r.json() : Promise.reject()))
      .catch(() => fetch('bench.json', { cache: 'no-cache' }).then((r) => r.json()))
      .then((d) => {
        data = d;
        const u = d.ours.updated ? new Date(d.ours.updated.replace('Z', ':00Z')).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' }) : null;
        $('benchState').textContent = u ? `This site's numbers: GW${d.ours.updatedGws}, worked out ${u} with that day's formulas.` : 'This site\'s numbers: from replays before 25 Dec 2026 (older formulas).';
        setup();
      })
      .catch(() => { $('benchNote').textContent = 'Could not load bench.json.'; });
  };
})();
