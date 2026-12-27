// Predict the standard public racecard with the same weight merge as the browser.
import fs from "node:fs";
import { jstDate, officialCount, withWeights } from "../jra/live-weights.mjs";
import { marketForecast } from "../jra/market-blend.mjs";
import { COND_CODE, GRADE_ORD, SEX_CODE, SURF_CODE, logPrizeVal, predictRace } from "../jra/race-model.mjs";

const { cards, feed, day, now } = JSON.parse(fs.readFileSync(0, "utf8"));
const model = JSON.parse(fs.readFileSync("jra/data/model_params.json", "utf8"));

function summarize(prediction, horses) {
  return {
    win: prediction.win,
    top: prediction.trifecta.slice(0, 15).map(([a, b, c, p]) => [
      [a, b, c].map(i => horses[i].u).join("-"), p,
    ]),
  };
}

const rows = cards.map(card => {
  if (card.result || card.scratched?.length) return null;
  const race = withWeights(card, day, feed, Date.parse(now));
  if (race.scratched?.length || race.horses.length !== card.horses.length) return null;
  const grade = GRADE_ORD[race.grade] ?? 2;
  const context = [SURF_CODE[race.surf], race.dist, COND_CODE[race.cond] ?? 0, grade,
    ...race.biases, logPrizeVal(race.prize, grade), Number(/ハンデ/.test(race.wtc || ""))];
  const inputs = race.horses.map(h => [h.u, h.w || 1, SEX_CODE[h.sex] ?? 0, h.age || 4,
    h.wt ?? 56, h.alw || 0, h.blk || 0, Number(h.st === "栗東"), h.hw ?? null, h.hwd ?? null]);
  const snaps = race.horses.map(h => h.snap);
  const pred = predictRace(model, context, inputs, snaps, true);
  const weight = race === card ? null : feed.races[card.rid];
  const row = {
    mode: pred.mode, weights: pred.hwCount, time: race.time,
    stamp: race.fetched_at, deadline: (weight ?? card).deadline ?? null,
    body: (weight ?? card).body_sha256 ?? null, weight_source: weight ? "feed" : "card",
    ...summarize(pred, race.horses),
  };
  if (pred.mode === "live") {
    const observedAt = Date.parse(race.fetched_at);
    if (!(observedAt <= Date.parse(now)) || jstDate(observedAt) !== day ||
        officialCount(race) !== race.horses.length) return null;
    // Freeze an alternative for the exact same field before the result becomes available.
    // The last two model inputs are race-day body weight and its change.
    const masked = inputs.map(entry => [...entry.slice(0, 8), null, null]);
    row.pre = summarize(predictRace(model, context, masked, snaps, false), race.horses);
  }
  // Kept beside v3 to compare the two on the same races later. A failure here must not lose the v3 forecast.
  try {
    const mixed = marketForecast(race, day);
    if (mixed) row.blend = { ...summarize(mixed, race.horses), odds_at: mixed.odds ? race.odds_at : null };
  } catch (error) {
    console.error(`::warning::Market forecast skipped for ${card.rid}: ${error.message}`);
  }
  return row;
});
process.stdout.write(JSON.stringify(rows));
