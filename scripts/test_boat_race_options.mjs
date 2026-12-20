import assert from 'node:assert/strict';
import test from 'node:test';
import { conditionOnStarters, raceOddsKey, validRaceOdds } from '../boatrace/race-options.mjs';
import { bindRatingState, motorDayResets, ratingFeatures } from '../boatrace/ratings.mjs';
import { summarizeRace } from '../boatrace/race-model.mjs';

const near = (x, y) => assert.ok(Math.abs(x - y) < 1e-12, `${x} != ${y}`);
const sum = a => a.reduce((a, b) => a + b, 0);

test('five starters retain exactly the conditional mass and every marginal', () => {
  const p = Array.from({length: 120}, (_, i) => 2 * (i + 1) / (120 * 121));
  const race = summarizeRace(p);
  const conditioned = conditionOnStarters(race, new Set([1]));
  const surviving = conditioned.trifecta.filter(([, value]) => value > 0);
  const valid = code => !code.split('-').includes('1');
  const total = sum(race.trifecta.filter(([code]) => valid(code)).map(([, value]) => value));
  const original = new Map(race.trifecta);
  assert.equal(surviving.length, 60);
  for (const [code, value] of surviving) {
    assert.ok(valid(code));
    near(value, original.get(code) / total);
  }
  near(sum(surviving.map(([, v]) => v)), 1);
  assert.deepEqual(conditioned.probabilities[0], [0, 0, 0]);
  for (let t = 0; t < 3; t++) near(sum(conditioned.probabilities.map(r => r[t])), t + 1);
});

test('per-race odds are scoped by day, venue, number and official lineup', () => {
  const active = {date: '2027-01-02', jcd: '01', race: {rno: 1}};
  assert.equal(raceOddsKey(active), 'boatrate:odds:2027-01-02-01-1');
  assert.notEqual(raceOddsKey(active), raceOddsKey({...active, race: {rno: 2}}));
  const r = {'1-2-3': {odds: 7, ids: [4001, 4002, 4003]}, W6: {odds: 7, ids: [4006]}};
  const field = [4001, 4999, 4003, 4004, 4005, 4006].map((reg, i) => ({frame: i + 1, reg}));
  assert.deepEqual(validRaceOdds(r, field).map(([key]) => key), ['W6']);
});

test('official B detects the annual change after five days and missing motor has neutral features', () => {
  const day = '2027-01-06';
  const lastDay = Date.parse('2027-01-01') / 86400000;
  const entries = Array.from({length: 6}, (_, i) => [i + 1, 4001 + i, '', 'A1', 11 + i, i < 3 ? 0 : 25]);
  const state = bindRatingState({motor_venue_days: {'01': lastDay},
    motor_zero_majority: {'01': false}, motors: {'01-11': [.2, .8, .1, .2, .4]}});
  assert.deepEqual([...motorDayResets(state, '01', day, entries)], [11, 12, 13, 14, 15, 16]);
  entries[0][4] = null;
  assert.deepEqual(ratingFeatures(entries, '', () => null, state, '01')[0].slice(3, 8), [0, 1, 0, 0, 0]);
});
