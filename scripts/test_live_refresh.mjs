import test from "node:test";
import assert from "node:assert/strict";
import { getJstDate, liveStatus, normalizeOpenApiDay, loadRaceDay, reconcileDay } from "../boatrace/live-race.mjs";
import { mergeResults, previousResults } from "../jra/live-results.mjs";

const date = getJstDate();
const racers = Object.fromEntries(Array.from({ length: 6 }, (_, i) =>
  [i+1, { number: 4001+i, entry_number: i+1, exhibition_time: 6.8, place_number: i+1 }]));
const result = { racers, payouts: { trifecta: [{ combination: "1-2-3", amount: 1800 }] } };
const race = { date, stadium_number: 2, race_number: 1, racers, closed_at: date + " 13:00:00", preview: { racers }, result };
const payload = r => ({ programs: { stadiums: { "2": { races: { "1": r } } } } });
const stamp = Date.now() - 100000;
const day = (r, offset = 0) => ({ ...normalizeOpenApiDay(payload(r), date), verified: true,
  published: new Date(stamp + offset).toISOString(), revision: String(offset) });
const first = d => d.venues["02"][0];

test("use the dated commit, avoid downloading an unchanged payload, reject wrong meeting and date", async t => {
  const sha = "a".repeat(40);
  const calls = [];
  t.mock.method(globalThis, "fetch", async url => {
    calls.push(url);
    return Response.json(url.includes("branches/gh-pages") ?
      { commit: { sha, commit: { committer: { date: new Date(stamp).toISOString() } } } } : payload(race));
  });
  const previous = await loadRaceDay(date);
  assert.equal(previous.revision, sha);
  assert.ok(calls[1].includes("/" + sha + "/docs/v1/"));
  await loadRaceDay(date, { previous, forceRefresh: true });
  assert.equal(calls.length, 3);
  for (const patch of [{ date: "1990-01-01" }, { race_number: 2 }, { stadium_number: 4 }]) {
    assert.equal(normalizeOpenApiDay(payload({ ...race, ...patch }), date), null);
  }
});

test("an outage, earlier copy, partial result or missing venue cannot erase a confirmed payout", () => {
  const previous = day(race);
  for (const next of [null, day({ ...race, result: null }, -100),
    day({ ...race, result: null }, 100), day({ ...race, result: { racers } }, 200),
    { ...day(race, 500), venues: {} }]) {
    const merged = reconcileDay(previous, next);
    assert.equal(first(merged).result.payouts.trifecta[0].amount, 1800);
    assert.ok(liveStatus(merged, first(merged), Date.now()));
  }
  const corrected = day({ ...race, result: { racers, payouts: { trifecta: [{ combination: "1-2-3", amount: 2100 }] } } }, 600);
  assert.equal(first(reconcileDay(previous, corrected)).result.payouts.trifecta[0].amount, 2100);
});

test("do not apply the previous result or preview to changed entrants", () => {
  const changed = day({ ...race, racers: { ...racers, 1: {number: 5678} } }, 500);
  const row = first(reconcileDay(day(race), changed));
  assert.equal(row.result, null);
  assert.equal(row.boats[0].previewExh, null);
  const running = day({ ...race, result: null });
  const missing = day({ ...race, result: null, preview: null }, 200);
  assert.equal(first(reconcileDay(running, missing)).preview.exhCount, 6);
  // A fixed time of the day. From 23:35 JST the later check would fall on the next day.
  const noon = Date.parse(date + "T12:00:00+09:00");
  const late = { ...running, published: new Date(noon).toISOString() };
  assert.match(liveStatus(late, first(late), noon + 25*60000), /更新待ち/);
});

const card = { rid: "202609050607", rno: 7, horses: [1,2,3,4,5].map(u => ({ u, hid: "h"+u })) };
const jday = "2026-12-20";
const program = () => ({ days: { [jday]: { "09": [structuredClone(card)] } } });
const row = { venue: "09", number: 7, fetched_at: jday+"T04:34:00Z", result: {
  result_cname: "pw01sde0109202605060720261220/00", time: "13:20",
  starters: card.horses.map(h => [h.u, h.hid]), podium: [1,2,3].map(u => ({ u, fin: u })),
  payouts: { "3連単": [{ c: "1-2-3", p: 3000 }] },
} };
const feed = data => ({ date: jday, races: { [card.rid]: data } });
const now = Date.parse(jday+"T04:40:00Z");

