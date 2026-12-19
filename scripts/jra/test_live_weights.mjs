import assert from "node:assert/strict";
import test from "node:test";
import { jstDate, withWeights } from "../../jra/live-weights.mjs";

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
