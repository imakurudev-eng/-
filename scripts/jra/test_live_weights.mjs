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
});
