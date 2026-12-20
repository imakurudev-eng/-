import { summarizeRace } from "./race-model.mjs?v=7-support1";

export function conditionOnStarters(race, omitted) {
  const byCode = new Map(race.trifecta.map(([code, p]) => [
    code, code.split("-").some(n => omitted.has(Number(n))) ? 0 : p,
  ]));
  const total = [...byCode.values()].reduce((sum, p) => sum + p, 0);
  if (!(total > 0) || byCode.size !== 120) return null;
  const ordered = [...byCode.keys()].sort().map(code => byCode.get(code) / total);
  return summarizeRace(ordered);
}

export function raceOddsKey(active) {
  return active && `boatrate:odds:${active.date}-${active.jcd}-${active.race.rno}`;
}

export function validRaceOdds(record, boats) {
  const ids = new Map(boats.map(b => [b.frame, b.reg]));
  return Object.entries(record || {}).filter(([key, value]) =>
    /^(W[1-6]|[1-6]-[1-6]-[1-6])$/.test(key) &&
    Number.isFinite(value?.odds) && value.odds >= 1 && Array.isArray(value.ids) &&
    (key.match(/[1-6]/g) || []).every((frame, i) =>
      !ids.has(Number(frame)) || ids.get(Number(frame)) === value.ids[i]));
}

export function concentration(win, mass) {
  const n = win.filter(p => p > 0).length;
  const entropy = -win.reduce((sum, p) => p > 0 ? sum + p * Math.log(p) : sum, 0);
  return Math.round(50 * (1 - entropy / (n > 1 ? Math.log(n) : 1) + mass));
}
