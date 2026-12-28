import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import {
  allocateStake,
  buildExactFormations,
  computeWideProbs,
  decodeRaceAutoOdds,
  effectiveDeadlineClock,
  expandFormationBlock,
  fetchJraOddsIndex,
  fetchJraRaceOdds,
  formatAllocationCopyMemo,
  formatFormationCopyMemo,
  isOlderFeed,
  jraOddsScheduleInfo,
  rankTopEvTrifectas,
  rankWideEv,
} from "../../jra/live-odds.mjs";
import { COND_CODE, GRADE_ORD, SEX_CODE, SURF_CODE, logPrizeVal, predictRace } from "../../jra/race-model.mjs";

function makeDetail(horses, oddsMap, overrides = {}) {
  const n = horses.length;
  const t = [];
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      if (j === i) continue;
      for (let k = 0; k < n; k++) {
        if (k === i || k === j) continue;
        const key = `${horses[i]}-${horses[j]}-${horses[k]}`;
        const val = oddsMap.get(key);
        t.push(val != null ? Math.round(val * 10) : 0);
      }
    }
  }
  return {
    date: "2026-12-20",
    rid: "202606050611",
    venue: "06",
    number: 11,
    n,
    horses,
    hids: horses.map(u => `202310${String(u).padStart(4, "0")}`),
    scratched: [],
    start_time: "15:40",
    deadline: "15:39",
    odds_updated: "15:36",
    fetched_at: "2026-12-20T15:36:05+09:00",
    lead_sec: 175,
    scale: 10,
    t,
    ...overrides,
  };
}

function makeActiveRace(horses, overrides = {}) {
  return {
    date: "2026-12-20",
    jyo: "06",
    isPreset: false,
    race: {
      rid: "202606050611",
      rno: 11,
      time: "15:40",
      deadline: null,
      horses: horses.map(u => ({ u, w: Math.min(8, Math.ceil(u / 2)), hid: `202310${String(u).padStart(4, "0")}`, name: `馬${u}` })),
      ...overrides,
    },
  };
}

function assertLosslessFormationInvariant(inputItems, blocks, order = "ev") {
  const expectedKeys = new Set(inputItems.map(it => `${it.u1}-${it.u2}-${it.u3}`));
  const seenKeys = new Set();
  let totalCount = 0;

  for (let idx = 0; idx < blocks.length; idx++) {
    const b = blocks[idx];
    // Strict ascending numeric sort in A, B, C
    for (const arr of [b.first, b.second, b.third]) {
      assert.ok(arr.length >= 1);
      for (let i = 1; i < arr.length; i++) {
        assert.ok(arr[i - 1] < arr[i], `Non-ascending horses in block ${b.display}`);
      }
    }

    const triples = expandFormationBlock(b.first, b.second, b.third);
    assert.equal(triples.length, b.count, `Count mismatch in ${b.display}`);
    assert.equal(b.tickets.length, b.count);
    totalCount += triples.length;

    // Verify no ghost/unused horses appear in A, B, C
    const usedA = new Set(triples.map(t => t[0]));
    const usedB = new Set(triples.map(t => t[1]));
    const usedC = new Set(triples.map(t => t[2]));
    assert.deepEqual(b.first, Array.from(usedA).sort((x, y) => x - y));
    assert.deepEqual(b.second, Array.from(usedB).sort((x, y) => x - y));
    assert.deepEqual(b.third, Array.from(usedC).sort((x, y) => x - y));

    for (const [a, bNum, c] of triples) {
      assert.ok(a !== bNum && bNum !== c && a !== c);
      const key = `${a}-${bNum}-${c}`;
      assert.ok(expectedKeys.has(key), `Surplus ticket ${key} leaked into ${b.display}`);
      assert.ok(!seenKeys.has(key), `Duplicate ticket ${key} across formation blocks`);
      seenKeys.add(key);
    }

    // Verify block stats and ordering
    const maxEv = Math.max(...b.tickets.map(t => t.ev));
    const avgEv = b.tickets.reduce((s, t) => s + t.ev, 0) / b.count;
    const totalProb = b.tickets.reduce((s, t) => s + t.prob, 0);
    assert.ok(Math.abs(b.maxEv - maxEv) < 1e-12);
    assert.ok(Math.abs(b.avgEv - avgEv) < 1e-12);
    assert.ok(Math.abs(b.totalProb - totalProb) < 1e-12);

    if (idx > 0 && order === "prob") {
      assert.ok(blocks[idx - 1].totalProb >= b.totalProb, "Blocks not sorted by totalProb desc");
    } else if (idx > 0) {
      const prev = blocks[idx - 1];
      assert.ok(
        prev.maxEv > b.maxEv - 1e-12
          || (Math.abs(prev.maxEv - b.maxEv) < 1e-12 && prev.avgEv >= b.avgEv - 1e-12),
        `Blocks not sorted by maxEv desc -> avgEv desc: ${prev.maxEv} vs ${b.maxEv}`,
      );
    }
  }

  assert.equal(totalCount, expectedKeys.size, "Total tickets across blocks must equal input size");
  assert.equal(seenKeys.size, expectedKeys.size, "Coverage must equal input set with zero omissions");
}

