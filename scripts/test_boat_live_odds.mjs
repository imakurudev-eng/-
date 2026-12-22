import assert from "node:assert/strict";
import { test } from "node:test";
import {
  TRIFECTA_CODES,
  extractRaceAutoOdds,
  fetchBoatOddsFeed,
  oddsScheduleInfo,
  rankTopEvTrifectas,
} from "../boatrace/live-odds.mjs";

test("TRIFECTA_CODES contains all 120 unique canonical permutations", () => {
  assert.equal(TRIFECTA_CODES.length, 120);
  assert.equal(new Set(TRIFECTA_CODES).size, 120);
  assert.equal(TRIFECTA_CODES[0], "1-2-3");
  assert.equal(TRIFECTA_CODES[1], "1-2-4");
  assert.equal(TRIFECTA_CODES[119], "6-5-4");
});

test("extractRaceAutoOdds validates date, lineup ids, and numeric odds >= 1.0", () => {
  const trifecta = Array(120).fill(null);
  trifecta[0] = 12.5; // 1-2-3
  trifecta[1] = 0.0;  // invalid unbet -> ignored
  trifecta[119] = 450.2; // 6-5-4
  const feed = {
    date: "2026-12-22",
    races: {
      "23-1": {
        venue: "23",
        number: 1,
        ids: [4001, 4002, 4003, 4004, 4005, 4006],
        deadline: "08:35",
        odds_updated: "08:32",
        fetched_at: "2026-12-22T08:32:04+09:00",
        lead_sec: 176,
        scratched: [],
        trifecta,
      },
    },
  };
  const active = {
    date: "2026-12-22",
    jcd: "23",
    race: {
      rno: 1,
      deadline: "08:35",
      boats: [1, 2, 3, 4, 5, 6].map(f => ({ frame: f, reg: 4000 + f })),
    },
  };
  const res = extractRaceAutoOdds(feed, active);
  assert.ok(res);
  assert.equal(res.map.size, 2);
  assert.equal(res.map.get("1-2-3"), 12.5);
  assert.equal(res.map.get("1-2-4"), undefined);
  assert.equal(res.map.get("6-5-4"), 450.2);
  assert.equal(res.meta.oddsUpdated, "08:32");

  // Wrong lineup reg must reject auto odds
  const wrongLineup = {
    ...active,
    race: { ...active.race, boats: [{ frame: 1, reg: 9999 }, ...active.race.boats.slice(1)] },
  };
  assert.equal(extractRaceAutoOdds(feed, wrongLineup), null);
  // Wrong date must reject
  assert.equal(extractRaceAutoOdds(feed, { ...active, date: "2026-12-21" }), null);
});

test("rankTopEvTrifectas orders by EV descending, limits to 10, respects manual override and refunds", () => {
  // Build 15 trifecta rows sorted by probability desc
  const trifecta = TRIFECTA_CODES.slice(0, 15).map((code, i) => [code, 0.15 - i * 0.008, Number(code[0])]);
  const autoOdds = new Map(trifecta.map(([code], i) => [code, 5 + i * 3]));
  // Manual override on 1-2-3 pushes it to #1 EV (0.15 * 20 = 3.00)
  const manualOdds = new Map([["1-2-3", 20.0]]);
  const isRefundCode = code => code === "1-2-4"; // Exclude 1-2-4

  const ranked = rankTopEvTrifectas(trifecta, { autoOdds, manualOdds, isRefundCode, limit: 10 });
  assert.equal(ranked.items.length, 10);
  assert.equal(ranked.totalWithOdds, 14);
  assert.equal(ranked.items[0].code, "1-2-3");
  assert.equal(ranked.items[0].source, "manual");
  assert.ok(Math.abs(ranked.items[0].ev - 3.0) < 1e-12);
  assert.equal(ranked.items[0].probRank, 1);
  assert.ok(ranked.items.every(item => item.code !== "1-2-4"));
  for (let i = 1; i < ranked.items.length; i++) {
    assert.ok(ranked.items[i - 1].ev >= ranked.items[i].ev);
  }
});

test("oddsScheduleInfo transitions cleanly across upcoming, imminent, captured, and closed states", () => {
  const active = { date: "2026-12-22", jcd: "23", race: { rno: 1, deadline: "08:35" } };
  const sUpcoming = oddsScheduleInfo(active, null, Date.parse("2026-12-22T08:00:00+09:00"));
  assert.equal(sUpcoming.state, "upcoming");
  assert.match(sUpcoming.message, /08:31頃/);
  assert.ok(sUpcoming.nextPollMs > 0);

  const sImminent = oddsScheduleInfo(active, null, Date.parse("2026-12-22T08:31:10+09:00"));
  assert.equal(sImminent.state, "imminent");
  assert.equal(sImminent.nextPollMs, 10000);

  const sCaptured = oddsScheduleInfo(
    active,
    { deadline: "08:35", oddsUpdated: "08:31", fetchedAt: "2026-12-22T08:31:05+09:00", count: 120 },
    Date.parse("2026-12-22T08:31:20+09:00"),
  );
  assert.equal(sCaptured.state, "captured");
  assert.equal(sCaptured.nextPollMs, null);
  assert.match(sCaptured.message, /08:31/);

  const sClosed = oddsScheduleInfo(active, null, Date.parse("2026-12-22T08:40:00+09:00"));
  assert.equal(sClosed.state, "closed");
  assert.equal(sClosed.nextPollMs, null);
});

test("fetchBoatOddsFeed resolves pinned SHA and falls back gracefully when api.github.com fails", async () => {
  const sha = "a".repeat(40);
  const calls = [];
  const stub = async url => {
    calls.push(url);
    if (url.includes("api.github.com")) return { ok: true, text: async () => sha };
    return { ok: true, json: async () => ({ date: "2026-12-22", races: {} }) };
  };
  const ok = await fetchBoatOddsFeed(stub);
  assert.equal(ok.revision, sha);
  assert.equal(ok.feed.date, "2026-12-22");
  assert.ok(calls[1].includes(`/${sha}/odds.json`));

  const fallbackCalls = [];
  const fb = await fetchBoatOddsFeed(async url => {
    fallbackCalls.push(url);
    if (url.includes("api.github.com")) throw Error("blocked");
    return { ok: true, json: async () => ({ date: "2026-12-22", races: {} }) };
  });
  assert.equal(fb.revision, null);
  assert.equal(fb.feed.date, "2026-12-22");
  assert.ok(fallbackCalls[1].endsWith("/boat-odds/odds.json"));
});
