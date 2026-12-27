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
// Only a later observation replaces the card, unless `olderCard` says that the card's own contents are older.
export function withWeights(race, date, feed, now = Date.now(), olderCard = false) {
  const row = feed?.date === date && feed.races?.[race.rid];
  if (!row || !race.dcn || row.dcn !== race.dcn || race.result ||
      !Array.isArray(row.runners) || !Array.isArray(row.scratched) || row.runners.length < 2) return race;
  const at = Date.parse(row.fetched_at);
  // A time correction must refer to the original racecard we are displaying.
  const programTime = race.programTime ?? race.time;
  if (row.time !== race.time && row.time !== programTime && row.previous_time !== programTime) return race;
  const start = raceStart(date, row);
  if (row.deadline && !(at < Date.parse(date + "T" + row.deadline + ":00+09:00"))) return race;
  if (!(at < start && at <= now) || jstDate(at) !== date) return race;
  if (!olderCard && at <= Date.parse(race.fetched_at)) return race;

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

  // The same page shows the win odds. Take them only for the whole field and only when they are newer.
  const oddsAt = row.odds_at ?? row.fetched_at;
  const market = new Map(row.runners.map(([u], i) => [u, row.market?.[i]]));
  const priced = (olderCard || !(Date.parse(race.odds_at) >= Date.parse(oddsAt))) &&
    starters.every(h => market.get(h.u)?.[0] >= 1);
  const horses = starters.map(h => {
    const next = { ...h, ...weights.get(h.u) };
    if (priced) [next.odds, next.pop] = market.get(h.u);
    return next;
  });
  const update = { horses, scratched, time: row.time, programTime, fetched_at: row.fetched_at };
  if (priced) update.odds_at = oddsAt;
  return { ...race, ...update };
}

// JRA serves copies of one page whose contents can differ in age by half an hour. A card without weights or
// a scratch which an earlier reading already had is an older copy, although it was fetched later.
function isOlderCopy(race, row) {
  return Array.isArray(row?.runners) && Array.isArray(row.scratched) && (
    row.scratched.length > (race.scratched?.length || 0) ||
    row.runners.filter(r => validWeight(r?.[2])).length > officialCount(race));
}

// Keep a single validated version of each race for the selector and the simulator.
// Replace array entries, leaving any object currently being edited intact.
export function updateWeights(program, feed, now = Date.now()) {
  const date = jstDate(now);
  if (feed?.date !== date || !feed.races) return;
  for (const races of Object.values(program?.days?.[date] || {})) {
    for (const [index, race] of races.entries()) {
      races[index] = withWeights(race, date, feed, now, isOlderCopy(race, feed.races[race.rid]));
    }
  }
}

export function cardWeights(program, date) {
  const races = {};
  for (const list of Object.values(program?.days?.[date] || {})) {
    for (const r of list) {
      if (!r.fetched_at || r.result) continue;
      races[r.rid] = {
        dcn: r.dcn, time: r.time, previous_time: r.programTime, fetched_at: r.fetched_at,
        runners: r.horses.map(h => [h.u, h.hid, h.hw, h.hwd]),
        ...(r.odds_at && { odds_at: r.odds_at, market: r.horses.map(h => [h.odds, h.pop]) }),
        scratched: (r.scratched || []).map(s => [s.u, s.reason]),
      };
    }
  }
  return { date, races };
}

// A full Pages reload can lag the dedicated feed or omit a previously confirmed value.
export function keepConfirmedWeights(previous, current, now = Date.now()) {
  updateWeights(current, cardWeights(previous, jstDate(now)), now);
}

export function effectiveWeight(horse, override) {
  const hw = override?.hw ?? horse.hw;
  // The official delta refers to the official weight only.
  const hwd = override?.hwd ?? (hw === horse.hw ? horse.hwd : null);
  return { hw, hwd };
}

// A successful HTTP response does not necessarily contain new predictions.
export function refreshMessage(previous, current, cardsChanged, feedOK) {
  if (!current) return cardsChanged ? "出馬表を更新" : "出馬表に変更なし";
  const same = previous?.rid === current.rid;
  const changed = same && (
    current.time !== previous.time || current.horses.length !== previous.horses.length ||
    current.horses.some((h, i) => ["u", "hid", "hw", "hwd"].some(k => h[k] !== previous.horses[i][k])));
  const label = changed ? "出走情報・馬体重を反映" :
    same && current.odds_at && current.odds_at !== previous.odds_at ? "単勝オッズを更新" :
    cardsChanged ? "出馬表を更新" : "出馬表・馬体重に変更なし";
  if (!feedOK) return (changed || cardsChanged ? label + "・" : "") + "馬体重の配信未確認";
  return label + "（" + officialCount(current) + "/" + current.horses.length + "頭）";
}
