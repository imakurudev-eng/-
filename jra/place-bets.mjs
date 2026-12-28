// 割安な複勝: place bets that promise more than the win odds say the horse is worth. No forecast of TURFRATE is used.
// The collector (scripts/jra/live_odds.py) puts the win and place odds read about 4 minutes before the close into the
// day index of the jra-odds branch. Rule, test results and limits: docs/turfrate-market.md.
import { effectiveDeadlineClock } from "./live-odds.mjs?v=20261229-1";

// Keep in step with scripts/jra/place_bets.py. The rule was fixed before the test races were read, so a new fit of
// the win forecast must not move these numbers.
const POWER = 1.04;       // Favourites win slightly more often than their share of the win pool.
const SECOND = 0.83;      // Second and third places follow the win chances to these powers.
const THIRD = 0.71;
const PAYOUT_AT = 0.269;  // The average payout lies this far above the lowest quoted odds, towards the highest.
export const MIN_VALUE = 1;
export const MAX_WIN_ODDS = 20;

const sum = values => values.reduce((total, v) => total + v, 0);

/** Chance of each horse to finish in the first `paid` places (2 or 3), from the win chances. */
export function placeChances(win, paid) {
  const second = win.map(p => p ** SECOND), third = win.map(p => p ** THIRD);
  const allSecond = sum(second), allThird = sum(third);
  const out = win.slice();
  win.forEach((p, i) => win.forEach((_, j) => {
    if (j === i) return;
    const both = p * second[j] / (allSecond - second[i]);
    out[j] += both;
    if (paid === 3) win.forEach((__, k) => {
      if (k !== i && k !== j) out[k] += both * third[k] / (allThird - third[i] - third[j]);
    });
  }));
  return out;
}

/** Chance and value of a place bet on each horse of an index row. Null unless every horse has win and place odds. */
export function placeValues(row) {
  const { horses, win_place: odds } = row ?? {};
  const n = horses?.length;
  if (!(n >= 3) || odds?.win?.length !== n || odds.place?.length !== 2 * n || ![2, 3].includes(odds.paid)) return null;
  // A horse without odds would shift the chances of all the others.
  if (![...odds.win, ...odds.place].every(x => Number.isInteger(x) && x >= 10)) return null;
  const strength = odds.win.map(x => (10 / x) ** POWER);
  const total = sum(strength);
  const chances = placeChances(strength.map(x => x / total), odds.paid);
  return horses.map((u, i) => {
    const win = odds.win[i] / 10, low = odds.place[2 * i] / 10, high = odds.place[2 * i + 1] / 10;
    const chance = chances[i], value = chance * (low + PAYOUT_AT * (high - low));
    return { u, win, low, high, chance, value, listed: value >= MIN_VALUE && win < MAX_WIN_ODDS };
  });
}

/**
 * The listed bets of the day in the index, by the time of the close, with their results as far as they are known.
 * `venues` holds the racecards of that day. A horse that did not start is refunded and counts as no bet.
 */
export function placeBets(feed, venues) {
  const bets = [];
  let races = 0, unread = 0;
  for (const [rid, row] of Object.entries(feed?.races ?? {})) {
    const values = placeValues(row);
    if (!values) {
      unread++;
      continue;
    }
    races++;
    const card = venues?.[row.venue]?.find(r => r.rid === rid);
    const result = card?.result?.starters?.length && card.result.payouts?.["複勝"]?.length ? card.result : null;
    const ran = card && new Set(result ? result.starters.map(([u]) => u) : card.horses.map(h => h.u));
    for (const v of values) {
      if (!v.listed) continue;
      const payout = result?.payouts["複勝"].find(p => p.c === String(v.u))?.p ?? 0;
      const state = ran && !ran.has(v.u) ? "refund" : !result ? "open" : payout ? "hit" : "miss";
      bets.push({
        ...v, places: row.win_place.paid, rid, venue: row.venue, number: row.number, start: row.start_time,
        deadline: row.deadline || effectiveDeadlineClock(feed.date, row.start_time),
        horse: card?.horses.find(h => h.u === v.u) ?? null, state, payout,
      });
    }
  }
  bets.sort((a, b) => a.deadline.localeCompare(b.deadline) || a.venue.localeCompare(b.venue) || a.u - b.u);
  const done = bets.filter(b => b.state === "hit" || b.state === "miss");
  return {
    day: feed?.date ?? null, races, unread, bets,
    settled: { bets: done.length, hits: done.filter(b => b.state === "hit").length, paid: sum(done.map(b => b.payout)) },
  };
}

/** All settled days: those of jra/data/place_record.json and the one on display. */
export function placeTotal(record, board) {
  const live = board?.settled.bets ? { day: board.day, ...board.settled } : null;
  const days = (record?.days ?? []).filter(d => d.day !== live?.day);
  if (live) days.push(live);
  const total = key => sum(days.map(d => d[key]));
  return { days: days.length, from: days.map(d => d.day).sort()[0] ?? null, bets: total("bets"), hits: total("hits"), paid: total("paid") };
}

// The collector reads the odds 4 minutes before the close and needs some seconds to publish them. Every look costs one
// of the 60 GitHub API calls an hour, so a race gets three at most.
const LOOKS_SEC = [215, 170, 110];

/** Milliseconds until the index may hold another race of `day`, or null when no more are expected. */
export function nextPlaceLook(feed, venues, day, now = Date.now()) {
  const known = feed?.date === day ? feed : null;
  let wait = null;
  for (const card of Object.values(venues ?? {}).flat()) {
    if (card.result || known?.races?.[card.rid]) continue;
    const clock = known?.shifted_deadlines?.[card.rid]?.deadline || effectiveDeadlineClock(day, card.time, card.deadline);
    const close = Date.parse(`${day}T${clock}:00+09:00`);
    for (const lead of LOOKS_SEC) {
      const ms = close - lead * 1000 - now;
      if (ms > 1000 && (wait === null || ms < wait)) wait = ms;
    }
  }
  return wait;
}
