import assert from "node:assert/strict";
import test from "node:test";
import { analyzeProgramRows, coverage, formatCoverage, formatExclusionSummary, programRows } from "../boatrace/program-board.mjs";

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

test("show missing history for valid frames only, including on a live match", () => {
  const partial = { ...scores, races: [{ ...row, missing_history: [6, 6, 5, -1, "4", "<b>"] }] };
  assert.deepEqual(programRows(program, scores, null, now)[0].missingHistory, []);
  assert.deepEqual(programRows(program, partial, live({}), now)[0].missingHistory, [5, 6]);
});

test("never attach estimates to an incompatible program, scratch, refund, or preview-missing race", () => {
  for (const change of [{ date: "2026-12-17" }, { fetched_at: "old" },
    { races: [{ ...row, ids: [...ids].reverse() }] }]) {
    assert.deepEqual(programRows(program, { ...scores, ...change }, null, now), []);
  }
  for (const fields of [
    { refundFrames: [1] },
    { result: { refunds: [2] } },
    { scratchedRace: true },
    { previewMissingFrames: [1] },
    { boats: boats.slice(1) },
    { boats: [...boats.slice(0, 5), { frame: 6, reg: 7 }] },
  ]) {
    assert.deepEqual(programRows(program, scores, live(fields), now), []);
  }
  const old = { ...live({ refundFrames: [1] }), date: "2026-12-17" };
  assert.equal(programRows(program, scores, old, now).length, 1);
});

test("exclude cancelled/missing races when Open API has the same-day payload and report exact breakdown", () => {
  const twoVenueProgram = {
    ...time,
    venues: {
      "01": [
        [1, "09:15", "", entries],
        [2, "09:45", "", entries], // unscored (e.g. incomplete program data)
      ],
      "02": [
        [1, "10:00", "", entries],
        [2, "10:30", "", entries],
      ],
      "03": [
        [1, "11:00", "", entries], // cancelled/missing venue in Open API
      ],
    },
  };
  const twoVenueScores = {
    ...time,
    races: [
      { ...row, venue: "01", number: 1 },
      { ...row, venue: "02", number: 1 },
      { ...row, venue: "02", number: 2 },
      { ...row, venue: "03", number: 1 },
    ],
  };
  const openApiLive = {
    date,
    source: "openapi",
    venues: {
      "01": [{ rno: 1, boats }],
      "02": [
        { rno: 1, boats, refundFrames: [3] },
        { rno: 2, boats, previewMissingFrames: [4] },
      ],
    },
  };
  const { rows, counts } = analyzeProgramRows(twoVenueProgram, twoVenueScores, openApiLive, now);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].venue, "01");
  assert.deepEqual(counts, {
    total: 5,
    unscored: 1,
    scratched: 0,
    refund: 1,
    previewMissing: 1,
    changed: 0,
    missingLive: 1,
  });
  assert.equal(
    formatExclusionSummary(counts),
    "除外 4R（返還 1・展示欠測 1・中止・未配信 1・算出不可 1）",
  );

  // Official fallback should NOT mark races missingLive when venues differ
  const officialLive = { date, source: "official", venues: { "01": [{ rno: 1, boats }] } };
  const fb = analyzeProgramRows(twoVenueProgram, twoVenueScores, officialLive, now);
  assert.equal(fb.counts.missingLive, 0);
  assert.equal(fb.rows.length, 4);
});

test("formatCoverage labels mode, filters, EV-filtered totals, and morning board reference", () => {
  const normal = formatCoverage(top, 3, false, {
    mode: "直前モード（展示反映後）",
    boardRef: { count: 3, mass: 0.4 },
  });
  assert.equal(normal.showOptions, true);
  assert.equal(normal.size, 3);
  assert.match(normal.caption, /直前モード（展示反映後）/);
  assert.match(normal.caption, /43\.8%/);
  assert.match(normal.caption, /朝・出走表のみ 3点 40\.0%/);

  const evFiltered = formatCoverage(top.slice(0, 2), 2, false, {
    mode: "出走表モード（API詳細反映）",
    filterLabel: "EV≥1.0",
    showOptions: false,
    showTotalHint: true,
  });
  assert.equal(evFiltered.showOptions, false);
  assert.equal(evFiltered.size, 2);
  assert.match(evFiltered.caption, /EV≥1\.0 2点の合計確率 37\.5%（全120通り比）/);
});

test("analyzeProgramRows annotates T-4m odds status, course change, major race tag, c1Win, and imminent deadline", () => {
  const trifecta = Array(120).fill(null);
  trifecta[0] = 15.2;
  const oddsFeed = {
    date,
    races: {
      "01-1": { ids, lead_sec: 235, trifecta },
    },
  };
  const liveRace = live({
    gradeLabel: "SG",
    preview: { exhCount: 6, hasCourseChange: true },
  });
  const [r] = programRows(program, scores, liveRace, now, oddsFeed);
  assert.equal(r.oddsStatus, "captured");
  assert.equal(r.majorTag, "SG");
  assert.equal(r.isMajor, true);
  assert.equal(r.hasCourseChange, true);
  assert.equal(r.c1Win, 0.2);
  assert.equal(r.imminent, true); // 1 second before deadline

  // The tag follows the stated grade and the name of the race itself, never the name of the series.
  const tag = (series, name, grade, fields) => {
    const card = [1, "09:15", series, entries, name, ...(grade === undefined ? [] : [{ g: grade }])];
    return programRows({ ...time, venues: { "01": [card] } }, scores, fields ? live(fields) : null, now)[0].majorTag;
  };
  assert.equal(tag("多摩川カップ", "準優勝戦", 5), "準優");
  assert.equal(tag("多摩川カップ", "優勝戦", 5), "優勝");
  assert.equal(tag("多摩川カップ", "予選特選", 5), "特選");
  assert.equal(tag("BTS横浜開設19周年記念", "予選", 5), "");
  assert.equal(tag("歳末特選・福岡ソフトバンクホークス杯", "一般", 5), "");
  assert.equal(tag("企業杯メモリアル競走", "予選", 5), "");
  assert.equal(tag("企業杯メモリアル競走", "予選"), "");
  assert.equal(tag("ボートレースメモリアル", "予選"), "SG");
  assert.equal(tag("クイーンズクライマックス", "トライアル", 6), "PG1");
  assert.equal(tag("優勝争奪杯", "", 5, { title: "優勝争奪杯", subtitle: "準優勝戦", gradeNumber: 5, gradeLabel: "一般" }), "準優");

  // Provisional odds (>270s) and mismatched lineup rejection
  const provFeed = { date, races: { "01-1": { ids, lead_sec: 500, trifecta } } };
  assert.equal(programRows(program, scores, liveRace, now, provFeed)[0].oddsStatus, "provisional");
  const badIdsFeed = { date, races: { "01-1": { ids: [...ids].reverse(), lead_sec: 235, trifecta } } };
  assert.equal(programRows(program, scores, liveRace, now, badIdsFeed)[0].oddsStatus, null);
  const wrongDateFeed = { date: "2026-12-19", races: { "01-1": { ids, lead_sec: 235, trifecta } } };
  assert.equal(programRows(program, scores, liveRace, now, wrongDateFeed)[0].oddsStatus, null);
});

