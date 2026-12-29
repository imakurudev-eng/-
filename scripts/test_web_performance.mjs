import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { test } from "node:test";
import { formRows } from "../boatrace/refine.mjs";
import { venueData } from "../boatrace/venue-data.mjs";
import { quotedTickets } from "../jra/ticket-index.mjs";

const day = "2026-12-18";
const stub = x => ({ ok: true, json: async () => x });

test("venue requests share a flight, validate dates and never mix stale shards", async () => {
  const calls = [];
  const loader = venueData(day, "02-0123456789abcdef", async url => {
    calls.push(url);
    if (url.includes("venues")) return stub({ jcd: "02", as_of: "2026-12-17", courses: {}, affinity: {} });
    if (url.includes("affinity")) return stub({ _as_of: day, 4000: { "02": [1], "03": [2] } });
    return stub({ as_of: day, counts: { 4000: { "02": [[1]] } } });
  });
  const [a,b] = await Promise.all([loader.ensure("02"),loader.ensure("02")]);
  assert.equal(a, b);
  assert.deepEqual(a.affinity[4000], [1]);
  assert.deepEqual((await loader.ensure("03")).affinity[4000], [2]);
  assert.equal(calls.length, 3);
});

test("a failed venue is retryable", async () => {
  let available = false;
  const loader = venueData(day, "05-0123456789abcdef", async () => {
    if (!available) throw Error("network");
    return stub({ jcd: "05", as_of: day, courses: {}, affinity: {} });
  });
  await assert.rejects(loader.ensure("05"));
  assert.equal(loader.has("05"), false);
  available = true;
  assert.equal((await loader.ensure("05")).jcd, "05");
});

test("ticket odds retain bet order, ties, non-contiguous horse numbers and withdrawals", () => {
  const horses = [8,1,3,6].map(u => ({ u }));
  const pred = { trifecta: [[0,1,2,.2],[1,0,2,.2]], quinella: [[0,1,.5]], exacta: [[1,2,.25]], trio: [[0,1,2,.8]] };
  const odds = new Map([["3t:1-8-3",6],["q:1-8",2],["ex:1→3",8],["3f:1-3-8",3],["3t:8-1-3",4],["3t:9-1-3",10]]);
  const all = quotedTickets(horses,pred,odds);
  assert.deepEqual(all.map(x => x.prob), [.2,.5,.25,.8,.2]);
  assert.deepEqual(quotedTickets(horses,pred,odds,pred.trifecta).map(x => x.rank), [1,0]);
  assert.equal(all.filter(x => x.ev >= 1).length,4);
  assert.equal(quotedTickets(horses.slice(1), { trifecta: [[0,1,2,1]] }, odds).length,0);
});

