import assert from "node:assert/strict";
import test from "node:test";
import { coverage, programRows } from "../boatrace/program-board.mjs";

const date = "2026-12-18";
const time = { date, fetched_at: "2026-12-17T20:10:00Z" };
const ids = [1, 2, 3, 4, 5, 6];
const entries = ids.map(id => [id, id, "選　手" + id]);
const program = { ...time, venues: { "01": [[1, "09:15", "", entries]] } };
const top = [["2-4-1", 0.25], ["1-2-4", 0.125], ["2-1-4", 0.0625]];
const row = { venue: "01", number: 1, ids, win: [.2, .4, .1, .1, .1, .1], top };
const scores = { ...time, races: [row] };
const now = Date.parse("2026-12-18T00:14:59Z");
const boats = ids.map(frame => ({ frame, reg: frame }));
const live = fields => ({ date, venues: { "01": [{ rno: 1, boats, ...fields }] } });

test("use absolute probability mass for partial lists and filtered winners", () => {
  assert.equal(coverage(top, 2), 0.375);
  assert.equal(coverage(top.filter(([code]) => code.startsWith("2-")), 15), 0.3125);
  assert.equal(coverage([]), 0);
});

test("close on the exact JST deadline, use live time when available", () => {
  const [r] = programRows(program, scores, null, now);
  assert.equal(r.closed, false);
  assert.equal(r.name, "選手2");
  assert.equal(r.winner, .4);
  assert.equal(r.coverage, coverage(top));
  assert.equal(programRows(program, scores, null, now + 1000)[0].closed, true);
  assert.equal(programRows(program, scores, live({ deadline: "09:19" }), now + 1000)[0].closed, false);
  assert.equal(programRows(program, scores, live({ finished: true }), now)[0].closed, true);
});

test("never attach estimates to an incompatible program, scratch, or refund", () => {
  for (const change of [{ date: "2026-12-17" }, { fetched_at: "old" },
    { races: [{ ...row, ids: [...ids].reverse() }] }]) {
    assert.deepEqual(programRows(program, { ...scores, ...change }, null, now), []);
  }
  for (const fields of [{ refundFrames: [1] }, { scratchedRace: true }, { boats: boats.slice(1) },
    { boats: [...boats.slice(0, 5), { frame: 6, reg: 7 }] }]) {
    assert.deepEqual(programRows(program, scores, live(fields), now), []);
  }
  const old = { ...live({ refundFrames: [1] }), date: "2026-12-17" };
  assert.equal(programRows(program, scores, old, now).length, 1);
});
