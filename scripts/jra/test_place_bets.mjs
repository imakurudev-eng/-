import assert from "node:assert/strict";
import test from "node:test";
import { nextPlaceLook, placeBets, placeChances, placeTotal, placeValues } from "../../jra/place-bets.mjs";
import { rankDistribution } from "../../jra/race-model.mjs";

const DAY = "2026-12-27";
const NUMBERS = [1, 2, 3, 5, 6, 7, 8, 9];
// The favourite 5 pays too little, 2 and 7 pay enough, and 9 does too but its win odds are above the limit.
const WIN = [84, 61, 150, 21, 95, 110, 400, 310];
const PLACE = [16, 24, 24, 31, 27, 42, 10, 11, 17, 26, 36, 52, 60, 100, 98, 140];
const row = (extra = {}) => ({
  venue: "06", number: 11, horses: NUMBERS, start_time: "15:40", deadline: "15:39",
  win_place: { odds_updated: "15:35", paid: 3, win: WIN, place: PLACE }, ...extra,
});
const card = (rid, result = null, extra = {}) => ({
  rid, rno: Number(rid.slice(-2)), time: "15:40", deadline: null, result,
  horses: NUMBERS.map((u, i) => ({ u, w: i + 1, name: `ウマ${u}` })), ...extra,
});
const result = (places, starters = NUMBERS) => ({
  starters: starters.map(u => [u, `h${u}`]), payouts: { 複勝: places.map(([u, p]) => ({ c: String(u), p, pop: 1 })) },
});
const listed = values => values.filter(v => v.listed).map(v => v.u);

test("the chances are those of the ticket forecast for the same win chances", () => {
  const win = [.05, .4, .2, .02, .13, .2];
  const none = win.map(() => 0);
  const heads = [[.83, 0, 0, 0, 0, 0, 0, 0], [.71, 0, 0, 0, 0, 0, 0, 0, 0, 0]];
  const expected = rankDistribution(none, none, none, win, none, none, heads, false);
  for (const [paid, wanted] of [[2, expected.top2], [3, expected.top3]]) {
    const chances = placeChances(win, paid);
    assert.ok(Math.abs(chances.reduce((a, b) => a + b) - paid) < 1e-12);
    chances.forEach((p, i) => assert.ok(Math.abs(p - wanted[i]) < 1e-12, `${paid}: ${p} != ${wanted[i]}`));
  }
});

test("a bet is listed when the place odds pay more than the win odds ask for", () => {
  const values = placeValues(row());
  assert.deepEqual(listed(values), [2, 7]);
  const [seven, nine] = [5, 7].map(i => values[i]);
  assert.deepEqual([seven.u, seven.win, seven.low, seven.high], [7, 11, 3.6, 5.2]);
  assert.ok(Math.abs(seven.value - seven.chance * (3.6 + .269 * 1.6)) < 1e-12);
  assert.ok(nine.value >= 1 && nine.win === 31, "only the limit on the win odds keeps 9 away");
  // Two paid places: the same odds are worth less.
  const two = placeValues(row({ win_place: { ...row().win_place, paid: 2 } }));
  assert.ok(two.every((v, i) => v.chance < values[i].chance));
  assert.deepEqual(listed(two), []);
});

test("a race with a gap in the odds has no list", () => {
  const odds = row().win_place;
  const bad = {
    "not saved": undefined, "a horse without win odds": { ...odds, win: [0, ...WIN.slice(1)] },
    "a horse without place odds": { ...odds, place: [...PLACE.slice(0, -2), 0, 0] },
    "one number short": { ...odds, place: PLACE.slice(1) }, "another field": { ...odds, win: WIN.slice(1), place: PLACE.slice(2) },
    "paid places unknown": { ...odds, paid: undefined }, "text": { ...odds, win: WIN.map(String) },
  };
  for (const [name, win_place] of Object.entries(bad)) assert.equal(placeValues(row({ win_place })), null, name);
  assert.equal(placeValues(null), null);
});

