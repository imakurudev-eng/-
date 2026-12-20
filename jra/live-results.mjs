// Only add results to the display card. Never modify the racecard snapshot or model inputs.
export function mergeResults(program, feed, day, now = Date.now()) {
  if (!feed || feed.date !== day || !feed.races) return 0;
  let changes = 0;
  for (const [venue, cards] of Object.entries(program?.days?.[day] || {})) {
    for (const card of cards) {
      const row = feed.races[card.rid];
      if (row?.venue !== venue || row.number !== card.rno) continue;
      const r = row.result;
      const stamp = Date.parse(row.fetched_at);
      const id = /^pw01sde\d{2}(\d{2})(\d{4})(\d{6})(\d{8})\/[0-9a-f]{2}$/i.exec(r?.result_cname);
      if (!id || id[1] !== venue || id[2] + id[1] + id[3] !== card.rid || id[4] !== day.replaceAll("-", "") ||
          !/^\d\d:\d\d$/.test(r.time) || !(Date.parse(day + "T" + r.time + ":00+09:00") <= stamp && stamp <= now) ||
          !Array.isArray(r.starters) || !Array.isArray(r.podium) || r.podium.length < 3) continue;
      const field = new Map(card.horses.map(h => [h.u, h.hid]));
      const seen = new Set();
      if (r.starters.some(pair => !Array.isArray(pair) || !pair[1] || field.get(pair[0]) !== pair[1] ||
          seen.has(pair[0]) || !seen.add(pair[0]))) continue;
      if (r.podium.some((p, i) => !p || !seen.delete(p.u) || !Number.isInteger(p.fin) || p.fin < 1 ||
          p.fin > 3 || (p.fin !== i + 1 && p.fin !== r.podium[i - 1]?.fin))) continue;
      if (card.result && stamp <= Date.parse(card.resultAt || card.fetched_at)) continue;
      if (card.result && !r.payouts?.["3連単"]?.length && card.result.payouts?.["3連単"]?.length &&
          JSON.stringify(card.result.podium) === JSON.stringify(r.podium)) continue;
      if (JSON.stringify(card.result) !== JSON.stringify(r)) changes++;
      card.result = r;
      card.resultAt = row.fetched_at;
    }
  }
  return changes;
}

export function previousResults(program, day) {
  const races = {};
  for (const [venue, cards] of Object.entries(program?.days?.[day] || {})) {
    for (const r of cards) if (r.result) {
      races[r.rid] = { venue, number: r.rno, result: r.result, fetched_at: r.resultAt || r.fetched_at };
    }
  }
  return { date: day, races };
}
