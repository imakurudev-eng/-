#!/usr/bin/env node
import assert from "node:assert/strict";
import fs from "node:fs";
import { predictRace } from "../../jra/race-model.mjs";

const read = path => JSON.parse(fs.readFileSync(path, "utf8"));
const fixtures = read(process.argv[2] || ".work/jra/parity.json");
const model = read(process.argv[3] || "jra/data/model_params.json");
let maxError = 0, checks = 0;
function near(actual, expected, label) {
  const error = Math.abs(actual - expected);
  assert.ok(Number.isFinite(actual) && Number.isFinite(expected) && error < 1e-9, label);
  maxError = Math.max(error, maxError);
  checks++;
}
function probability(p) {
  assert.ok(typeof p === "number" && p >= 0 && p <= 1);
}

assert.ok(fixtures.some(f => f.live) && fixtures.some(f => !f.live));
for (const fx of fixtures) {
  const result = predictRace(model, fx.race_ctx, fx.entries, fx.snaps, fx.live);
  if (fx.expected_mode) assert.equal(result.mode, fx.expected_mode, fx.race_id + " mode");
  const n = fx.entries.length;
  for (const [i, key] of ["win", "top2", "top3"].entries()) {
    assert.equal(result[key].length, n);
    result[key].forEach((p, boat) => {
      probability(p);
      near(p, fx.expected[key][boat], fx.race_id + " " + key);
    });
    near(result[key].reduce((a,b) => a+b, 0), i+1, key + " total");
  }
  for (let i=0; i<n; i++) {
    assert.ok(result.win[i] <= result.top2[i]+1e-12 && result.top2[i] <= result.top3[i]+1e-12);
  }
  const expected = new Map(fx.expected.trifecta.map(([i,j,k,p]) => [[i,j,k].join("-"),p]));
  assert.equal(expected.size, n*(n-1)*(n-2));
  assert.equal(result.trifecta.length, expected.size);
  let sum = 0;
  for (const [i,j,k,p] of result.trifecta) {
    const key = [i,j,k].join("-");
    probability(p);
    near(p, expected.get(key), fx.race_id + " " + key);
    expected.delete(key);
    sum += p;
  }
  near(sum, 1, "trifecta total");
}
console.log(`JRA parity passed: ${fixtures.length} fields, ${checks} comparisons, max error ${maxError}`);
