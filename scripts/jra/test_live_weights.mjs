import assert from "node:assert/strict";
import test from "node:test";
import { effectiveWeight, jstDate, keepConfirmedWeights, updateWeights, withWeights } from "../../jra/live-weights.mjs";

const date = "2026-12-20";
const now = Date.parse("2026-12-20T06:00:00Z");
const horses = [1, 2, 3].map(u => ({ u, hid: "horse" + u, name: "馬" + u, hw: null, hwd: null }));
const race = { rid: "202606050611", dcn: "card", time: "15:20", horses };
const row = {
  dcn: race.dcn, time: race.time, fetched_at: "2026-12-20T05:42:00Z",
  runners: [[1, "horse1", 460, null], [2, "horse2", 520, -6], [3, "horse3", 477, 0]], scratched: [],
};
const feed = r => ({ date, races: { [race.rid]: r } });

test("map by horse number and ID, retaining blank debut delta and zero change", () => {
  const result = withWeights(race, date, feed({ ...row, runners: [...row.runners].reverse() }), now);
  assert.deepEqual(result.horses.map(h => [h.hw, h.hwd]), [[460, null], [520, -6], [477, 0]]);
  assert.equal(race.horses[0].hw, null);
  assert.equal(jstDate(Date.parse("2026-12-19T15:00:00Z")), date);
});

test("only an explicit scratch can reduce the field", () => {
  const short = { ...row, runners: row.runners.slice(0, 2) };
  assert.equal(withWeights(race, date, feed(short), now), race);
  const next = withWeights(race, date, feed({ ...short, scratched: [[3, "除外"]] }), now);
  assert.deepEqual(next.horses.map(h => h.u), [1, 2]);
  assert.equal(next.scratched[0].name, "馬3");
  assert.equal(withWeights(next, date, feed({ ...row, fetched_at: "2026-12-20T05:50:00Z" }), now), next);
});

test("ignore older, future, post-start, unrelated and inconsistent observations", () => {
  const full = withWeights(race, date, feed(row), now);
  const invalid = [
    { dcn: "other" }, { time: "15:30" }, { fetched_at: "2026-12-20T05:40:00Z" },
    { fetched_at: "2026-12-20T06:10:00Z" },
    { runners: [[1, "another", 488, 0], ...row.runners.slice(1)] },
    { runners: [row.runners[1], ...row.runners.slice(1)] },
    { runners: [[1, "horse1", null, null], ...row.runners.slice(1)] },
    { runners: [[1, "horse1", 50, 0], ...row.runners.slice(1)] },
  ];
  for (const patch of invalid) {
    const bad = { ...row, fetched_at: "2026-12-20T05:58:00Z", ...patch };
    assert.equal(withWeights(full, date, feed(bad), now), full);
  }
  assert.equal(withWeights(race, "2026-12-21", feed(row), now), race);
  const late = { ...row, fetched_at: "2026-12-20T06:20:00Z" };
  assert.equal(withWeights(race, date, feed(late), now + 3600000), race);
});

test("win odds of the same page replace older ones for the whole field only", () => {
  const odds = r => [r.odds_at, ...r.horses.map(h => [h.odds, h.pop])];
  const card = { ...race, odds_at: "2026-12-20T03:40:00Z",
    horses: horses.map((h, i) => ({ ...h, odds: 2 + i, pop: i + 1 })) };
  const market = [[7.1, 3], [1.4, 1], [4.4, 2]];
  const merged = r => withWeights(card, date, feed({ ...row, ...r }), now);
  assert.deepEqual(odds(merged({ market })), [row.fetched_at, ...market]);
  assert.deepEqual(odds(merged({ market, runners: [...row.runners].reverse() })), [row.fetched_at, ...[...market].reverse()]);
  for (const bad of [undefined, null, {}, [], market.slice(1), [[null, null], ...market.slice(1)]]) {
    const next = merged({ market: bad });
    assert.deepEqual(odds(next), odds(card), "odds of a part of the field cannot be compared");
    assert.equal(next.horses[1].hw, 520, "the weights do not depend on the odds");
  }
  assert.deepEqual(odds(merged({ market, odds_at: "2026-12-20T03:00:00Z" })), odds(card), "older odds are not taken");

  // A reloaded card from before the last check keeps the later odds of the page.
  const shown = program(merged({ market }));
  const reloaded = program({ ...card, fetched_at: "2026-12-20T03:40:00Z" });
  keepConfirmedWeights(shown, reloaded, now);
  assert.deepEqual(odds(reloaded.days[date]["06"][0]), [row.fetched_at, ...market]);
});

function program(card) {
  return { days: { [date]: { "06": [card] } } };
}

