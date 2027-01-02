import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { assembleModelContext, harville, normalizeWin, predictRace, summarizeRace } from "../boatrace/race-model.mjs";
import { refinedRace } from "../boatrace/refine.mjs";

let maxError = 0;
const sum = values => values.reduce((total, value) => total + value, 0);
const near = (actual, expected, label, tolerance = 1e-12) => {
  maxError = Math.max(maxError, Math.abs(actual - expected));
  assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < tolerance,
    `${label}: received ${actual}, expected ${expected}`);
};

function validate({ probabilities, exacta, trifecta }) {
  for (const [rows, count] of [[exacta, 30], [trifecta, 120]]) {
    assert.equal(rows.length, count);
    assert.equal(new Set(rows.map(([code]) => code)).size, count);
    near(sum(rows.map(([, p]) => p)), 1, "Ticket mass");
    for (const [code, p] of rows) {
      const boats = code.split("-");
      assert.equal(boats.length, new Set(boats).size);
      assert.ok(Number.isFinite(p) && p >= 0 && p <= 1);
    }
  }
  assert.equal(probabilities.length, 6);
  for (const [i, [win, top2, top3]] of probabilities.entries()) {
    assert.ok([win, top2, top3].every(p => Number.isFinite(p) && p >= 0 && p <= 1));
    assert.ok(win <= top2 && top2 <= top3);
    near(sum(exacta.filter(row => row[2] === i + 1).map(([, p]) => p)), win, "Win from exacta");
  }
  for (const target of [0, 1, 2]) {
    near(sum(probabilities.map(row => row[target])), target + 1, "Marginal mass");
  }
}

function compare(result, tickets, probabilities, label) {
  validate(result);
  result.probabilities.forEach((row, boat) => row.forEach((p, target) => {
    const expected = probabilities[boat][target];
    near(p, expected, `${label}, boat ${boat + 1}, target ${target}`);
    assert.equal((p * 100).toFixed(2), (expected * 100).toFixed(2));
  }));
  const exactaByCode = new Map();
  const frames = [1, 2, 3, 4, 5, 6];
  let indexInOrder = 0;
  for (const first of frames) for (const second of frames) {
    if (first === second) continue;
    let mass = 0;
    for (const third of frames) if (third !== first && third !== second) mass += tickets[indexInOrder++];
    exactaByCode.set(first + "-" + second, mass);
  }
  for (const [code, p] of result.exacta) near(p, exactaByCode.get(code), "Exacta " + code);
  const byCode = [...result.trifecta].sort(([a], [b]) => a.localeCompare(b));
  for (const [i, [code, p]] of byCode.entries()) {
    near(p, tickets[i], `${label}, ticket ${code}`);
    assert.equal((p * 100).toFixed(2), (tickets[i] * 100).toFixed(2));
  }
}

const equal = normalizeWin([.5, .5, .5, .5, .5, .5]);
equal.forEach(value => near(value, 1 / 6, "Uniform normalization"));
const uniform = harville(equal);
uniform.forEach(p => near(p, 1 / 120, "Uniform ticket"));
validate(summarizeRace(uniform));
validate(summarizeRace(harville(normalizeWin([0, 0, 0, 0, 0, 1]))));

if (process.argv[2]) {
  const [model, tests] = await Promise.all([
    readFile(process.argv[3] ?? new URL("../boatrace/data/model_params.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(process.argv[2], "utf8").then(JSON.parse),
  ]);
  const refinement = process.argv[4] && JSON.parse(await readFile(process.argv[4], "utf8"));
  const rough = process.argv[5] ? JSON.parse(await readFile(process.argv[5], "utf8")) : null;
  let refined = 0;
  assert.ok([3, 4, 5, 6, 7].includes(model.version), `Unexpected model version: ${model.version}`);
  assert.ok(tests.length >= 7);
  for (const [index, test] of tests.entries()) {
    const assembled = test.contexts.map((ctx, i) => {
      const [[windows, wr, ability], venue, seasonal, local, entry, home, grade, wind, wave, recent, tactical, direct, raceMeta] = ctx;
      const [frame, course] = test.slots[i];
      const bySlot = (slot, value) => Array.from({ length: 6 }, (_, j) => slot - 1 === j ? value : undefined);
      const racer = {
        courses: bySlot(course, windows[2]),
        features: bySlot(course, windows.slice(0, 2)),
        eff_wr: wr,
        ability,
        entryChanges: bySlot(frame, entry),
      };
      if (model.version >= 4) {
        racer.recent = recent;
        racer.tactical = tactical;
      }
      const stadium = {
        history: bySlot(course, venue),
        season_history: { spring: bySlot(course, seasonal) },
        weather_proxy: [wind, wave],
      };
      if (model.version >= 5) {
        return assembleModelContext(racer, stadium, course, frame, "spring", grade, null, null, [0, 0, 0, 0, 0, ...local], home, direct, raceMeta);
      }
      return model.version >= 4
        ? assembleModelContext(racer, stadium, course, frame, "spring", grade, null, null, [0, 0, 0, 0, 0, ...local], home, direct)
        : assembleModelContext(racer, stadium, course, frame, "spring", grade, null, null, [0, 0, 0, 0, 0, ...local], home);
    });
    assert.deepEqual(assembled, test.contexts);
    compare(predictRace(model, test.slots, assembled), test.tickets, test.probabilities, `Case ${index}`);
    if (test.refined) {
      compare(refinedRace(model, refinement, test.slots, assembled, test.form, test.long, rough), ...test.refined, `Corrected case ${index}`);
      refined++;
    }
  }
  console.log(`Python ↔ JavaScript v${model.version} parity passed (${tests.length} fields, ${refined} with the correction, and all 120 ordered finishes, maximum difference ${maxError}).`);
} else {
  console.log("Race and ticket probability invariants passed.");
}