test("decodeRaceAutoOdds validates date, rid, horse numbers, hids, zeros and late scratches", () => {
  const horses = [1, 2, 3, 4];
  const oddsMap = new Map([
    ["1-2-3", 12.5],
    ["1-2-4", 0], // zero / unavailable -> omitted
    ["4-3-2", 999.9],
  ]);
  const detail = makeDetail(horses, oddsMap);
  const active = makeActiveRace(horses);

  const decoded = decodeRaceAutoOdds(detail, active);
  assert.ok(decoded);
  assert.equal(decoded.map.get("1-2-3"), 12.5);
  assert.equal(decoded.map.has("1-2-4"), false);
  assert.equal(decoded.map.get("4-3-2"), 999.9);
  assert.equal(decoded.meta.validCount, 2);
  assert.equal(decoded.meta.totalCount, 24);

  // Strict mismatch rejections
  assert.equal(decodeRaceAutoOdds({ ...detail, date: "2026-12-19" }, active), null);
  assert.equal(decodeRaceAutoOdds({ ...detail, rid: "202606050612" }, active), null);
  assert.equal(decodeRaceAutoOdds({ ...detail, horses: [1, 2, 3, 5] }, active), null);
  assert.equal(decodeRaceAutoOdds({ ...detail, hids: ["wrong", ...detail.hids.slice(1)] }, active), null);
  assert.equal(decodeRaceAutoOdds({ ...detail, t: detail.t.slice(1) }, active), null);

  // Silently missing horse #4 (not in scratched) -> rejected
  const detail3 = makeDetail([1, 2, 3], new Map([["1-2-3", 15.0]]));
  assert.equal(decodeRaceAutoOdds(detail3, active), null);

  // Late scratch #4 explicitly declared in detail.scratched -> accepted with lateScratched=[4]
  const detail3Scr = makeDetail([1, 2, 3], new Map([["1-2-3", 15.0]]), { scratched: [4] });
  const decScr = decodeRaceAutoOdds(detail3Scr, active);
  assert.ok(decScr);
  assert.deepEqual(decScr.meta.lateScratched, [4]);
  assert.equal(decScr.map.get("1-2-3"), 15.0);
});

