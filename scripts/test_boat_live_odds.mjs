import test from "node:test";
import assert from "node:assert/strict";
import {
  QUINELLA_CODES,
  TRIFECTA_CODES,
  aggregateQuinellaProbs,
  allocateBoatStakes,
  buildBoatFormations,
  computeSyntheticOdds,
  evaluateBoatResultEv,
  expandBoatFormation,
  extractRaceAutoOdds,
  fetchBoatOddsFeed,
  formatBoatCopyMemo,
  formatBoatStakeMemo,
  isOlderFeed,
  isProvisionalOdds,
  oddsScheduleInfo,
  rankTopEvTrifectas,
  rankValueQuinellas,
  trifectaReturns,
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
  assert.equal(ok.meta.stabilizer, false);
  assert.equal(ok.meta.distance, null);

  // Stabilizer & shortened race distance metadata pass through
  const roughFeed = { ...feed, races: { "23-1": { ...feed.races["23-1"], stabilizer: true, distance: 1200 } } };
  const okRough = extractRaceAutoOdds(roughFeed, active);
  assert.ok(okRough);
  assert.equal(okRough.meta.stabilizer, true);
  assert.equal(okRough.meta.distance, 1200);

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

test("the odds of the whole pool correct the chance of a ticket and the payout behind its EV", () => {
  // The market ranks the tickets in the opposite order of the forecast.
  const total = 120 * 121 / 2;
  const trifecta = TRIFECTA_CODES.map((code, i) => [code, (120 - i) / total, Number(code[0])]);
  const autoOdds = new Map(TRIFECTA_CODES.map((code, i) => [code, Math.floor(7.5 * total / (i + 1)) / 10]));
  const returns = trifectaReturns(trifecta, { autoOdds });
  const sums = rows => [...rows.values()].reduce(([p, share], r) => [p + r.prob, share + 0.75 / r.payout], [0, 0]);
  const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-12, `${a} ${b}`);
  assert.equal(returns.size, 120);
  sums(returns).forEach(sum => near(sum, 1));
  const [first, last] = [returns.get("1-2-3"), returns.get("6-5-4")];
  const ratio = (a, b) => 120 ** a * (last.odds / first.odds) ** b;
  near(first.prob / last.prob / ratio(0.61, 0.53), 1);
  near(last.payout / first.payout / ratio(0.25, 0.79), 1);
  assert.ok(first.prob < trifecta[0][1] && first.payout < first.odds && first.ev < trifecta[0][1] * first.odds);
  assert.ok(last.prob > trifecta[119][1] && last.payout > last.odds);

  const top = rankTopEvTrifectas(trifecta, { autoOdds }).items;
  assert.ok(top.every((x, i) => x.ev === x.prob * x.payout && x.ev >= (top[i + 1]?.ev ?? 0)));
  assert.ok(top.every(x => TRIFECTA_CODES[x.probRank - 1] === x.code), "the rank is that of the forecast");

  // Typed odds are taken as the payout, and leave the other tickets as they are.
  const typed = trifectaReturns(trifecta, { autoOdds, manualOdds: new Map([["1-2-3", 30]]) });
  assert.deepEqual(typed.get("1-2-3"), { ...first, odds: 30, payout: 30, ev: first.prob * 30, source: "manual" });
  assert.deepEqual(typed.get("1-2-4"), returns.get("1-2-4"));

  // A boat scratched after the odds were taken: the rest shares the pool.
  const isRefundCode = code => code.includes("6");
  const [left, share] = sums(trifectaReturns(trifecta, { autoOdds, isRefundCode }));
  near(left, trifecta.reduce((sum, [code, p]) => sum + (isRefundCode(code) ? 0 : p), 0));
  near(share, 1);

  // Without a part of the odds the forecast stands alone, as before.
  const part = new Map([...autoOdds].slice(0, 80));
  assert.deepEqual(trifectaReturns(trifecta, { autoOdds: part }).get("1-2-3"),
    { prob: trifecta[0][1], odds: first.odds, payout: first.odds, ev: trifecta[0][1] * first.odds, source: "auto", adjusted: false });

  // 2連複 keeps the chance of the forecast and corrects the payout alone.
  const probs = aggregateQuinellaProbs(trifecta);
  const autoQuinella = new Map(probs.map(({ code }, i) => [code, Math.floor(7.5 * 120 / (i + 1)) / 10]));
  const pairs = rankValueQuinellas(trifecta, { autoQuinella, showAll: true }).items;
  near(pairs.reduce((sum, x) => sum + 0.75 / x.payout, 0), 1);
  for (const x of pairs) {
    assert.equal(x.prob, probs.find(row => row.code === x.code).prob);
    assert.equal(x.ev, x.prob * x.payout);
  }
  const [a, b] = [pairs.find(x => x.probRank === 1), pairs.find(x => x.probRank === 15)];
  near(b.payout / a.payout / ((a.prob / b.prob) ** 0.54 * (b.odds / a.odds) ** 0.42), 1);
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
  assert.equal(sImminent.nextPollMs, 20000);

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

test("polling waits for T-235s, then checks every 20 seconds, then every 45 seconds", () => {
  const active = { date: "2026-12-22", jcd: "23", race: { rno: 1, deadline: "08:35" } };
  const deadline = Date.parse("2026-12-22T08:35:00+09:00");
  const at = lead => {
    const { state, nextPollMs } = oddsScheduleInfo(active, null, deadline - lead * 1000);
    return [state, nextPollMs];
  };
  assert.deepEqual(at(6 * 3600), ["upcoming", 3600000]);
  assert.deepEqual(at(295), ["upcoming", 60000]);
  assert.deepEqual(at(236), ["upcoming", 5000]);
  assert.deepEqual(at(235), ["imminent", 20000]);
  assert.deepEqual(at(180), ["imminent", 20000]);
  assert.deepEqual(at(179), ["imminent", 45000]);
  assert.deepEqual(at(-90), ["imminent", 45000]);
  assert.deepEqual(at(-91), ["closed", null]);
});

test("odds taken before a postponement stay on display while polling follows the new deadline", () => {
  // The race page still shows the old deadline; the feed carries the postponed one.
  const active = { date: "2026-12-22", jcd: "23", race: { rno: 1, deadline: "08:35" } };
  const meta = leadSec => ({
    deadline: "08:55", oddsUpdated: "08:31", fetchedAt: "2026-12-22T08:31:05+09:00", leadSec, count: 120,
  });
  const at = (clock, leadSec = 1435) => oddsScheduleInfo(active, meta(leadSec), Date.parse(`2026-12-22T${clock}+09:00`));

  const waiting = at("08:31:05");
  assert.equal(waiting.state, "upcoming");
  assert.match(waiting.badge, /仮オッズ/);
  assert.match(waiting.message, /仮オッズ.*締切予定 08:55.*120\/120通り.*08:51頃/);
  assert.equal(waiting.nextPollMs, (20 * 60) * 1000);

  // Later than T+90s of the old deadline, but not of the new one.
  assert.deepEqual([at("08:40:00").state, at("08:40:00").nextPollMs], ["upcoming", 665000]);
  assert.deepEqual([at("08:51:10").state, at("08:51:10").nextPollMs], ["imminent", 20000]);
  assert.deepEqual([at("08:53:00").state, at("08:53:00").nextPollMs], ["imminent", 45000]);
  const missed = at("08:57:00");
  assert.deepEqual([missed.state, missed.nextPollMs], ["closed", null]);
  assert.match(missed.badge, /仮オッズ/);

  // Regular odds end the polling, as do those of an older feed without lead_sec.
  for (const leadSec of [270, 235, 15, null]) {
    const regular = at("08:51:20", leadSec);
    assert.deepEqual([regular.state, regular.nextPollMs], ["captured", null], String(leadSec));
    assert.doesNotMatch(regular.badge + regular.message, /仮/);
    assert.equal(isProvisionalOdds(meta(leadSec)), false);
  }
  assert.equal(isProvisionalOdds(meta(271)), true);
  assert.equal(isProvisionalOdds(null), false);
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
  assert.equal(isOlderFeed(shown, null), false);
  // A copy without a readable time never replaces one that has it, and never blocks one that has it.
  const untimed = { ...shown, updated_at: null };
  assert.equal(isOlderFeed(shown, untimed), true);
  assert.equal(isOlderFeed(shown, { ...shown, updated_at: "?" }), true);
  assert.equal(isOlderFeed(untimed, shown), false);
  assert.equal(isOlderFeed(untimed, untimed), false);
  // Two versions published within the same second differ by their races.
  const holding = (feed, ...keys) => ({ ...feed, races: Object.fromEntries(keys.map(key => [key, {}])) });
  for (const feed of [shown, untimed]) {
    assert.equal(isOlderFeed(holding(feed, "23-1", "23-2"), holding(feed, "23-1")), true);
    assert.equal(isOlderFeed(holding(feed, "23-1"), holding(feed, "23-1", "23-2")), false);
    assert.equal(isOlderFeed(holding(feed, "23-1"), holding(feed, "23-1")), false);
  }
  assert.equal(isOlderFeed(holding(shown, "23-1", "23-2"), holding({ ...shown, updated_at: "2026-12-20T14:58:00+09:00" }, "23-1")), false);
});

test("buildBoatFormations losslessly compresses 3連単 selections with zero surplus or duplicates and formats copy memo", () => {
  const mk = (code, ev, prob = 0.05, odds = ev / prob) => ({ code, ev, prob, odds, payout: odds });
  // 1-2,3-2,3,4,5 (6 combos) + 4-1-2,3 (2 combos) -> exact 8 combos compressed into 2 blocks
  const items = [
    mk("1-2-3", 1.50),
    mk("1-2-4", 1.45),
    mk("1-2-5", 1.40),
    mk("1-3-2", 1.35),
    mk("1-3-4", 1.30),
    mk("1-3-5", 1.25),
    mk("4-1-2", 1.20),
    mk("4-1-3", 1.15),
  ];
  const blocks = buildBoatFormations(items);
  assert.equal(blocks.length, 2);
  assert.equal(blocks.reduce((s, b) => s + b.count, 0), 8);
  const expanded = blocks.flatMap(b => expandBoatFormation(b.first, b.second, b.third));
  assert.equal(expanded.length, items.length);
  assert.deepEqual(new Set(expanded), new Set(items.map(x => x.code)));

  // Arbitrary subsets (including asymmetric ones) must NEVER introduce surplus or duplicate tickets
  const tricky = ["1-2-3", "1-2-4", "1-3-5", "2-1-3", "2-3-1", "3-1-2", "5-6-1"].map((c, i) => mk(c, 1.8 - i * 0.05));
  const trickyBlocks = buildBoatFormations(tricky);
  const trickyExpanded = trickyBlocks.flatMap(b => expandBoatFormation(b.first, b.second, b.third));
  assert.equal(trickyExpanded.length, tricky.length);
  assert.equal(new Set(trickyExpanded).size, tricky.length);
  assert.deepEqual(new Set(trickyExpanded), new Set(tricky.map(x => x.code)));

  const memo = formatBoatCopyMemo(blocks, { title: "BOATRATE 桐生 1R", totalTickets: items.length });
  assert.match(memo, /BOATRATE 桐生 1R/);
  assert.match(memo, /合計 8点（2組・余剰0点）/);
  assert.match(memo, /1-2,3-2,3,4,5/);
});

test("computeSyntheticOdds and allocateBoatStakes maximize worst-case payout in 100-yen units and flag trigami", () => {
  // Exact synthetic odds: 1 / (1/2 + 1/6) = 1.5
  const two = [
    { code: "1-2-3", odds: 2.0, payout: 1.9, prob: 0.45, ev: 0.855 },
    { code: "1-3-2", odds: 6.0, payout: 5.8, prob: 0.20, ev: 1.16 },
  ];
  const s = computeSyntheticOdds(two);
  assert.equal(s.count, 2);
  assert.ok(Math.abs(s.syntheticOdds - 1.5) < 1e-12);
  assert.ok(Math.abs(s.totalProb - 0.65) < 1e-12);

  // Dutching ¥1,000 across [2.0, 6.0] -> exact minimax optimal ¥700 & ¥300 (returns ¥1,400 & ¥1,800, min=¥1,400)
  const dutch = allocateBoatStakes(two, { budget: 1000, mode: "dutch" });
  assert.equal(dutch.totalStake, 1000);
  assert.equal(dutch.leftover, 0);
  assert.equal(dutch.insufficientBudget, false);
  assert.deepEqual(dutch.rows.map(r => r.stake), [700, 300]);
  assert.equal(dutch.minReturn, 1400);
  assert.equal(dutch.maxReturn, 1800);
  assert.equal(dutch.gamiCount, 0);
  assert.equal(dutch.allGami, false);

  // Equal staking ¥1,100 across 2 tickets -> ¥500 each, ¥100 leftover, first ticket breaks even (¥1,000 >= ¥1,000)
  const eq = allocateBoatStakes(two, { budget: 1100, mode: "equal" });
  assert.equal(eq.totalStake, 1000);
  assert.equal(eq.leftover, 100);
  assert.deepEqual(eq.rows.map(r => r.stake), [500, 500]);
  assert.equal(eq.gamiCount, 0);

  // Trigami impossible-to-profit case: synthetic odds 1/(1/1.5 + 1/2.0) = 0.857 < 1.0
  const gamiSet = [
    { code: "1-2-3", odds: 1.5, prob: 0.5 },
    { code: "1-2-4", odds: 2.0, prob: 0.3 },
  ];
  const gamiPlan = allocateBoatStakes(gamiSet, { budget: 1000, mode: "dutch" });
  assert.equal(gamiPlan.allGami, true);
  assert.equal(gamiPlan.gamiCount, 2);

  // Synthetic odds below 1.0 still leave the long odds in profit under equal stakes.
  const wideSet = [5, 6, 8, 8, 10, 12, 15, 15, 20, 20, 25, 30, 40, 50, 60]
    .map((odds, i) => ({ code: TRIFECTA_CODES[i], odds, prob: 0.02 }));
  const mixed = allocateBoatStakes(wideSet, { budget: 3000, mode: "equal" });
  assert.ok(mixed.syntheticOdds < 1);
  assert.equal(mixed.gamiCount, 6);
  assert.equal(mixed.allGami, false);
  assert.equal(allocateBoatStakes(gamiSet, { budget: 0 }).allGami, false);

  // Insufficient budget (¥200 across 3 tickets)
  const three = [
    { code: "1-2-3", odds: 8.0, prob: 0.12 },
    { code: "1-2-4", odds: 10.0, prob: 0.10 },
    { code: "1-3-2", odds: 12.0, prob: 0.08 },
  ];
  const low = allocateBoatStakes(three, { budget: 200, mode: "dutch" });
  assert.equal(low.insufficientBudget, true);
  assert.equal(low.minBudget, 300);
  assert.deepEqual(low.rows.map(r => r.stake), [100, 100, 0]);
  assert.equal(low.totalStake, 200);

  // Large budget remains O(N log B) fast and exact
  const big = allocateBoatStakes(three, { budget: 1000000, mode: "dutch" });
  assert.equal(big.totalStake, 1000000);
  assert.equal(big.leftover, 0);
  assert.equal(big.gamiCount, 0);
  assert.ok(big.rows.every(r => r.stake % 100 === 0 && r.stake > 0));

  const memo = formatBoatStakeMemo(dutch, { title: "2026-12-27 桐生1R 3連単 EV TOP10（払戻均等）" });
  assert.match(memo, /投資 1,000円（2点） \/ 合成 1\.50倍/);
  assert.match(memo, /1-2-3\s+700円/);
  assert.match(memo, /全点プラス回収/);
  // Getting the stake back is not a profit.
  const even = allocateBoatStakes(three.map(t => ({ ...t, odds: 3.0 })), { budget: 3000, mode: "equal" });
  assert.equal(even.minProfit, 0);
  assert.match(formatBoatStakeMemo(even), /トリガミなし・最低±0円/);
});

test("evaluateBoatResultEv checks T-4m EV Top 10 and Quinella EV>=1.0 hits and ROI", () => {
  const trifecta = TRIFECTA_CODES.slice(0, 15).map((code, idx) => [code, 0.08 - idx * 0.004, Number(code[0])]);
  const autoOdds = new Map(trifecta.map(([code], idx) => [code, 10 + idx * 5]));
  // Boost 1-2-4 to highest EV
  autoOdds.set("1-2-4", 40.0);
  const autoQuinella = new Map([["1=2", 8.0], ["1=3", 4.0], ["2=3", 6.0]]);
  const result = {
    payouts: {
      trifecta: [{ combination: "1-2-4", amount: 3500 }],
      quinella: [{ combination: "1-2", amount: 680 }], // hyphen format normalized to 1=2
    },
  };
  const ev = evaluateBoatResultEv(result, trifecta, { autoOdds, autoQuinella });
  assert.ok(ev?.trifecta);
  assert.equal(ev.trifecta.top10Hit, true);
  assert.equal(ev.trifecta.top10Rank, 1);
  assert.ok(Math.abs(ev.trifecta.top10Roi - 3.5) < 1e-12);
  assert.equal(ev.trifecta.plusHit, true);
  assert.ok(ev?.quinella);
  assert.equal(ev.quinella.code, "1=2");
  assert.equal(ev.quinella.plusHit, true);
  assert.ok(ev.quinella.plusRoi > 0);
});


