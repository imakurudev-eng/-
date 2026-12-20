import assert from "node:assert/strict";
import { test } from "node:test";
import { aggregate, coverage, coverageHeadline, filterDays, settledAggregate } from "../boatrace/forecast-records.mjs";

test("a new JST day shifts the inclusive seven-day window without including future days", () => {
  const days = ["13", "14", "19", "20", "21"].map(day => ({ day: "2026-12-" + day }));
  const at = Date.parse("2026-12-19T15:00:00Z");
  const select = (now, span = "7") => filterDays(days, span, now).map(d => d.day.slice(-2));
  assert.deepEqual(select(at - 1), ["19", "14", "13"]);
  assert.deepEqual(select(at), ["20", "19", "14"]);
  assert.deepEqual(select(at, "all"), ["20", "19", "14", "13"]);
});

test("reference forecasts count toward coverage and missing reasons use the true remainder", () => {
  const result = coverage([
    { target: 35, official: { recorded: 0 }, reference: { recorded: 35 } },
    { target: 4, official: { recorded: 1 }, reference: { recorded: 1 },
      reasons: { late: 1, proof_missing: 1 }, weight_feed_unavailable: 1 },
    { target: 3, official: { recorded: 2 } },
    { target: 35, official: { recorded: 0 }, reasons: { before_launch: 35 } },
  ]);
  assert.deepEqual(result, { target: 42, official: 3, reference: 36, unavailable: 1,
    reasons: { late: 1, proof_missing: 1, unknown: 1 } });
});

test("compare TOP15 rates for the same graded races and count older results only in overall rates", () => {
  const result = aggregate([
    { recorded: 1, graded: 1, top15: 0 },
    { recorded: 4, graded: 3, top15: 2, predicted_mass: 1.5, pending: 1 },
    { recorded: 1, graded: 1, top15: 1, predicted_mass: 0.6, missing_pay: 1 },
    { recorded: 1, graded: 0, top15: 0, predicted_mass: 0, field_changed: 1 },
  ]);
  assert.equal(result.graded, 5);
  assert.equal(result.scoredDays, 3);
  assert.deepEqual(result.comparison, { hits: 3, races: 4, mass: 2.1 });
  assert.equal(result.pending, 1);
  assert.equal(result.missing_pay, 1);
  assert.equal(result.field_changed, 1);
});

test("settledAggregate exposes confirmed past-day ROI even while today has pending races", () => {
  const selected = [
    { day: "2026-12-21", official: { recorded: 144, graded: 0, stake: 0, confirmed_return: 0, pending: 144, missing_pay: 0 } },
    { day: "2026-12-20", official: { recorded: 156, graded: 152, win: 80, top15: 100, stake: 228000, confirmed_return: 191560, pending: 0, missing_pay: 0 } },
    { day: "2026-12-19", official: { recorded: 20, graded: 19, stake: 28500, confirmed_return: 20000, pending: 0, missing_pay: 1 } },
  ];
  const settled = settledAggregate(selected, "official");
  assert.equal(settled.days, 1);
  assert.equal(settled.from, "2026-12-20");
  assert.equal(settled.to, "2026-12-20");
  assert.equal(settled.graded, 152);
  assert.equal(settled.stake, 228000);
  assert.equal(settled.confirmed_return, 191560);
});

test("JRA coverage headline separates official deadline-confirmed records from reference records", () => {
  const jraOnlyRef = coverageHeadline({ target: 35, official: 0, reference: 35 }, true);
  assert.match(jraOnlyRef, /公式締切確認済み 0 \/ 35R（0\.00%）/);
  assert.match(jraOnlyRef, /参考 35R/);
  const boat = coverageHeadline({ target: 156, official: 156, reference: 0 }, false);
  assert.equal(boat, "全記録 156 / 156R（100.00%）");
});

test("resolve an immutable publication and tolerate blocked or invalid revision responses", async () => {
  const { publicRevision } = await import("../boatrace/public-version.mjs");
  const sha = "f".repeat(40);
  const read = async url => {
    assert.match(url, /commits\/race-records$/);
    return { ok: true, text: async () => sha + "\n" };
  };
  assert.equal(await publicRevision("race-records", read), sha);
  assert.equal(await publicRevision("jra-weights", async () => { throw Error("offline"); }), null);
  assert.equal(await publicRevision("jra-weights", async () => ({ ok: false })), null);
  assert.equal(await publicRevision("jra-weights", async () => ({ ok: true, text: async () => "../bad" })), null);
});