test("TURFRATE adds official results to the old card without changing prediction inputs", () => {
  const old = program();
  assert.equal(mergeResults(old, feed(row), jday, now), 1);
  const reload = program();
  assert.equal(mergeResults(reload, previousResults(old, jday), jday, now), 1);
  const { result, resultAt, ...inputs } = reload.days[jday]["09"][0];
  assert.deepEqual(inputs, card);
  assert.equal(result.payouts["3連単"][0].p, 3000);
  assert.equal(mergeResults(old, feed({ ...row, result: { ...row.result, payouts: {} }, fetched_at: jday+"T04:39:00Z" }), jday, now), 0);
});

test("TURFRATE rejects early, future, other-venue and mismatched results", () => {
  for (const patch of [{ fetched_at: jday+"T04:10:00Z" }, { fetched_at: jday+"T04:50:00Z" },
    { venue: "06" }, { result: { ...row.result, starters: [[1, "other"]] } },
    { result: { ...row.result, podium: [{u:1,fin:1}] } }]) {
    assert.equal(mergeResults(program(), feed({ ...row, ...patch }), jday, now), 0);
  }
});

test("an unverified Pages copy adds new evidence without downgrading old confirmed races", () => {
  const before = day({ ...race, preview: null, result: null }, 1000);
  const oldAlias = { ...day(race), verified: false, revision: null };
  const merged = reconcileDay(before, oldAlias);
  assert.equal(first(merged).preview.exhCount, 6);
  assert.equal(first(merged).result.payouts.trifecta[0].amount, 1800);
  assert.match(liveStatus(merged, first(merged), Date.now()), /予備配信/);
  assert.equal(first(reconcileDay(merged, { ...oldAlias, venues: before.venues })).result.payouts.trifecta[0].amount, 1800);
});

test("a GitHub 403 still lets the dated Pages file add a result", async t => {
  const earlier = day({ ...race, result: null });
  t.mock.method(globalThis, "fetch", async url => {
    if (url.includes("branches/gh-pages")) return new Response(null, { status: 403 });
    return Response.json(payload(race), { headers: { "last-modified": new Date(stamp + 1000).toUTCString() } });
  });
  const next = await loadRaceDay(date, { previous: earlier, forceRefresh: true });
  const merged = reconcileDay(earlier, next);
  assert.equal(first(merged).result.payouts.trifecta[0].amount, 1800);
  assert.match(liveStatus(merged, first(merged), Date.now()), /版未確認/);
});

test("scratched non-podium boats do not erase already observed results", () => {
  const prior = day(race);
  const rest = { ...racers };
  delete rest[6];
  const update = day({ ...race, racers: rest, result: null }, 5000);
  const row = first(reconcileDay(prior, update));
  assert.equal(row.scratchedRace, true);
  assert.equal(row.result.payouts.trifecta[0].amount, 1800);
});

test("quinella payouts are extracted from Open API results and retained across partial updates", () => {
  const withQuin = day({
    ...race,
    result: {
      racers,
      payouts: {
        win: [{ combination: "1", amount: 150 }],
        exacta: [{ combination: "1-2", amount: 420 }],
        quinella: [{ combination: "1=2", amount: 260 }],
        trifecta: [{ combination: "1-2-3", amount: 1800 }],
      },
    },
  });
  assert.equal(first(withQuin).result.payouts.quinella[0].combination, "1=2");
  assert.equal(first(withQuin).result.payouts.quinella[0].amount, 260);
  const missingQuin = day({
    ...race,
    result: {
      racers,
      payouts: {
        win: [{ combination: "1", amount: 150 }],
        exacta: [{ combination: "1-2", amount: 420 }],
        trifecta: [{ combination: "1-2-3", amount: 1800 }],
      },
    },
  }, 5000);
  const merged = reconcileDay(withQuin, missingQuin);
  assert.equal(first(merged).result.payouts.quinella[0].amount, 260);
});

