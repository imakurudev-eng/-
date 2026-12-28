import assert from "node:assert/strict";
import { test } from "node:test";
import {
  aggregate,
  aggregateBlendComparison,
  coverage,
  coverageHeadline,
  dayTotal,
  filterDayRaces,
  filterDays,
  settledAggregate,
  summarizeDailyTrend,
  summarizeDayByVenue,
  summarizeDayRaces,
} from "../boatrace/forecast-records.mjs";

test("a new JST day shifts the inclusive seven-day window without including future days", () => {
  const days = ["13", "14", "19", "20", "21"].map(day => ({ day: "2026-12-" + day }));
  const at = Date.parse("2026-12-19T15:00:00Z");
  const select = (now, span = "7") => filterDays(days, span, now).map(d => d.day.slice(-2));
  assert.deepEqual(select(at - 1), ["19", "14", "13"]);
  assert.deepEqual(select(at), ["20", "19", "14"]);
  assert.deepEqual(select(at, "all"), ["20", "19", "14", "13"]);
});

test("both ledger groups count toward coverage and missing reasons use the true remainder", () => {
  const result = coverage([
    { target: 35, official: { recorded: 0 }, reference: { recorded: 35 } },
    { target: 4, official: { recorded: 1 }, reference: { recorded: 1 },
      reasons: { late: 1, proof_missing: 1 }, weight_feed_unavailable: 1 },
    { target: 3, official: { recorded: 2 } },
    { target: 35, official: { recorded: 0 }, reasons: { before_launch: 35 } },
  ]);
  assert.deepEqual(result, { target: 42, recorded: 39, unavailable: 1,
    reasons: { late: 1, proof_missing: 1, unknown: 1 } });
});

