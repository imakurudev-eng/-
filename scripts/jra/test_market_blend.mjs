import assert from "node:assert/strict";
import test from "node:test";
import { marketForecast, marketOdds } from "../../jra/market-blend.mjs";

const DAY = "2026-12-27";
const race = (extra = {}) => ({
  time: "15:40", odds_at: "2026-12-27T05:40:00Z",
  horses: [2, 4, 8, 16].map((odds, i) => ({ u: i + 1, odds, mk: [.6, .1, -.2, -.5][i] })), ...extra,
});
const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-12, `${a} != ${b}`);

test("odds keep the time they were read, and only final odds are named as such", () => {
  const { final, minutes, shares } = marketOdds(race(), DAY);
  assert.deepEqual([final, minutes], [false, 60]);
  close(shares[0], 8 / 15);
  const finished = marketOdds(race({ result: {} }), DAY);
  assert.deepEqual([finished.final, finished.minutes], [false, 60], "a result does not turn the odds of 14:40 into final ones");
  assert.equal(marketOdds(race({ result: {}, odds_at: undefined }), DAY).final, true);
});

test("without a time or with a gap in the odds only the score counts", () => {
  const gap = race();
  gap.horses[2].odds = null;
  const alone = marketForecast(gap, DAY);
  assert.equal(alone.odds, null);
  assert.deepEqual(marketForecast(race({ odds_at: undefined }), DAY).win, alone.win);
  assert.notDeepEqual(marketForecast(race(), DAY).win, alone.win);
});

test("all tickets come from one distribution", () => {
  const { win, top2, top3, exacta, quinella, trio, trifecta } = marketForecast(race(), DAY);
  const sum = rows => rows.reduce((total, row) => total + row.at(-1), 0);
  for (const rows of [exacta, quinella, trio, trifecta]) close(sum(rows), 1);
  close(win.reduce((a, b) => a + b), 1);
  close(top2.reduce((a, b) => a + b), 2);
  close(top3.reduce((a, b) => a + b), 3);
  const [a, b, c, p] = trifecta[0];
  const rest = (power, gone) => win.reduce((total, x, i) => total + (gone.includes(i) ? 0 : x ** power), 0);
  close(p, win[a] * win[b] ** .83 / rest(.83, [a]) * win[c] ** .71 / rest(.71, [a, b]));
});

test("cards without a score for every runner keep v3 alone", () => {
  const partial = race();
  delete partial.horses[1].mk;
  assert.equal(marketForecast(partial, DAY), null);
});
