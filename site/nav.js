// Site menu: one button in the header that opens a list of every page, the current one marked.
(function () {
  'use strict';
  const GROUPS = [
    ['Points', [['index.html', 'xPoints', 'Expected points by gameweek'], ['planner.html', 'Planner', 'Best transfers for your team']]],
    ['Players', [['fixtures.html', 'Fixtures', 'Every club, every competition'], ['fdr.html', 'Fixture Difficulty Rating (FDR)', 'Overall, attack and defence'], ['minutes.html', 'Minutes', 'Played minutes and xMin'],
      ['teamnews.html', 'Team news', 'Out, doubts, bans and likely XI'], ['teamodds.html', 'Team odds', 'Expected goals and clean sheets by match'], ['chances.html', 'Chance 90min', 'Goals, assists, clean sheets…'],
      ['statistics.html', 'Statistics', 'This season and the two before: points, xG, xA, DefCon, BPS…'],
      ['setpieces.html', 'Set pieces', 'Penalty, free kick and corner takers'], ['oop.html', 'OOP', 'Out of position players'],
      ['injuries.html', 'Injuries', 'Absence log']]],
    ['About', [['xpoints-final.html', 'Test: xPoints (xMin 2)', 'The xPoints table with the position model\'s minutes (xMin 2, not used for now)'], ['minute-model.html', 'Test: Minute model', 'xMin 2: who plays each place, by club (not used for now)'], ['minutetest.html', 'Test: Minute 2025-26', 'xMin against minutes played'], ['minutetest.html?season=2024-25', 'Test: Minute 2024-25', 'xMin against minutes played'], ['fhwc.html', 'Test: FH & WC', 'Best Free Hit and Wildcard teams against what they scored'], ['accuracy.html', 'Accuracy', 'Model against real results'],
      ['points.html', 'Where points come from', 'Owned players (1%+), split like Chance 90min: minutes, goals, pens, assists, clean sheets, DefCon, bonus, cards'],
      ['explain.html', 'How it works', 'The formula, step by step'], ['admin.html', 'Admin', 'Minutes and absences']]],
  ];
  const nav = document.querySelector('nav.sitenav');
  if (!nav) return;
  const herePath = location.pathname.split('/').pop() || 'index.html';
  const hereFull = herePath + location.search;
  const allHrefs = GROUPS.flatMap(([, pages]) => pages.map((x) => x[0]));
  const isHere = (href) => href === hereFull || (href === herePath && !allHrefs.includes(hereFull));
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids); return n; };

  const button = el('button', { type: 'button', className: 'menu-btn', ariaExpanded: 'false' },
    el('span', { className: 'bars', ariaHidden: 'true' }, el('i'), el('i'), el('i')), el('span', { className: 'menu-label', textContent: 'Menu' }));
  button.setAttribute('aria-controls', 'sitemenu');
  button.setAttribute('aria-expanded', 'false');
  const panel = el('div', { id: 'sitemenu', className: 'menu-panel' });
  panel.hidden = true;
  GROUPS.forEach(([title, pages]) => {
    panel.append(el('p', { className: 'menu-group', textContent: title }), el('ul', {}, ...pages.map(([href, name, desc]) => {
      const a = el('a', { href }, el('b', { textContent: name }), el('span', { textContent: desc }));
      if (isHere(href)) { a.setAttribute('aria-current', 'page'); a.className = 'current'; }
      return el('li', {}, a);
    })));
  });
  nav.replaceChildren(button, panel);

  const open = (yes) => {
    panel.hidden = !yes;
    button.setAttribute('aria-expanded', String(yes));
    nav.classList.toggle('open', yes);
    if (yes) (panel.querySelector('a.current') || panel.querySelector('a')).focus({ preventScroll: true });
  };
  button.addEventListener('click', () => open(panel.hidden));
  document.addEventListener('click', (e) => { if (!panel.hidden && !nav.contains(e.target)) open(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !panel.hidden) { open(false); button.focus(); } });
})();