test("a day is one row, whichever ledger group holds its records", () => {
  const none = { recorded: 0, graded: 0, modes: { pre: { recorded: 0 }, live: { recorded: 0 } } };
  const some = { recorded: 3, graded: 2, predicted_mass: 0.5, modes: { pre: { recorded: 1 }, live: { recorded: 2 } } };
  assert.equal(dayTotal({ official: some, reference: none }), some);  // BOAT
  assert.equal(dayTotal({ official: none, reference: some }), some);  // JRA
  assert.equal(dayTotal({ official: none, reference: none }), none);
  const both = dayTotal({ official: some, reference: some });
  assert.deepEqual(both, { recorded: 6, graded: 4, predicted_mass: 1, modes: { pre: { recorded: 2 }, live: { recorded: 4 } } });
  assert.equal(aggregate([both]).scoredDays, 1);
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

test("cancelled races do not keep a day out of the settled totals", () => {
  const day = { day: "2026-12-26", official: { recorded: 156, graded: 138, win: 71, top15: 83, stake: 207000,
    confirmed_return: 150630, pending: 0, missing_pay: 0, special_result: 6, cancelled: 12 } };
  assert.equal(settledAggregate([day]).days, 1);
  assert.equal(settledAggregate([day]).cancelled, 12);
  assert.equal(summarizeDailyTrend([day])[0].settled, true);
});

test("settledAggregate exposes confirmed past-day ROI even while today has pending races", () => {
  const selected = [
    { day: "2026-12-21", official: { recorded: 144, graded: 0, stake: 0, confirmed_return: 0, pending: 144, missing_pay: 0 } },
    { day: "2026-12-20", official: { recorded: 156, graded: 152, win: 80, top15: 100, stake: 228000, confirmed_return: 191560, pending: 0, missing_pay: 0 } },
    { day: "2026-12-19", official: { recorded: 20, graded: 19, stake: 28500, confirmed_return: 20000, pending: 0, missing_pay: 1 } },
  ];
  const settled = settledAggregate(selected);
  assert.equal(settled.days, 1);
  assert.equal(settled.from, "2026-12-20");
  assert.equal(settled.to, "2026-12-20");
  assert.equal(settled.graded, 152);
  assert.equal(settled.stake, 228000);
  assert.equal(settled.confirmed_return, 191560);
  const jra = settledAggregate([{ day: "2026-12-20", official: { recorded: 0, graded: 0 },
    reference: { recorded: 35, graded: 31, stake: 46500, confirmed_return: 34360, pending: 0, missing_pay: 0 } }]);
  assert.deepEqual([jra.days, jra.graded, jra.confirmed_return], [1, 31, 34360]);
});

test("every JRA record counts as made before the close of sales", () => {
  const day = { target: 35, official: { recorded: 0 }, reference: { recorded: 35 } };
  assert.equal(coverageHeadline(coverage([day]), true), "締切前の記録 35 / 35R（100.00%）");
  assert.equal(coverageHeadline({ target: 156, recorded: 156 }), "全記録 156 / 156R（100.00%）");
});

test("filterDayRaces supports venue and hit/graded/pending/excluded filters and summarizeDayRaces computes exact KPIs", () => {
  const races = [
    { forecast: { venue: "06", number: 1 }, result: { status: "graded", win: true, rank: 2, return: 4800 } },
    { forecast: { venue: "06", number: 2 }, result: { status: "graded", win: false, rank: null, return: 0 } },
    { forecast: { venue: "09", number: 1 }, result: { status: "graded", win: true, rank: 5, return: null } },
    { forecast: { venue: "09", number: 2 }, result: { status: "pending" } },
    { forecast: { venue: "09", number: 3 }, result: { status: "field_changed" } },
    { forecast: { venue: "10", number: 1 }, result: { status: "cancelled" } },
  ];
  assert.equal(filterDayRaces(races, { venue: "", state: "" }).length, 6);
  assert.equal(filterDayRaces(races, { venue: "", state: "cancelled" }).length, 1);
  assert.equal(filterDayRaces(races, { venue: "06", state: "" }).length, 2);
  assert.equal(filterDayRaces(races, { venue: "", state: "hit" }).length, 2);
  assert.equal(filterDayRaces(races, { venue: "06", state: "hit" }).length, 1);
  assert.equal(filterDayRaces(races, { venue: "", state: "pending" }).length, 1);
  assert.equal(filterDayRaces(races, { venue: "", state: "field_changed" }).length, 1);

  const allSum = summarizeDayRaces(races);
  assert.deepEqual(allSum, {
    recorded: 6,
    graded: 3,
    win: 2,
    top15: 2,
    stake: 4500,
    confirmedReturn: 4800,
    missingPay: 1,
    pending: 1,
    cancelled: 1,
  });
  const v06Sum = summarizeDayRaces(filterDayRaces(races, { venue: "06", state: "" }));
  assert.equal(v06Sum.stake, 3000);
  assert.equal(v06Sum.confirmedReturn, 4800);
  assert.equal(v06Sum.missingPay, 0);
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

test("aggregateBlendComparison sums matched JRA blend vs v3 days and separates settled ROI", () => {
  const days = [
    // Older day without blend_compare must be ignored.
    { day: "2026-12-20", reference: { recorded: 31, graded: 31, win: 10, top15: 5 } },
    // Settled day with blend_compare.
    {
      day: "2026-12-27",
      blend_compare: {
        with_odds: 11,
        v3: { recorded: 24, graded: 24, win: 3, top15: 3, stake: 36000, confirmed_return: 18000, pending: 0, missing_pay: 0 },
        blend: { recorded: 24, graded: 24, win: 5, top15: 4, stake: 36000, confirmed_return: 27000, pending: 0, missing_pay: 0 },
      },
    },
    // In-progress day with pending races.
    {
      day: "2027-01-05",
      blend_compare: {
        with_odds: 6,
        v3: { recorded: 12, graded: 6, win: 1, top15: 1, stake: 9000, confirmed_return: 4000, pending: 6, missing_pay: 0 },
        blend: { recorded: 12, graded: 6, win: 2, top15: 2, stake: 9000, confirmed_return: 8000, pending: 6, missing_pay: 0 },
      },
    },
  ];
  const cmp = aggregateBlendComparison(days);
  assert.equal(cmp.days, 2);
  assert.equal(cmp.withOdds, 17);
  assert.equal(cmp.v3.recorded, 36);
  assert.equal(cmp.v3.graded, 30);
  assert.equal(cmp.v3.win, 4);
  assert.equal(cmp.blend.win, 7);
  assert.equal(cmp.blend.top15, 6);
  assert.equal(cmp.settled.days, 1);
  assert.equal(cmp.settled.blend.stake, 36000);
  assert.equal(cmp.settled.blend.confirmed_return, 27000);

  const empty = aggregateBlendComparison([days[0]]);
  assert.equal(empty.days, 0);
  assert.equal(empty.blend.recorded, 0);
});

test("summarizeDailyTrend builds per-day metrics with settled status and skips empty days", () => {
  const rows = summarizeDailyTrend([
    { day: "2026-12-28", official: { recorded: 120, graded: 0, pending: 120, stake: 0, confirmed_return: 0 } },
    { day: "2026-12-27", official: { recorded: 0, graded: 0 } },
    { day: "2026-12-26", official: { recorded: 100, graded: 96, win: 50, top15: 62, stake: 144000, confirmed_return: 162000, pending: 0, missing_pay: 0, predicted_mass: 60.4 } },
    { day: "2026-12-25", official: { recorded: 0 }, reference: { recorded: 24, graded: 22, win: 4, top15: 5, stake: 33000, confirmed_return: 20300, pending: 0, missing_pay: 0 } },
  ]);
  assert.equal(rows.length, 3);
  assert.equal(rows[0].day, "2026-12-28");
  assert.equal(rows[0].settled, false);
  assert.equal(rows[0].pending, 120);
  assert.equal(rows[1].day, "2026-12-26");
  assert.equal(rows[1].settled, true);
  assert.equal(rows[1].confirmedReturn, 162000);
  assert.equal(rows[1].predictedMass, 60.4);
  assert.equal(rows[2].day, "2026-12-25");
  assert.equal(rows[2].settled, true);
  assert.equal(rows[2].win, 4);
});

test("summarizeDayByVenue groups races by venue in numeric order with exact per-venue KPIs", () => {
  const byVenue = summarizeDayByVenue([
    { forecast: { venue: "12", number: 1 }, result: { status: "graded", win: true, rank: 1, return: 2200 } },
    { forecast: { venue: "02", number: 1 }, result: { status: "graded", win: false, rank: null, return: 0 } },
    { forecast: { venue: "02", number: 2 }, result: { status: "graded", win: true, rank: 3, return: 4500 } },
    { forecast: { venue: "12", number: 2 }, result: { status: "pending" } },
  ]);
  assert.deepEqual(byVenue.map(v => v.venue), ["02", "12"]);
  assert.equal(byVenue[0].graded, 2);
  assert.equal(byVenue[0].top15, 1);
  assert.equal(byVenue[0].stake, 3000);
  assert.equal(byVenue[0].confirmedReturn, 4500);
  assert.equal(byVenue[1].graded, 1);
  assert.equal(byVenue[1].pending, 1);
  assert.equal(byVenue[1].confirmedReturn, 2200);
});