test("rankTopEvTrifectas sorts by EV, supports manual override, EV>=1 filter, and late-scratch renormalization", () => {
  const horses = [2, 10, 12, 18].map(u => ({ u }));
  const trifecta = [
    [0, 1, 2, 0.25], // 2-10-12
    [1, 0, 2, 0.20], // 10-2-12
    [2, 0, 1, 0.15], // 12-2-10
    [0, 2, 1, 0.10], // 2-12-10
    [0, 1, 3, 0.15], // 2-10-18 (touches 18)
    [3, 0, 1, 0.15], // 18-2-10 (touches 18)
  ];
  const autoOdds = new Map([
    ["2-10-12", 4.0],  // EV = 1.00
    ["10-2-12", 3.0],  // EV = 0.60
    ["12-2-10", 12.0], // EV = 1.80
    ["2-12-10", 10.0], // EV = 1.00 (tie with 2-10-12 -> lower prob ranks after!)
    ["2-10-18", 20.0], // EV = 3.00
  ]);
  // Manual override takes priority over auto
  const manualOdds = new Map([["3t:10-2-12", 15.0]]); // EV = 3.00, prob 0.20 > 2-10-18 prob 0.15!

  const res = rankTopEvTrifectas(horses, trifecta, { autoOdds, manualOdds, limit: 60 });
  assert.equal(res.totalWithOdds, 5);
  assert.equal(res.plusCount, 5);
  assert.equal(res.hasAuto, true);
  assert.equal(res.hasManual, true);
  assert.deepEqual(
    res.items.map(x => [x.code, x.source]),
    [
      ["10-2-12", "manual"], // EV 3.00, prob 0.20
      ["2-10-18", "auto"],   // EV 3.00, prob 0.15
      ["12-2-10", "auto"],   // EV 1.80
      ["2-10-12", "auto"],   // EV 1.00, prob 0.25
      ["2-12-10", "auto"],   // EV 1.00, prob 0.10
    ],
  );

  // The same tickets by probability, whatever their EV
  const likely = rankTopEvTrifectas(horses, trifecta, { autoOdds, manualOdds, limit: 4, order: "prob" });
  assert.deepEqual(likely.items.map(x => x.code), ["2-10-12", "10-2-12", "2-10-18", "12-2-10"]);
  assert.deepEqual(likely.items.map(x => x.probRank), [1, 2, 3, 4]);
  assert.deepEqual([likely.totalWithOdds, likely.plusCount], [5, 5]);

  // EV >= 1.0 filter with lower odds
  const autoLow = new Map([["2-10-12", 5.0], ["10-2-12", 3.0]]);
  const plusOnly = rankTopEvTrifectas(horses, trifecta, { autoOdds: autoLow, onlyPlusEv: true, limit: 20 });
  assert.equal(plusOnly.items.length, 1);
  assert.equal(plusOnly.items[0].code, "2-10-12");

  // Late scratch horse 18 -> drops triples with 18 and renormalizes remaining mass (0.70 -> 1.00)
  const resScr = rankTopEvTrifectas(horses, trifecta, { autoOdds, scratched: [18], limit: 60 });
  assert.equal(resScr.renormalized, true);
  assert.ok(resScr.items.every(it => it.u1 !== 18 && it.u2 !== 18 && it.u3 !== 18));
  const item21012 = resScr.items.find(it => it.code === "2-10-12");
  assert.ok(Math.abs(item21012.prob - 0.25 / 0.70) < 1e-12);
  assert.ok(Math.abs(item21012.ev - (0.25 / 0.70) * 4.0) < 1e-12);
});

test("buildExactFormations merges 1-2.3.4-4.5.6 self-exclusion case cleanly with zero surplus", () => {
  const triples = [
    [1, 2, 4], [1, 2, 5], [1, 2, 6],
    [1, 3, 4], [1, 3, 5], [1, 3, 6],
    [1, 4, 5], [1, 4, 6],
  ];
  const items = triples.map(([u1, u2, u3], i) => ({
    u1, u2, u3, code: `${u1}-${u2}-${u3}`, prob: 0.01, odds: 150 - i * 5, ev: 1.5 - i * 0.05, probRank: i + 1, source: "auto",
  }));
  const blocks = buildExactFormations(items);
  assertLosslessFormationInvariant(items, blocks);
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].display, "1 - 2.3.4 - 4.5.6");
  assert.equal(blocks[0].copyLine, "1-2.3.4-4.5.6 (8点)");
  assert.equal(blocks[0].count, 8);
});

