import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { harville, normalizeWin, predictRace } from "../boatrace/race-model.mjs";

const sum = (values) => values.reduce((total, value) => total + value, 0);
const near = (actual, expected, label, tolerance = 1e-7) => {
  assert.ok(Number.isFinite(actual) && Math.abs(actual - expected) < tolerance,
    `${label}: received ${actual}, expected ${expected}`);
};

const equal = normalizeWin([.5, .5, .5, .5, .5, .5]);
equal.forEach(value => near(value, 1 / 6, "Uniform normalization"));
const smoke = harville(equal);
assert.equal(smoke.trifecta.length, 120);
assert.equal(smoke.exacta.length, 30);
near(sum(smoke.trifecta.map(([, p]) => p)), 1, "Harville sum");

if (process.argv[2]) {
  const [model, tests] = await Promise.all([
    readFile(process.argv[3] ?? new URL("../boatrace/data/model_params.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(process.argv[2], "utf8").then(JSON.parse),
  ]);
  assert.equal(model.version, 2, "Expected the equipment-aware model schema");
  assert.ok(tests.length >= 6, "Expected both modes and edge-case fixtures");
  for (const [i, test] of tests.entries()) {
    const actual = predictRace(model, test.slots, test.contexts, test.mode);
    for (const [boat, row] of actual.entries()) {
      row.forEach((p, target) => {
        const expected = test.probabilities[boat][target];
        near(p, expected, `Case ${i}, boat ${boat + 1}, target ${target}`);
        assert.equal((p * 100).toFixed(2), (expected * 100).toFixed(2));
      });
    }
    const predictions = harville(actual.map(row => row[0]));
    for (const kind of ["exacta", "trifecta"]) {
      near(sum(predictions[kind].map(([, p]) => p)), 1, kind);
      for (const [code, p] of predictions[kind]) {
        near(p, test[kind][code], `Case ${i}, ${kind} ${code}`);
        assert.equal((100 * p).toFixed(2), (100 * test[kind][code]).toFixed(2));
      }
    }
  }
  console.log(`Python ↔ JavaScript parity passed (${tests.length} races and both modes).`);
} else {
  console.log("Race normalization and Harville smoke checks passed.");
}
