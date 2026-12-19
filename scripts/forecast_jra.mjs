// Predict the standard public racecard with the same weight merge as the browser.
import fs from "node:fs";
import { withWeights } from "../jra/live-weights.mjs";
import { COND_CODE, GRADE_ORD, SEX_CODE, SURF_CODE, logPrizeVal, predictRace } from "../jra/race-model.mjs";

const { cards, feed, day, now } = JSON.parse(fs.readFileSync(0, "utf8"));
const model = JSON.parse(fs.readFileSync("jra/data/model_params.json", "utf8"));
const rows = cards.map(card => {
  const race = withWeights(card, day, feed, Date.parse(now));
  if (race.scratched?.length) return null;
  const grade = GRADE_ORD[race.grade] ?? 2;
  const context = [SURF_CODE[race.surf], race.dist, COND_CODE[race.cond] ?? 0, grade,
    ...race.biases, logPrizeVal(race.prize, grade), Number(/ハンデ/.test(race.wtc || ""))];
  const inputs = race.horses.map(h => [h.u, h.w || 1, SEX_CODE[h.sex] ?? 0, h.age || 4,
    h.wt ?? 56, h.alw || 0, h.blk || 0, Number(h.st === "栗東"), h.hw ?? null, h.hwd ?? null]);
  const pred = predictRace(model, context, inputs, race.horses.map(h => h.snap), true);
  const weight = race === card ? null : feed.races[card.rid];
  return {
    mode: pred.mode, weights: pred.hwCount, time: race.time,
    stamp: race.fetched_at, deadline: weight ? weight.deadline : card.deadline,
    body: weight ? weight.body_sha256 : card.body_sha256,
    win: pred.win, top: pred.trifecta.slice(0, 15).map(([a,b,c,p]) => [
      [a,b,c].map(i => race.horses[i].u).join("-"), p,
    ]),
  };
});
process.stdout.write(JSON.stringify(rows));