test("buildExactFormations handles two-digit horses (10..18), multi-head merges, and exact 3-horse box", () => {
  // Unambiguous 2-digit notation: 1-12-3 vs 1-1.2-3
  const twoDigit = [
    [1, 12, 3], [1, 12, 18], [1, 10, 3], [1, 10, 18],
    [2, 10, 3], [2, 10, 18], [2, 12, 3], [2, 12, 18],
  ].map(([u1, u2, u3], i) => ({
    u1, u2, u3, code: `${u1}-${u2}-${u3}`, prob: 0.005, odds: 300, ev: 1.5 - i * 0.01, probRank: i + 1, source: "auto",
  }));
  const tdBlocks = buildExactFormations(twoDigit);
  assertLosslessFormationInvariant(twoDigit, tdBlocks);
  assert.equal(tdBlocks.length, 1);
  assert.equal(tdBlocks[0].display, "1.2 - 10.12 - 3.18");
  assert.equal(tdBlocks[0].copyLine, "1.2-10.12-3.18 (8点)");

  // Exact 3-horse box across 10, 14, 18
  const boxNums = [10, 14, 18];
  const boxItems = [];
  for (const a of boxNums) {
    for (const b of boxNums) {
      if (b === a) continue;
      for (const c of boxNums) {
        if (c === a || c === b) continue;
        boxItems.push({ u1: a, u2: b, u3: c, code: `${a}-${b}-${c}`, prob: 0.01, odds: 180, ev: 1.8, probRank: 1, source: "auto" });
      }
    }
  }
  const boxBlocks = buildExactFormations(boxItems);
  assertLosslessFormationInvariant(boxItems, boxBlocks);
  assert.equal(boxBlocks.length, 1);
  assert.equal(boxBlocks[0].display, "10.14.18 - 10.14.18 - 10.14.18");
  assert.equal(boxBlocks[0].count, 6);

  // Two-head self-exclusion merge: (1 - 2.3.4 - 4.5.6) + (2 - 1.3.4 - 4.5.6) -> 1.2 - 1.2.3.4 - 4.5.6 (16点)
  const sym = [
    ...expandFormationBlock([1], [2, 3, 4], [4, 5, 6]),
    ...expandFormationBlock([2], [1, 3, 4], [4, 5, 6]),
  ].map(([u1, u2, u3], i) => ({
    u1, u2, u3, code: `${u1}-${u2}-${u3}`, prob: 0.01, odds: 140, ev: 1.4 + i * 0.01, probRank: i + 1, source: "auto",
  }));
  const symBlocks = buildExactFormations(sym);
  assertLosslessFormationInvariant(sym, symBlocks);
  assert.equal(symBlocks.length, 1);
  assert.equal(symBlocks[0].display, "1.2 - 1.2.3.4 - 4.5.6");
  assert.equal(symBlocks[0].count, 16);

  // Copy memo formatting
  const memo = formatFormationCopyMemo(symBlocks, { title: "中山11R EV TOP60", totalTickets: 16 });
  assert.match(memo, /中山11R EV TOP60（計16点 \/ 1組）/);
  assert.match(memo, /1\.2-1\.2\.3\.4-4\.5\.6 \(16点\)/);
});

test("buildExactFormations preserves exact lossless invariant across 100 randomized 18-horse Top-60 stress cases", () => {
  // Deterministic PRNG (xorshift32)
  let seed = 0x20261220;
  const rand = () => {
    seed ^= seed << 13;
    seed ^= seed >>> 17;
    seed ^= seed << 5;
    return (seed >>> 0) / 4294967296;
  };

  for (let trial = 0; trial < 100; trial++) {
    const nHorses = trial < 70 ? 18 : 6 + (trial % 12);
    const targetCount = 1 + Math.floor(rand() * 60);
    const pool = new Set();
    const items = [];

    // Mix realistic clustered picks (biased toward a subset of heads/legs) and uniform random picks.
    const clustered = trial % 2 === 0;
    const hotHeads = [1, 2, 3, 10, 12, 18].filter(u => u <= nHorses);
    const hotLegs = [1, 2, 3, 4, 5, 10, 12, 15, 18].filter(u => u <= nHorses);

    let guard = 0;
    while (items.length < targetCount && guard++ < 5000) {
      let u1, u2, u3;
      if (clustered && rand() < 0.8 && hotHeads.length >= 2 && hotLegs.length >= 3) {
        u1 = hotHeads[Math.floor(rand() * hotHeads.length)];
        u2 = hotLegs[Math.floor(rand() * hotLegs.length)];
        u3 = hotLegs[Math.floor(rand() * hotLegs.length)];
      } else {
        u1 = 1 + Math.floor(rand() * nHorses);
        u2 = 1 + Math.floor(rand() * nHorses);
        u3 = 1 + Math.floor(rand() * nHorses);
      }
      if (u1 === u2 || u2 === u3 || u1 === u3) continue;
      const key = `${u1}-${u2}-${u3}`;
      if (pool.has(key)) continue;
      pool.add(key);
      const prob = 0.0005 + rand() * 0.03;
      const odds = Math.round((5 + rand() * 1500) * 10) / 10;
      items.push({ u1, u2, u3, code: key, prob, odds, ev: prob * odds, probRank: items.length + 1, source: "auto" });
    }

    const blocks = buildExactFormations(items);
    assertLosslessFormationInvariant(items, blocks);
    assert.ok(blocks.length <= items.length);
  }
});

