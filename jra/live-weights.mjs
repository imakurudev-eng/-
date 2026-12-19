// Times in racecards are Japan local time. Acquisition times include their UTC offset.
export function jstDate(ms = Date.now()) {
  return new Date(ms + 9 * 3600000).toISOString().slice(0, 10);
}

export function raceStart(date, race) {
  return Date.parse(date + "T" + race.time + ":00+09:00");
}

export function officialCount(race) {
  return race.horses.filter(h => validWeight(h.hw)).length;
}

function validWeight(value) {
  return Number.isInteger(value) && value >= 340 && value <= 640;
}

// Treat an observation as one field. Never splice partial weights from different polls.
export function withWeights(race, date, feed, now = Date.now()) {
  const row = feed?.date === date && feed.races?.[race.rid];
  if (!row || !race.dcn || row.dcn !== race.dcn || row.time !== race.time || race.result ||
      !Array.isArray(row.runners) || !Array.isArray(row.scratched) || row.runners.length < 2) return race;
  const at = Date.parse(row.fetched_at);
  const start = raceStart(date, race);
  if (row.deadline && !(at < Date.parse(date + "T" + row.deadline + ":00+09:00"))) return race;
  if (!(at < start && at <= now) || jstDate(at) !== date || at <= Date.parse(race.fetched_at)) return race;

  const byNumber = new Map(race.horses.map(h => [h.u, h]));
  const out = new Map((race.scratched || []).map(h => [h.u, h]));
  const weights = new Map();
  for (const entry of row.runners) {
    if (!Array.isArray(entry) || entry.length !== 4) return race;
    const [u, hid, hw, hwd] = entry;
    if (!hid || byNumber.get(u)?.hid !== hid || weights.has(u) || out.has(u)) return race;
    if (hw !== null && !validWeight(hw)) return race;
    if (hwd !== null && (hw === null || !Number.isInteger(hwd) || Math.abs(hwd) > 150)) return race;
    weights.set(u, { hw, hwd });
  }
  const scratched = [];
  for (const entry of row.scratched) {
    if (!Array.isArray(entry)) return race;
    const [u, reason] = entry;
    const h = byNumber.get(u) || out.get(u);
    if (!h || !["取消", "除外"].includes(reason) || weights.has(u) || scratched.some(s => s.u === u)) return race;
    scratched.push({ u, name: h.name, w: h.w, reason });
  }
  if (weights.size + scratched.length !== byNumber.size + out.size) return race;
  const starters = race.horses.filter(h => weights.has(h.u));
  if (starters.length === race.horses.length && starters.some(h =>
    validWeight(h.hw) && weights.get(h.u).hw === null)) return race;

  const horses = starters.map(h => ({ ...h, ...weights.get(h.u) }));
  return { ...race, horses, scratched, fetched_at: row.fetched_at };
}
