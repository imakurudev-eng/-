// Mix the score learned from past markets (`mk` on each racecard, scripts/jra/market_prior.py) with the win odds
// published so far. The weights depend on how long before the start the odds were read, because the early pools
// are small. TURFRATE v3 is not changed. Method and test results: docs/turfrate-market.md
import { raceStart } from "./live-weights.mjs?v=20261227-1";
import { rankDistribution } from "./race-model.mjs?v=20261221-1";

// Keep in step with blend() in scripts/jra/market_prior.py: weight = a + b * ln(minutes to the start / 60).
const LOG_SHARE = [0.875, -0.086];
const SCORE = [0.411, 0.131];
const SCORE_ALONE = 1.08;
// Second and third places follow the win chances to these powers (a discounted Harville model).
const HEADS = [[0.83, 0, 0, 0, 0, 0, 0, 0], [0.71, 0, 0, 0, 0, 0, 0, 0, 0, 0]];

const normalised = values => {
  const total = values.reduce((sum, v) => sum + v, 0);
  return values.map(v => v / total);
};

/** Win chances from the scores and, once there are odds, the market shares read `minutes` before the start. */
export function blendWin(scores, shares = null, minutes = null) {
  let z = scores.map(s => SCORE_ALONE * s);
  if (shares) {
    const x = Math.log(Math.min(Math.max(minutes, 5), 1440) / 60);
    const own = SCORE[0] + SCORE[1] * x;
    const market = LOG_SHARE[0] + LOG_SHARE[1] * x;
    z = scores.map((s, i) => own * s + market * Math.log(Math.max(shares[i], 1e-6)));
  }
  const top = Math.max(...z);
  return normalised(z.map(v => Math.exp(v - top)));
}

/** Win-pool shares and the time they were read, or null while a runner has no odds. */
export function marketOdds(race, date) {
  if (!race.horses.every(h => h.odds >= 1)) return null;
  const shares = normalised(race.horses.map(h => 1 / h.odds));
  const at = Date.parse(race.odds_at);
  if (Number.isFinite(at)) return { final: false, at, minutes: (raceStart(date, race) - at) / 60000, shares };
  // Cards read after the race hold the final odds, which nobody could see before the start.
  return race.result ? { final: true, at: null, minutes: 0, shares } : null;
}

/** The full forecast in the shape of rankDistribution(), or null when the card has no scores. */
export function marketForecast(race, date) {
  const scores = race.horses.map(h => h.mk);
  if (scores.length < 3 || !scores.every(Number.isFinite)) return null;
  const odds = marketOdds(race, date);
  const win = blendWin(scores, odds?.shares, odds?.minutes);
  const none = win.map(() => 0);
  return { odds, ...rankDistribution(none, none, none, win, none, none, HEADS) };
}