test("the day's bets carry their results, and only settled ones count", () => {
  const early = { start_time: "10:05", deadline: "10:04" };
  const feed = { date: DAY, races: {
    r11: row(), r01: row({ number: 1, ...early }), r02: row({ number: 2, start_time: "10:35", deadline: "10:34" }),
    r03: row({ number: 3, start_time: "11:05", deadline: "11:04" }), h01: row({ venue: "09", number: 1, ...early }),
    r04: row({ number: 4, win_place: undefined }),
  } };
  const venues = { "06": [
    card("r01", result([[7, 330], [5, 110], [1, 190]])),              // 7 hit, 2 did not.
    card("r02", result([[2, 260], [5, 100], [1, 180]], NUMBERS.filter(u => u !== 7))), // 7 never started.
    card("r03"), card("r04"), card("r11", null, { horses: card("r11").horses.filter(h => h.u !== 2) }), // 2 was withdrawn.
  ], "09": [card("h01", { starters: [], payouts: {} })] };            // A result without payouts is not one yet.
  const board = placeBets(feed, venues);
  assert.deepEqual(board.bets.map(b => [b.rid, b.u, b.state, b.payout]), [
    ["r01", 2, "miss", 0], ["r01", 7, "hit", 330], ["h01", 2, "open", 0], ["h01", 7, "open", 0],
    ["r02", 2, "hit", 260], ["r02", 7, "refund", 0], ["r03", 2, "open", 0], ["r03", 7, "open", 0],
    ["r11", 2, "refund", 0], ["r11", 7, "open", 0],
  ]);
  assert.deepEqual([board.day, board.races, board.unread], [DAY, 5, 1]);
  assert.deepEqual(board.settled, { bets: 3, hits: 2, paid: 590 });
  const { horse, places, start, deadline } = board.bets[1];
  assert.deepEqual([horse.name, places, start, deadline], ["ウマ7", 3, "10:05", "10:04"]);

  // Without its racecard a race can be shown, but not settled.
  assert.deepEqual(placeBets({ date: DAY, races: { r11: row() } }, {}).bets.map(b => [b.horse, b.state]), [[null, "open"], [null, "open"]]);
  assert.deepEqual(placeBets(null, undefined), { day: null, races: 0, unread: 0, bets: [], settled: { bets: 0, hits: 0, paid: 0 } });

  // The day on display replaces its own line of the record.
  const record = { days: [{ day: "2026-12-26", races: 24, bets: 10, hits: 5, paid: 1100 }, { day: DAY, races: 1, bets: 1, hits: 0, paid: 0 }] };
  assert.deepEqual(placeTotal(record, board), { days: 2, from: "2026-12-26", bets: 13, hits: 7, paid: 1690 });
  assert.deepEqual(placeTotal(record, placeBets(null)), { days: 2, from: "2026-12-26", bets: 11, hits: 5, paid: 1100 });
  assert.deepEqual(placeTotal(null, placeBets(null)), { days: 0, from: null, bets: 0, hits: 0, paid: 0 });
});

test("the index is asked again when the next race is due, three times at most", () => {
  const at = clock => Date.parse(`${DAY}T${clock}+09:00`);
  const venues = { "06": [card("r10", null, { time: "15:00" }), card("r11")], "09": [card("h11", null, { time: "15:30", deadline: "15:28" })] };
  const wait = (clock, feed = { date: DAY, races: {} }, cards = venues) => {
    const ms = nextPlaceLook(feed, cards, DAY, at(clock));
    return ms === null ? null : new Date(at(clock) + ms + 9 * 3600000).toISOString().slice(11, 19);
  };
  assert.equal(wait("14:00:00"), "14:55:25");                          // 215 s before 14:59.
  assert.equal(wait("14:55:25"), "14:56:10");
  assert.equal(wait("14:56:10"), "14:57:10");
  assert.equal(wait("14:57:10"), "15:24:25");                          // Given up. The next race closes at 15:28.
  assert.equal(wait("14:55:26", { date: DAY, races: { r10: {} } }), "15:24:25");
  // Last week's index says nothing about today, and a moved start is followed.
  assert.equal(wait("14:00:00", { date: "2026-12-20", races: { r10: {} } }), "14:55:25");
  assert.equal(wait("14:00:00", null), "14:55:25");
  assert.equal(wait("14:00:00", { date: DAY, races: {}, shifted_deadlines: { r10: { deadline: "15:09" } } }), "15:05:25");
  assert.equal(wait("15:37:30"), null);
  assert.equal(wait("14:00:00", null, { "06": [card("r10", result([[5, 110]]))] }), null);
  assert.equal(nextPlaceLook(null, undefined, DAY, at("14:00:00")), null);
});
