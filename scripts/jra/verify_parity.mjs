#!/usr/bin/env node
/**
 * Strict <1e-9 Python <-> JavaScript mathematical parity test for TURFRATE (JRA).
 */
import fs from "node:fs";
import path from "node:path";
import { predictRace } from "../../jra/race-model.mjs";

const parityPath = process.argv[2] || ".work/jra/parity.json";
const modelPath = process.argv[3] || "jra/data/model_params.json";

const fixtures = JSON.parse(fs.readFileSync(parityPath, "utf-8"));
const model = JSON.parse(fs.readFileSync(modelPath, "utf-8"));

const EPS = 1e-9;
let maxErr = 0;
let checks = 0;

for (const fx of fixtures) {
  const res = predictRace(model, fx.race_ctx, fx.entries, fx.snaps, fx.live);
  const exp = fx.expected;
  const n = fx.entries.length;

  // Probability coherence checks
  const sumWin = res.win.reduce((a, b) => a + b, 0);
  const sumTop2 = res.top2.reduce((a, b) => a + b, 0);
  const sumTop3 = res.top3.reduce((a, b) => a + b, 0);
  if (Math.abs(sumWin - 1.0) > 1e-7) throw new Error(`${fx.race_id}: sum(win)=${sumWin}`);
  if (Math.abs(sumTop2 - 2.0) > 1e-7) throw new Error(`${fx.race_id}: sum(top2)=${sumTop2}`);
  if (Math.abs(sumTop3 - 3.0) > 1e-7) throw new Error(`${fx.race_id}: sum(top3)=${sumTop3}`);

  for (let i = 0; i < n; i++) {
    if (res.win[i] > res.top2[i] + 1e-9 || res.top2[i] > res.top3[i] + 1e-9) {
      throw new Error(`${fx.race_id}[${i}]: monotonicity violated (${res.win[i]}, ${res.top2[i]}, ${res.top3[i]})`);
    }
    for (const k of ["win", "top2", "top3"]) {
      const err = Math.abs(res[k][i] - exp[k][i]);
      if (err > maxErr) maxErr = err;
      checks++;
      if (err > EPS) {
        throw new Error(`PARITY FAIL ${fx.race_id} live=${fx.live} ${k}[${i}]: js=${res[k][i]} py=${exp[k][i]} diff=${err}`);
      }
    }
  }

  for (let t = 0; t < exp.top5_tri.length; t++) {
    const [ea, eb, ec, ep] = exp.top5_tri[t];
    const found = res.trifecta.find(([a, b, c]) => a === ea && b === eb && c === ec);
    if (!found) throw new Error(`Missing trifecta ${ea}-${eb}-${ec} in ${fx.race_id}`);
    const err = Math.abs(found[3] - ep);
    if (err > maxErr) maxErr = err;
    checks++;
    if (err > EPS) {
      throw new Error(`TRIFECTA PARITY FAIL ${fx.race_id} (${ea}-${eb}-${ec}): js=${found[3]} py=${ep} diff=${err}`);
    }
  }
}

console.log(
  `JRA PARITY PASS: ${fixtures.length} fixtures, ${checks} checks, max_err=${maxErr.toExponential(3)} (< ${EPS.toExponential(0)}) | ` +
  `trees: pre=${model.pre.trees.length} live=${model.live.trees.length}`
);