test("end-to-end TURFRATE v3 18-horse race produces exact lossless EV Top 60 formations", async () => {
  const [model, today] = await Promise.all([
    readFile(new URL("../../jra/data/model_params.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(new URL("../../jra/data/today_races.json", import.meta.url), "utf8").then(JSON.parse),
  ]);
  const allRaces = [];
  for (const [d, venues] of Object.entries(today.days || {})) {
    for (const [jyo, list] of Object.entries(venues)) {
      for (const r of list) allRaces.push({ date: d, jyo, race: r });
    }
  }
  const picked = allRaces.find(x => x.race.horses.length === 18) || allRaces[0];
  assert.ok(picked, "Expected a race in today_races.json");
  const { race } = picked;
  const gradeOrd = GRADE_ORD[race.grade] ?? 2;
  const raceCtx = [
    SURF_CODE[race.surf] ?? 0, race.dist, COND_CODE[race.cond] ?? 0, gradeOrd,
    ...(race.biases || [0, 0, 0, 0, 0]), logPrizeVal(race.prize, gradeOrd),
    race.wtc && /ハンデ/.test(race.wtc) ? 1.0 : 0.0,
  ];
  const entries = race.horses.map(h => [
    h.u, h.w, SEX_CODE[h.sex] ?? 0, h.age, h.wt, h.alw || 0, h.blk || 0, h.st === "栗東" ? 1 : 0, h.hw, h.hwd,
  ]);
  const snaps = race.horses.map(h => h.snap);
  const pred = predictRace(model, raceCtx, entries, snaps, true);

  // Build synthetic market odds around model probabilities with realistic noise.
  const autoOdds = new Map();
  let s = 1234567;
  const rng = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
  for (const [a, b, c, p] of pred.trifecta) {
    const code = `${race.horses[a].u}-${race.horses[b].u}-${race.horses[c].u}`;
    const noisy = Math.max(1.1, Math.round((0.725 / Math.max(1e-6, p)) * (0.55 + rng() * 1.15) * 10) / 10);
    autoOdds.set(code, Math.min(99999.9, noisy));
  }

  for (const limit of [20, 40, 60]) {
    const ranked = rankTopEvTrifectas(race.horses, pred.trifecta, { autoOdds, limit });
    assert.equal(ranked.items.length, Math.min(limit, pred.trifecta.length));
    const blocks = buildExactFormations(ranked.items);
    assertLosslessFormationInvariant(ranked.items, blocks);

    // The page shows the likeliest tickets first. The order of the blocks follows, their content does not change.
    const likely = rankTopEvTrifectas(race.horses, pred.trifecta, { autoOdds, limit, order: "prob" });
    const top = pred.trifecta.map(r => r[3]).sort((a, b) => b - a).slice(0, limit);
    assert.deepEqual(likely.items.map(it => it.prob), top);
    const byProb = buildExactFormations(likely.items, { order: "prob" });
    assertLosslessFormationInvariant(likely.items, byProb, "prob");
    for (const { tickets } of byProb) assert.deepEqual(tickets, tickets.slice().sort((a, b) => b.prob - a.prob));
    const compact = list => list.map(b => b.compact).sort();
    assert.deepEqual(compact(byProb), compact(buildExactFormations(likely.items)));
  }
});

test("jraOddsScheduleInfo and fetchers handle schedule transitions and SHA fallback", async () => {
  const active = makeActiveRace([1, 2, 3, 4], { time: "15:40", deadline: null });
  assert.equal(effectiveDeadlineClock("2026-12-20", "15:40"), "15:39");
  assert.equal(effectiveDeadlineClock("2026-12-20", "15:40", "15:35"), "15:35");

  // 15:20 JST -> upcoming (19m before 15:39 deadline), wakes at T-235s
  const up = jraOddsScheduleInfo(active, null, null, Date.parse("2026-12-20T15:20:00+09:00"));
  assert.equal(up.state, "upcoming");
  assert.match(up.message, /15:39.*15:35頃/);
  assert.ok(up.nextPollMs > 0);

  // 15:35:10 JST -> imminent, polls every 20s
  const imm = jraOddsScheduleInfo(active, null, null, Date.parse("2026-12-20T15:35:10+09:00"));
  assert.equal(imm.state, "imminent");
  assert.equal(imm.nextPollMs, 20000);

  // Up to T-235s one timer, down to T-180s every 20s, until 90s after the deadline every 45s
  const deadline = Date.parse("2026-12-20T15:39:00+09:00");
  const at = lead => {
    const { state, nextPollMs } = jraOddsScheduleInfo(active, null, null, deadline - lead * 1000);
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

  // The collector noted a delay to 15:50 -> polling follows the new deadline, also after the old one has passed
  const note = { start_time: "15:50", explicit_deadline: null, deadline: "15:49", updated_at: "2026-12-20T15:34:35+09:00" };
  const delayed = (clock, ar = active) => jraOddsScheduleInfo(ar, note, null, Date.parse(`2026-12-20T${clock}+09:00`));
  assert.deepEqual([delayed("15:35:10").state, delayed("15:35:10").nextPollMs], ["upcoming", 595000]);
  assert.match(delayed("15:42:00").message, /変更後の締切予定 15:49（15:50発走）.*15:45頃/);
  assert.equal(delayed("15:42:00").nextPollMs, 185000);
  assert.deepEqual([delayed("15:45:10").state, delayed("15:45:10").nextPollMs], ["imminent", 20000]);
  assert.match(delayed("15:45:10").message, /変更後の締切予定 15:49/);
  assert.deepEqual([delayed("15:50:40").state, delayed("15:50:40").nextPollMs], ["closed", null]);
  assert.match(delayed("15:50:40").message, /記録なし/);
  assert.equal(delayed("15:42:00", { ...active, race: { ...active.race, result: { order: [] } } }).state, "closed");
  assert.doesNotMatch(up.message + imm.message, /変更後/);

  // 15:42 JST -> closed, no poll
  const cls = jraOddsScheduleInfo(active, null, null, Date.parse("2026-12-20T15:42:00+09:00"));
  assert.equal(cls.state, "closed");
  assert.equal(cls.nextPollMs, null);

  // Listed in the index without a readable detail file -> not reported as a missing record
  const unread = jraOddsScheduleInfo(active, { file: "odds/202606050611.json" }, null, Date.parse("2026-12-20T15:42:00+09:00"));
  assert.equal(unread.state, "closed");
  assert.match(unread.message, /記録はありますが/);

  // A copy published before the one on display is recognised
  const feedAt = (date, time) => ({ date, updated_at: `${date}T${time}+09:00`, races: {} });
  assert.equal(isOlderFeed(feedAt("2026-12-20", "15:35:00"), feedAt("2026-12-20", "15:30:00")), true);
  assert.equal(isOlderFeed(feedAt("2026-12-20", "15:35:00"), feedAt("2026-12-20", "15:35:00")), false);
  assert.equal(isOlderFeed(feedAt("2026-12-20", "15:35:00"), feedAt("2026-12-26", "09:00:00")), false);
  assert.equal(isOlderFeed(feedAt("2026-12-26", "09:00:00"), feedAt("2026-12-20", "15:35:00")), true);
  assert.equal(isOlderFeed(null, feedAt("2026-12-20", "15:35:00")), false);
  assert.equal(isOlderFeed(feedAt("2026-12-20", "15:35:00"), null), false);
  // A copy without a readable time never replaces one that has it, and never blocks one that has it.
  const timed = feedAt("2026-12-20", "15:35:00");
  const untimed = { ...timed, updated_at: null };
  assert.equal(isOlderFeed(timed, untimed), true);
  assert.equal(isOlderFeed(untimed, timed), false);
  assert.equal(isOlderFeed(untimed, untimed), false);
  // Two versions published within the same second differ by their races.
  for (const feed of [timed, untimed]) {
    const one = { ...feed, races: { 202609050601: {} } };
    const two = { ...feed, races: { 202609050601: {}, 202609050602: {} } };
    assert.equal(isOlderFeed(two, one), true);
    assert.equal(isOlderFeed(one, two), false);
    assert.equal(isOlderFeed(two, two), false);
  }

  // Captured -> shows fetched time & stops polling
  const cap = jraOddsScheduleInfo(active, null, {
    startTime: "15:40", deadline: "15:39", oddsUpdated: "15:35",
    fetchedAt: "2026-12-20T15:35:05+09:00", validCount: 24, totalCount: 24, lateScratched: [],
  }, Date.parse("2026-12-20T15:36:00+09:00"));
  assert.equal(cap.state, "captured");
  assert.match(cap.badge, /取得済 15:35/);
  assert.equal(cap.nextPollMs, null);

  // Fetcher SHA pinning + direct branch fallback + unsafe filePath rejection
  const sha = "a".repeat(40);
  const urls = [];
  const mockFetch = async url => {
    urls.push(url);
    if (url.includes("/commits/jra-odds")) return { ok: true, text: async () => sha };
    if (url.endsWith("/odds.json")) return { ok: true, json: async () => ({ date: "2026-12-20", races: {} }) };
    if (url.endsWith("/odds/202606050611.json")) {
      return { ok: true, json: async () => ({ rid: "202606050611", horses: [1, 2, 3], t: [10, 20, 30, 40, 50, 60] }) };
    }
    return { ok: false };
  };
  const idxRes = await fetchJraOddsIndex(mockFetch);
  assert.equal(idxRes.revision, sha);
  assert.equal(idxRes.feed.date, "2026-12-20");
  assert.ok(urls.some(u => u.includes(`/${sha}/odds.json`)));

  const raceRes = await fetchJraRaceOdds("odds/202606050611.json", sha, mockFetch);
  assert.equal(raceRes.rid, "202606050611");
  // Path traversal rejected
  assert.equal(await fetchJraRaceOdds("../secrets.json", sha, mockFetch), null);
});

test("official wide odds replace the estimate, and an unsound table is not used", () => {
  const u = [1, 2, 3, 4], odds = new Map();
  for (const a of u) for (const b of u) for (const c of u) if (a !== b && a !== c && b !== c) odds.set(`${a}-${b}-${c}`, 17.4);
  const card = { date: "2026-12-20", race: { rid: "202606050611", time: "15:40",
    horses: u.map(x => ({ u: x, hid: `202310${String(x).padStart(4, "0")}` })) } };
  const t = [15, 18, 20, 24, 0, 0, 30, 30, 40, 45, 50, 61]; // 1-2, 1-3, 1-4 (no votes), 2-3, 2-4, 3-4
  const read = wide => decodeRaceAutoOdds({ ...makeDetail(u, odds), wide }, card);
  const { map, wide } = read({ odds_updated: "15:35", t });
  assert.equal(wide.oddsUpdated, "15:35");
  assert.deepEqual([...wide.map], [["1-2", [1.5, 1.8]], ["1-3", [2, 2.4]], ["2-3", [3, 3]], ["2-4", [4, 4.5]], ["3-4", [5, 6.1]]]);
  for (const bad of [undefined, {}, { t: t.slice(2) }, { t: [18, 15, ...t.slice(2)] }, { t: [15, null, ...t.slice(2)] }, { t: [5, 18, ...t.slice(2)] }]) {
    const race = read(bad);
    assert.ok(race.map.size === 24 && race.wide === null, "the trifecta odds stay");
  }
  const tri = [];
  for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) for (let k = 0; k < 4; k++) if (i !== j && i !== k && j !== k) tri.push([i, j, k, 1 / 24]);
  const ranked = rankWideEv(card.race.horses, tri, { autoOdds: map, wideOdds: wide.map });
  assert.deepEqual(ranked.items.map(x => [x.code, x.odds, x.oddsMax]),
    [["3-4", 5, 6.1], ["2-4", 4, 4.5], ["2-3", 3, 3], ["1-3", 2, 2.4], ["1-2", 1.5, 1.8]]);
  assert.ok(Math.abs(ranked.items[0].ev - 2.5) < 1e-9, "the lowest payout decides the EV");
});

test("rankWideEv estimates pair odds from the trifecta pool, drops scratches and refuses thin quotes", () => {
  const horses = [1, 2, 3, 4].map(u => ({ u }));
  const tri = [], odds = new Map();
  for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) for (let k = 0; k < 4; k++) {
    if (i === j || i === k || j === k) continue;
    tri.push([i, j, k, 1 / 24]);
    odds.set(`${i + 1}-${j + 1}-${k + 1}`, 24 * 0.725); // A flat pool: every pair is in half of the orders.
  }
  const flat = rankWideEv(horses, tri, { autoOdds: odds });
  assert.equal(flat.items.length, 6);
  for (const x of flat.items) {
    assert.ok(Math.abs(x.prob - 0.5) < 1e-12);
    assert.ok(Math.abs(x.odds - 1.55) < 1e-9);
    assert.ok(Math.abs(x.ev - 0.775) < 1e-9);
  }
  assert.equal(rankWideEv(horses, tri, { autoOdds: odds, onlyPlusEv: true }).items.length, 0);

  // Horse 4 withdrawn: only three runners are left, so every pair is certain.
  const three = new Map([...odds].filter(([c]) => !c.includes("4")));
  const left = rankWideEv(horses, tri, { autoOdds: three, scratched: [4] });
  assert.deepEqual(left.items.map(x => x.code), ["1-2", "1-3", "2-3"]);
  assert.ok(left.items.every(x => Math.abs(x.prob - 1) < 1e-12 && x.odds === 1));

  assert.equal(rankWideEv(horses, tri, { autoOdds: three }).items.length, 0);
  assert.equal(rankWideEv(horses, tri, {}).items.length, 0);
});

test("computeWideProbs aggregates exact theoretical wide probabilities and renormalizes on late scratches", () => {
  const horses = [8, 2, 5, 1].map(u => ({ u }));
  const tri = [];
  for (let i = 0; i < 4; i++) {
    for (let j = 0; j < 4; j++) {
      for (let k = 0; k < 4; k++) {
        if (i === j || i === k || j === k) continue;
        tri.push([i, j, k, 1 / 24]);
      }
    }
  }
  const full = computeWideProbs(horses, tri);
  assert.equal(full.renormalized, false);
  assert.equal(full.rows.length, 6);
  const sum = full.rows.reduce((s, r) => s + r[2], 0);
  assert.ok(Math.abs(sum - 3.0) < 1e-12, "sum of all wide pair probabilities must equal 3.0");
  for (const [a, b, p] of full.rows) {
    assert.ok(horses[a].u < horses[b].u, "pair indices ordered by ascending horse number");
    assert.ok(Math.abs(p - 0.5) < 1e-12);
  }

  // Scratch horse #8 -> only 3 runners left so every surviving pair hits with probability 1.0.
  const scr = computeWideProbs(horses, tri, { scratched: [8] });
  assert.equal(scr.renormalized, true);
  assert.equal(scr.rows.length, 3);
  assert.deepEqual(scr.rows.map(([a, b]) => `${horses[a].u}-${horses[b].u}`), ["1-2", "1-5", "2-5"]);
  for (const [, , p] of scr.rows) {
    assert.ok(Math.abs(p - 1.0) < 1e-12);
  }

  assert.deepEqual(computeWideProbs([], tri), { rows: [], renormalized: false });
});

test("allocateStake performs discrete 100-yen min-max dutching, equal sizing, and memo formatting", () => {
  const items = [
    { code: "1-2-3", prob: 0.25, odds: 5.0, ev: 1.25 },
    { code: "1-3-2", prob: 0.12, odds: 10.0, ev: 1.20 },
    { code: "2-1-3", prob: 0.05, odds: 25.0, ev: 1.25 },
  ];
  const dutch = allocateStake(items, 3000, { mode: "dutch", unit: 100, exclusive: true });
  assert.equal(dutch.totalStake, 3000);
  assert.equal(dutch.unallocated, 0);
  assert.equal(dutch.selectedCount, 3);
  assert.equal(dutch.skippedCount, 0);
  assert.ok(Math.abs(dutch.syntheticOdds - 1 / (1 / 5 + 1 / 10 + 1 / 25)) < 1e-12);
  assert.ok(Math.abs(dutch.hitProb - 0.42) < 1e-12);
  // Lower odds receives larger stake so payouts are tightly equalized.
  assert.ok(dutch.allocations[0].stake > dutch.allocations[1].stake);
  assert.ok(dutch.allocations[1].stake > dutch.allocations[2].stake);
  assert.ok(dutch.minPayout >= 8000);

  // Equal mode distributes identical multiples of 100 yen and reports remainder.
  const eq = allocateStake(items, 1000, { mode: "equal", unit: 100 });
  assert.equal(eq.totalStake, 900);
  assert.equal(eq.unallocated, 100);
  assert.deepEqual(eq.allocations.map(a => a.stake), [300, 300, 300]);

  // Budget smaller than N * 100 truncates cleanly to affordable top tickets.
  const tiny = allocateStake(items, 200, { mode: "dutch", unit: 100, exclusive: false });
  assert.equal(tiny.selectedCount, 2);
  assert.equal(tiny.skippedCount, 1);
  assert.equal(tiny.totalStake, 200);
  assert.equal(tiny.hitProb, null);
  assert.equal(tiny.syntheticOdds, null); // Two wide tickets can both pay.

  // Large budget finishes with exact budget usage and no loop blowup.
  const large = allocateStake(items, 500000, { mode: "dutch", unit: 100 });
  assert.equal(large.totalStake, 500000);

  // Memo formatting for both 3連単 and ワイド.
  const memo = formatAllocationCopyMemo(dutch, { title: "2026-12-27 中山11R 3連単EV 資金配分" });
  assert.match(memo, /払戻均等 計3,000円 \/ 3点 \/ 合成2\.94倍/);
  assert.match(memo, /1-2-3/);

  const wideAlloc = allocateStake([{ code: "1-2", prob: 0.4, odds: 2.5, oddsMax: 3.1, ev: 1.0 }], 1000, { exclusive: false });
  const wideMemo = formatAllocationCopyMemo(wideAlloc, { title: "ワイド", wide: true });
  assert.match(wideMemo, /2\.5〜3\.1倍 → 払戻下限2,500円/);
});