test("every venue has the same inputs as the original files", {skip: !process.env.PUBLIC_SITE}, async () => {
  const dir=join(process.env.PUBLIC_SITE, "boatrace");
  const read=async name => JSON.parse(await readFile(join(dir,name),"utf8"));
  const page=await readFile(join(dir,"index.html"),"utf8");
  const manifest=page.match(/name="venue-files" content="([^"]+)"/)[1];
  const source = name => readFile(new URL("../boatrace/data/" + name + ".json", import.meta.url), "utf8").then(JSON.parse);
  const [affinity, courses] = await Promise.all([source("local_affinity"), source("local_course_counts")]);
  await assert.rejects(read("data/local_affinity.json"));
  const tag = page.match(/name="boat-data-generation" content="([a-f0-9]{16})"/)[1];
  assert.deepEqual(await read("data/generation/" + tag + "/model_eval.json"), await source("model_eval"));
  const activeDay = page.match(/name="boat-active-roster" content="([^"]*)"/)?.[1];
  if (activeDay) {
    const [model, fullBase, activeBase, fullFeat, activeFeat, today] = await Promise.all([
      source("model_params"),
      source("boatrace_data"),
      read("data/generation/" + tag + "/boatrace_active.json"),
      source("racer_features"),
      read("data/generation/" + tag + "/racer_features_active.json"),
      source("today_races"),
    ]);
    assert.equal(activeDay, today.date);
    assert.equal(activeBase.meta.active_only, true);
    assert.deepEqual(activeFeat.ratings && activeFeat.motors, model.version >= 7 ? activeFeat.motors : undefined);
    const fullById = new Map(fullBase.racers.map(r => [r[0], r]));
    const activeById = new Map(activeBase.racers.map(r => [r[0], r]));
    for (const races of Object.values(today.venues || {})) {
      for (const race of races) {
        for (const boat of race[3]) {
          const id = boat[1];
          if (fullById.has(id)) {
            assert.deepEqual(activeById.get(id), fullById.get(id));
            assert.deepEqual(activeFeat.racers[id], fullFeat.racers[id]);
            assert.deepEqual(activeFeat.recent?.[id], fullFeat.recent?.[id]);
            assert.deepEqual(activeFeat.tactical?.[id], fullFeat.tactical?.[id]);
          }
        }
      }
    }
  }
  const loader=venueData(affinity._as_of,manifest,async url => {
    assert.match(url,/^\.\/data\/venues\//);
    return stub(await read(url));
  });
  const ids=new Set([...Object.keys(affinity),...Object.keys(courses.counts)]);
  const [form, today, long] = await Promise.all(["form_state", "today_races", "long_forecast"].map(source));
  for (let n=1;n<=24;n++) {
    const jcd=String(n).padStart(2,"0");
    const shard=await loader.ensure(jcd);
    for (const id of ids) {
      assert.deepEqual(shard.affinity[id],affinity[id]?.[jcd]);
      assert.deepEqual(shard.courses[id],courses.counts[id]?.[jcd]);
    }
    const card = today.venues[jcd]?.flatMap(race => race[3]);
    assert.equal(Boolean(shard.form), Boolean(card));
    assert.deepEqual(shard.long, long.date === today.date && long.venues[jcd]
      ? { ...long, venues: { [jcd]: long.venues[jcd] } } : undefined);
    for (const race of today.venues[jcd] ?? []) {
      const rows = state => formRows(state, form.as_of, jcd, "2099-12-20", race[3].map(b => [b[1], b[4], b[6]]), card);
      assert.equal(rows(form).length, 6);
      assert.deepEqual(rows(shard.form), rows(form));
      const near = state => formRows(state, form.as_of, jcd, today.date, race[3].map(b => [b[1], b[4], b[6]]), card);
      assert.deepEqual(near(shard.form), near(form));
    }
  }
});

test("venue history keeps both selected panels, restores older rows offline and coalesces reads", async () => {
  const ids = ["01", "02", "03", "04", "05", "06"];
  const rows = ids.map((jcd, i) => ({
    jcd, as_of: day, affinity: { 4320: [i, null, Math.PI] }, courses: { 4320: [[i, 0, 0.00001]] },
  }));
  let calls = 0;
  const loader = venueData(day, ids.map(id => id + "-0123456789abcdef").join(" "), async url => {
    if (++calls > ids.length) throw Error("offline");
    return stub(rows.find(r => url.includes("/" + r.jcd + "-")));
  }, id => id === "01" || id === "02");
  for (const id of ids) await loader.ensure(id);
  assert.deepEqual(ids.filter(id => loader.has(id)), ["01", "02", "06"]);
  for (const row of rows.slice(2)) {
    const [a, b] = await Promise.all([loader.ensure(row.jcd), loader.ensure(row.jcd)]);
    assert.equal(a, b);
    assert.deepEqual(a, row);
    assert.deepEqual(ids.filter(id => loader.has(id)), ["01", "02", row.jcd]);
  }
  assert.equal(calls, ids.length);
});

test("packing preserves every course of every published racer, including missing statistics", async () => {
  const { packWindows, withCourseWindows } = await import("../boatrace/racer-windows.mjs");
  const { racers } = JSON.parse(await readFile(new URL("../boatrace/data/racer_features.json", import.meta.url), "utf8"));
  let count = 0;
  for (const windows of Object.values(racers)) {
    const packed = packWindows(windows);
    if (packed instanceof Float64Array) count++;
    for (let i = 0; i < 6; i++) {
      assert.deepEqual(withCourseWindows({ features: packed }, i + 1).features[i], windows[i]);
    }
  }
  assert.ok(count > 0);
  const missing = Array.from({length: 6}, () => [Array(5).fill(0), Array(5).fill(1)]);
  missing[5][1][4] = null;
  for (const windows of [missing, undefined, null, [], [[1]]]) {
    assert.equal(packWindows(windows), windows);
    const racer = { features: windows };
    assert.equal(withCourseWindows(racer, 3), racer);
  }
});