test("a partial response cannot displace confirmed weights on reselection or full refresh", () => {
  const cards = program(race);
  updateWeights(cards, feed(row), now);
  const confirmed = cards.days[date]["06"][0];
  const partial = {
    ...row, fetched_at: "2026-12-20T05:55:00Z",
    runners: [[1, "horse1", null, null], ...row.runners.slice(1)],
  };
  updateWeights(cards, feed(partial), now);
  assert.equal(cards.days[date]["06"][0], confirmed);
  const reload = program(withWeights(race, date, feed(partial), now));
  keepConfirmedWeights(cards, reload, now);
  assert.deepEqual(reload.days[date]["06"][0].horses, confirmed.horses);
});

test("a scratch persists through inconsistent feeds, refresh and race switching", () => {
  const cards = program(race);
  updateWeights(cards, feed({ ...row, runners: row.runners.slice(1), scratched: [[1, "取消"]] }), now);
  const stale = { ...row, fetched_at: "2026-12-20T05:55:00Z" };
  updateWeights(cards, feed(stale), now);
  const reload = program(withWeights(race, date, feed(stale), now));
  keepConfirmedWeights(cards, reload, now);
  assert.deepEqual(reload.days[date]["06"][0].horses.map(h => h.u), [2, 3]);
});

test("accept a time correction tied to the original start and respect an earlier deadline", () => {
  const correction = { ...row, previous_time: race.time, time: "15:25" };
  const updated = withWeights(race, date, feed(correction), now);
  assert.equal(updated.time, "15:25");
  assert.equal(withWeights(race, date, feed({ ...correction, previous_time: "15:10" }), now), race);
  assert.equal(withWeights(race, date, feed({ ...correction, deadline: "14:42" }), now), race);
});

test("a later card without weights is an older copy of the page, so the earlier reading of them is shown", () => {
  const market = [[7.1, 3], [1.4, 1], [4.4, 2]];
  const show = (card, r) => {
    const cards = program(card);
    updateWeights(cards, feed({ ...row, market, ...r }), now);
    return cards.days[date]["06"][0];
  };
  const fetched_at = "2026-12-20T05:55:00Z"; // 13 minutes after the weights were read
  const copy = { ...race, fetched_at, odds_at: fetched_at, horses: horses.map(h => ({ ...h, odds: 3, pop: 1 })) };
  const shown = show(copy);
  assert.deepEqual(shown.horses.map(h => h.hw), [460, 520, 477]);
  assert.deepEqual([shown.fetched_at, shown.odds_at, ...shown.horses.map(h => h.odds)],
    [row.fetched_at, row.fetched_at, 7.1, 1.4, 4.4], "its odds are older too");
  assert.equal(show(shown), shown);
  const unpriced = show(copy, { market: undefined });
  assert.deepEqual([unpriced.horses[0].hw, unpriced.odds_at, unpriced.horses[0].odds], [460, fetched_at, 3]);

  // Whatever else the later card says stays.
  const weighed = { ...copy, horses: copy.horses.map(h => ({ ...h, hw: 480, hwd: 0 })) };
  assert.equal(show(weighed), weighed);
  assert.equal(show(copy, { runners: row.runners.map(([u, hid]) => [u, hid, null, null]) }), copy);
  const out = { ...copy, horses: copy.horses.slice(1), scratched: [{ u: 1, name: "馬1", w: 1, reason: "取消" }] };
  assert.equal(show(out), out);
  const finished = { ...copy, result: { podium: [] } };
  assert.equal(show(finished), finished);
});

test("a manual weight never inherits the delta of a different official weight", () => {
  const h = { hw: 498, hwd: 4 };
  assert.deepEqual(effectiveWeight(h, { hw: 511 }), { hw: 511, hwd: null });
  assert.deepEqual(effectiveWeight(h, { hw: 511, hwd: 0 }), { hw: 511, hwd: 0 });
  assert.deepEqual(effectiveWeight(h), h);
});

test("manual refresh distinguishes newer weights, unchanged weights and unavailable feed", async () => {
  const { refreshMessage } = await import("../../jra/live-weights.mjs");
  const live = withWeights(race, date, feed(row), now);
  assert.match(refreshMessage(race, live, false, true), /反映.*3\/3頭/);
  assert.match(refreshMessage(live, { ...live, fetched_at: "later" }, false, true), /変更なし/);
  assert.match(refreshMessage(live, live, false, false), /配信未確認/);
  assert.match(refreshMessage(live, live, true, true), /出馬表を更新/);
  assert.match(refreshMessage(live, { ...live, odds_at: "later" }, false, true), /単勝オッズを更新/);
  assert.match(refreshMessage({ ...live, odds_at: "earlier" }, { ...live, result: {} }, true, true), /出馬表を更新/);
});
