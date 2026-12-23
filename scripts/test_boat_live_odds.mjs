import test from "node:test";
import assert from "node:assert/strict";
import {
  QUINELLA_CODES,
  TRIFECTA_CODES,
  aggregateQuinellaProbs,
  extractRaceAutoOdds,
  fetchBoatOddsFeed,
  isOlderFeed,
  oddsScheduleInfo,
  rankTopEvTrifectas,
  rankValueQuinellas,
} from "../boatrace/live-odds.mjs";

test("TRIFECTA_CODES contains all 120 unique canonical permutations", () => {
  assert.equal(TRIFECTA_CODES.length, 120);
  assert.equal(new Set(TRIFECTA_CODES).size, 120);
  assert.equal(TRIFECTA_CODES[0], "1-2-3");
  assert.equal(TRIFECTA_CODES[119], "6-5-4");
});

test("QUINELLA_CODES contains all 15 canonical unordered 2-boat pairs", () => {
  assert.equal(QUINELLA_CODES.length, 15);
  assert.equal(new Set(QUINELLA_CODES).size, 15);
  assert.equal(QUINELLA_CODES[0], "1=2");
  assert.equal(QUINELLA_CODES[14], "5=6");
});

test("extractRaceAutoOdds validates date, lineup ids, and numeric odds >= 1.0 (3連単 & 2連複)", () => {
  const trifecta = Array(120).fill(null);
  trifecta[0] = 12.5;
  trifecta[1] = 0.0; // invalid (<1.0) -> ignored
  trifecta[119] = 450.2;
  const quinella = Array(15).fill(null);
  quinella[0] = 4.2;
  quinella[1] = 0.0; // invalid -> ignored
  quinella[14] = 38.5;
  const feed = {
    date: "2026-12-22",
    races: {
      "23-1": {
        venue: "23",
        number: 1,
        ids: [4001, 4002, 4003, 4004, 4005, 4006],
        deadline: "08:35",
        odds_updated: "08:31",
        fetched_at: "2026-12-22T08:31:05+09:00",
        lead_sec: 235,
        scratched: [],
        trifecta,
        quinella,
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
  const ok = extractRaceAutoOdds(feed, active);
  assert.ok(ok);
  assert.equal(ok.map.size, 2);
  assert.equal(ok.map.get("1-2-3"), 12.5);
  assert.equal(ok.map.get("6-5-4"), 450.2);
  assert.equal(ok.map.has("1-2-4"), false);
  assert.ok(ok.quinellaMap);
  assert.equal(ok.quinellaMap.size, 2);
  assert.equal(ok.quinellaMap.get("1=2"), 4.2);
  assert.equal(ok.quinellaMap.get("5=6"), 38.5);
  assert.equal(ok.quinellaMap.has("1=3"), false);
  assert.equal(ok.meta.quinellaCount, 2);

  // Backwards compatibility: older snapshots without quinella still return valid trifecta
  const oldFeed = { ...feed, races: { "23-1": { ...feed.races["23-1"], quinella: undefined } } };
  const okOld = extractRaceAutoOdds(oldFeed, active);
  assert.ok(okOld);
  assert.equal(okOld.quinellaMap, null);
  assert.equal(okOld.meta.quinellaCount, 0);

  // Wrong date rejected
  assert.equal(extractRaceAutoOdds(feed, { ...active, date: "2026-12-21" }), null);
  // Mismatched racer ID rejected
  const badBoats = active.race.boats.map((b, i) => (i === 0 ? { ...b, reg: 9999 } : b));
  assert.equal(extractRaceAutoOdds(feed, { ...active, race: { ...active.race, boats: badBoats } }), null);
});

test("rankTopEvTrifectas orders by EV descending, limits to 10, respects manual override and refunds", () => {
  const trifecta = TRIFECTA_CODES.slice(0, 15).map((code, idx) => [code, 0.08 - idx * 0.004, Number(code[0])]);
  const autoOdds = new Map(trifecta.map(([code], idx) => [code, 10 + idx * 5]));
  const manualOdds = new Map([["1-2-3", 37.5]]); // EV = 0.08 * 37.5 = 3.0 -> #1
  const isRefundCode = code => code === "1-2-4";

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

test("aggregateQuinellaProbs preserves exact sum=1.0 and rankValueQuinellas picks tasty EV>=1.0 pairs", () => {
  // Construct an exact normalized 120-outcome trifecta distribution
  const rawWeights = TRIFECTA_CODES.map((_, i) => 121 - i);
  const weightSum = rawWeights.reduce((a, b) => a + b, 0);
  const trifecta = TRIFECTA_CODES.map((code, i) => [code, rawWeights[i] / weightSum, Number(code[0])]);

  const qProbs = aggregateQuinellaProbs(trifecta);
  assert.equal(qProbs.length, 15);
  const totalQ = qProbs.reduce((s, r) => s + r.prob, 0);
  assert.ok(Math.abs(totalQ - 1.0) < 1e-14, `Quinella sum drift: ${totalQ}`);
  // Verify P(1=2) == sum_{c} (P(1-2-c) + P(2-1-c)) to < 1e-15
  const direct12 = trifecta
    .filter(([c]) => c.startsWith("1-2-") || c.startsWith("2-1-"))
    .reduce((s, [, p]) => s + p, 0);
  const q12 = qProbs.find(r => r.code === "1=2");
  assert.ok(Math.abs(q12.prob - direct12) < 1e-15);

  // Value pickup mode: only 3 pairs have EV >= 1.0 -> returns exact 3 in EV desc order
  const autoQ = new Map(qProbs.map(r => [r.code, Math.max(1.1, Math.floor((0.8 / r.prob) * 10) / 10)]));
  autoQ.set("2=5", Number((1.45 / qProbs.find(r => r.code === "2=5").prob).toFixed(1)));
  autoQ.set("1=4", Number((1.22 / qProbs.find(r => r.code === "1=4").prob).toFixed(1)));
  autoQ.set("3=6", Number((1.08 / qProbs.find(r => r.code === "3=6").prob).toFixed(1)));
  const picked = rankValueQuinellas(trifecta, { autoQuinella: autoQ });
  assert.equal(picked.mode, "value");
  assert.equal(picked.plusCount, 3);
  assert.equal(picked.items.length, 3);
  assert.deepEqual(picked.items.map(x => x.code), ["2=5", "1=4", "3=6"]);
  assert.ok(picked.items[0].ev > picked.items[1].ev && picked.items[1].ev > picked.items[2].ev);

  // Show all mode returns all 15 sorted EV desc
  const all15 = rankValueQuinellas(trifecta, { autoQuinella: autoQ, showAll: true });
  assert.equal(all15.mode, "all");
  assert.equal(all15.items.length, 15);
  for (let i = 1; i < all15.items.length; i++) {
    assert.ok(all15.items[i - 1].ev >= all15.items[i].ev);
  }

  // Reference fallback mode when no pair has EV >= 1.0 -> returns top 3 honestly marked "reference"
  const lowQ = new Map(qProbs.map(r => [r.code, Math.max(1.1, Math.floor((0.75 / r.prob) * 10) / 10)]));
  const ref = rankValueQuinellas(trifecta, { autoQuinella: lowQ });
  assert.equal(ref.mode, "reference");
  assert.equal(ref.plusCount, 0);
  assert.equal(ref.items.length, 3);

  // Scratched boat 6 excludes all 5 pairs containing 6 -> 10 remaining pairs
  const no6 = rankValueQuinellas(trifecta, {
    autoQuinella: autoQ,
    isRefundCode: code => code.split("-").includes("6"),
    showAll: true,
  });
  assert.equal(no6.totalWithOdds, 10);
  assert.ok(no6.items.every(x => x.a !== 6 && x.b !== 6));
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

test("a feed published before the one on display is recognised", () => {
  const feed = (date, time) => ({ date, updated_at: `${date}T${time}+09:00`, races: {} });
  const shown = feed("2026-12-20", "14:50:10");
  assert.equal(isOlderFeed(shown, feed("2026-12-20", "14:44:00")), true);
  assert.equal(isOlderFeed(shown, feed("2026-12-20", "14:50:10")), false);
  assert.equal(isOlderFeed(shown, feed("2026-12-20", "14:58:00")), false);
  assert.equal(isOlderFeed(shown, feed("2026-12-21", "08:00:00")), false);
  assert.equal(isOlderFeed(feed("2026-12-21", "08:00:00"), shown), true);
  assert.equal(isOlderFeed(null, shown), false);
  // An unreadable time must not block updates.
  assert.equal(isOlderFeed(shown, { ...shown, updated_at: null }), false);
});
