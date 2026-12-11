// Team odds > Steps: how one team's expected goals and clean sheet chance for a match are worked out, written out in
// full sentences with the real numbers (team_steps.json, written with the site).
(function () {
  'use strict';
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids.filter((k) => k !== null && k !== undefined && k !== '')); return n; };
  const n2 = (x) => (x === null || x === undefined || Number.isNaN(x) ? '-' : Number(x).toFixed(2).replace('.', ','));
  const n3 = (x) => Number(x).toFixed(3).replace('.', ',');
  const pct = (x) => `${(x * 100).toFixed(1).replace('.', ',')}%`;
  let data = null;
  let pick = null;
  const h = (t) => el('h3', { textContent: t });
  const p = (t) => el('p', { textContent: t });
  const f = (t) => el('p', { className: 'steps-formula', textContent: t });
  const sec = (...kids) => el('section', { className: 'acc-card steps' }, ...kids);

  // the made-up matches of a team, in words
  function fakeText(T, S, kind) {
    if (T.promoted) {
      return `${T.name} là đội mới lên hạng: dữ liệu Premier League cũ bị xoá. Đội có ${S.promotedK} trận ảo xếp trước trận thật đầu tiên, ` +
        `mỗi trận ảo ở mức của một đội lên hạng trung bình (tấn công ${n2(T.beliefAtt)} lần, phòng ngự để thủng ${n2(T.beliefDef)} lần trung bình giải). ` +
        `Trận ảo cũng giảm trọng số như trận thật, và cứ ${S.promotedKStep} trận thật thì bỏ 1 trận ảo cũ nhất. Sau ${Math.round(T.played)} trận, số trận ảo còn lại nặng bằng ${n2(T.fakeX)} trận.`;
    }
    return `${T.name} không phải đội mới lên hạng, nên có ${n2(S.kTeam)} trận ảo trong phần bàn thắng kỳ vọng và ${n2(S.kTeamGoals)} trận ảo trong phần bàn thắng thật, ` +
      `mỗi trận ảo ở đúng mức trung bình giải (1,00). Trận ảo này không giảm theo thời gian; nó kéo nhẹ mọi đội về gần mức trung bình.`;
  }

  // one rating written out: real part, made-up part, result
  function ratingLines(T, kind) {
    const att = kind === 'att';
    const word = att ? 'ghi' : 'để thủng';
    const lvl = T.promoted ? (att ? T.beliefAtt : T.beliefDef) : 1;
    const lines = [];
    const xgOnly = T.promoted && (data.settings || {}).promotedXgOnly;
    [['xg', 'bàn thắng kỳ vọng', att ? T.sumXg : T.sumXga, T.fakeX, T.leagueXg, att ? T.att : T.def],
      ['g', 'bàn thắng thật', att ? T.sumGf : T.sumGa, T.fakeG, T.leagueGoals, att ? T.attG : T.defG]].forEach(([kind, name, sum, k, lg, out]) => {
      if (kind === 'g' && xgOnly) {
        lines.push(p(`${T.name} là đội mới lên hạng nên chỉ dùng bàn thắng kỳ vọng: với ít trận, số bàn thật dao động quá mạnh. Con số theo bàn thật lấy bằng con số theo bàn thắng kỳ vọng, ${n2(out)}.`));
        return;
      }
      const real = T.realWeight > 0 ? sum / T.realWeight : null;
      lines.push(p(`Tính theo ${name}: riêng phần thật, ${T.name} ${word} ${n2(sum)} ÷ ${n2(T.realWeight)} = ${n2(real)} mỗi trận, bằng ${n2(real !== null ? real / lg : null)} lần trung bình giải (chưa tính trận ảo). Cộng thêm trận ảo:`));
      lines.push(f(`(${n2(sum)} + ${n2(k)} trận ảo × mức ${n2(lvl)} × trung bình giải ${n2(lg)}) ÷ (${n2(T.realWeight)} trận thật + ${n2(k)} trận ảo) ÷ ${n2(lg)} = ${n2(out)}`));
    });
    return lines;
  }

  function render(box, gw) {
    if (!data) {
      box.replaceChildren(el('p', { className: 'meta', textContent: 'Đang tải' }));
      fetch('team_steps.json', { cache: 'no-cache' }).then((r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
        .then((d) => { data = d; render(box, gw); })
        .catch((e) => box.replaceChildren(el('p', { className: 'error', textContent: `Không tải được dữ liệu (${e.message}).` })));
      return;
    }
    const ms = data.matches.filter((m) => String(m.gw) === String(gw));
    const teams = [...new Set(ms.map((m) => m.team))].sort();
    if (!teams.length) { box.replaceChildren(el('p', { className: 'meta', textContent: `Không có trận nào ở GW${gw}.` })); return; }
    if (!teams.includes(pick)) pick = teams.includes('Hull City') ? 'Hull City' : teams[0];
    const sel = el('select', { onchange: (e) => { pick = e.target.value; render(box, gw); } }, ...teams.map((t) => el('option', { value: t, textContent: t, selected: t === pick })));
    const w = data.mixGoals;
    const c = data.conc || {};
    const S = data.settings || {};
    const out = [el('label', { className: 'steps-pick' }, 'Đội ', sel)];
    ms.filter((m) => m.team === pick).forEach((m) => {
      const T = Object.assign({ name: m.team }, data.teams[m.team] || {});
      const O = Object.assign({ name: m.opp }, data.teams[m.opp] || {});
      const back = data.matches.find((x) => x.gw === m.gw && x.team === m.opp && x.opp === m.team);
      const defMix = m.defG ** w * m.defX ** (1 - w);
      const attMix = m.oppAttG ** w * m.oppAttX ** (1 - w);
      const base = Math.exp(c.a || 0);
      const fd = defMix ** (c.def || 0);
      const fa = attMix ** (c.att || 0);
      const fh = Math.exp((c.home || 0) * (m.home ? 1 : 0));
      const lam = base * fd * fa * fh;
      const decay = 0.5 ** (1 / S.halfLife);
      out.push(el('h2', { textContent: `GW${m.gw}: ${m.team} gặp ${m.opp} (${m.home ? 'sân nhà' : 'sân khách'})` }),
        sec(h('Bước 0. Những con số dùng chung'),
          p(`Trung bình giải: một đội ghi ${n2(T.leagueGoals)} bàn thật và ${n2(T.leagueXg)} bàn thắng kỳ vọng mỗi trận. Ở cấp cả giải, trung bình tấn công và phòng ngự bằng nhau.`),
          p(`Mỗi đội dùng tối đa ${S.history} trận gần nhất. Trận càng cũ càng được tính nhẹ: mỗi trận lùi về quá khứ nhân thêm ${n3(decay)}, nên trận cách ${S.halfLife} trận chỉ còn tính một nửa.`),
          S.npXg ? p(`Bàn thắng kỳ vọng ở đây là trung bình của xG đầy đủ và xG không tính penalty (npxG): mỗi quả penalty chỉ được tính ${n2(0.79 * (1 - S.npXg))} thay vì 0,79, để may rủi được hay không được hưởng penalty ảnh hưởng ít hơn. Penalty trung bình của cả giải vẫn được cộng lại qua mức gốc ở bước 4.`) : null,
          p(`${T.name} đã đá ${Math.round(T.played)} trận mùa này; tính cả trọng số, số trận thật của ${T.name} bằng ${n2(T.realWeight)} trận.`),
          T.adjusted ? p(`Vì ${T.name} chưa đá đủ ${S.adjustUntil} trận mùa này, mỗi trận mùa này được chuẩn hoá trước: số bàn trong trận được chia cho sức mạnh của đối thủ trước trận đó và hệ số sân nhà hoặc sân khách, để một chuỗi trận gặp đối thủ mạnh không làm đội bị đánh giá thấp.`) : null),
        sec(h(`Bước 1. Sức phòng ngự của ${m.team}`),
          p('Kết quả là số lần so với trung bình giải: 1,00 là bằng trung bình, lớn hơn 1 là để thủng nhiều hơn trung bình.'),
          p(fakeText(T, S, 'def')),
          p('Công thức: (tổng số thủng của phần thật + số trận ảo × mức trận ảo × trung bình giải) ÷ (số trận thật + số trận ảo) ÷ trung bình giải.'),
          ...ratingLines(T, 'def')),
        sec(h(`Bước 2. Sức tấn công của ${m.opp}`),
          p('Tính giống bước 1, nhưng dùng số bàn đối thủ ghi được. Lớn hơn 1 là ghi nhiều hơn trung bình.'),
          p(fakeText(O, S, 'att')),
          ...ratingLines(O, 'att')),
        sec(h('Bước 3. Trộn bàn thật và bàn thắng kỳ vọng'),
          p(`Mỗi sức mạnh có hai con số (theo bàn thật và theo bàn thắng kỳ vọng). Hai số được gộp lại với ${Math.round(w * 100)}% dựa vào bàn thật và ${Math.round((1 - w) * 100)}% dựa vào bàn thắng kỳ vọng. Vì mô hình làm việc với tỉ số, phép trộn là nhân lũy thừa:`),
          (T.promoted || O.promoted) && (S.promotedXgOnly) ? p(`Với đội mới lên hạng (${[T, O].filter((x) => x.promoted).map((x) => x.name).join(', ')}), hai con số bằng nhau nên kết quả chính là con số theo bàn thắng kỳ vọng.`) : null,
          f(`Phòng ngự ${m.team} = (${n2(m.defG)} mũ ${n2(w)}) × (${n2(m.defX)} mũ ${n2(1 - w)}) = ${n3(defMix)}`),
          f(`Tấn công ${m.opp} = (${n2(m.oppAttG)} mũ ${n2(w)}) × (${n2(m.oppAttX)} mũ ${n2(1 - w)}) = ${n3(attMix)}`)),
        sec(h(`Bước 4. Số bàn ${m.team} dự kiến để thủng`),
          p(`Một mô hình hồi quy Poisson học từ các trận đã đá cho công thức: số bàn để thủng = mức gốc × (phòng ngự mũ ${n2(c.def)}) × (tấn công đối thủ mũ ${n2(c.att)}) × hệ số sân.`),
          p(`Mức gốc ${n3(base)}: số bàn một đội phòng ngự trung bình để thủng khi đá sân khách gặp một đội tấn công trung bình. Hệ số sân: 1 khi đá sân khách, ${n3(Math.exp(c.home || 0))} khi đá sân nhà.`),
          f(`${n3(base)} × (${n3(defMix)} mũ ${n2(c.def)}) × (${n3(attMix)} mũ ${n2(c.att)}) × ${n3(fh)} = ${n3(base)} × ${n3(fd)} × ${n3(fa)} × ${n3(fh)} = ${n2(lam)}`),
          Math.abs(lam - m.conc) > 0.03 ? p(`(Số trên trang là ${n2(m.conc)}; chênh lệch nhỏ do làm tròn.)`) : null),
        sec(h('Bước 5. Tỉ lệ giữ sạch lưới'),
          p('Số bàn thua trong một trận được coi là ngẫu nhiên theo phân phối Poisson, nên xác suất không thủng bàn nào là e mũ (trừ số bàn dự kiến để thủng), với e = 2,718.'),
          f(`2,718 mũ (−${n2(m.conc)}) = ${pct(m.cs)}`)),
        sec(h(`Bước 6. Số bàn ${m.team} dự kiến ghi`),
          p(`Bằng số bàn ${m.opp} dự kiến để thủng trong cùng trận: làm lại bước 1 đến bước 4 nhưng đổi vai (phòng ngự của ${m.opp}, tấn công của ${m.team}).`),
          f(`${m.team} dự kiến ghi ${back ? n2(back.conc) : '-'} bàn`)));
    });
    box.replaceChildren(...out);
  }
  window.TeamSteps = { render };
})();
