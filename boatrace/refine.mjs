// Correction of the v6 forecast with the daily form and the race card, then mixed with the long-run forecast.
// Small trees correct the long-run forecast of the night before once the exhibition times are known.
// Reference implementation: scripts/boat_refine.py. Both must agree within 1e-9.
import { effectiveLiveCourses, liveFraction, parseSeries, predictRace, summarizeRace } from "./race-model.mjs?v=7-support1";
import { motorDayResets } from "./ratings.mjs";

const UNIT = 1000; // of the values in form_state.json
const MEET_GAP = 2;
const GRID = 1024; // the inputs, thresholds and leaves of the trees are whole numbers in units of 1/GRID and 1/LEAF
const LEAF = 1000;
const LONG_UNIT = 100; // -log(probability) of the long-run forecast is published in units of 1/LONG_UNIT
const HABIT_UNIT = 1000; // of the usual exhibition of racer, motor and meet, published with the long-run forecast
const TIMES = 4; // exhibition times that the correction of the long-run forecast needs
const BOATS = [0, 1, 2, 3, 4, 5];
const FORM = ["racer_exh", "motor_exh", "hull_exh", "meet_exh", "racer_win", "racer_place", "racer_win_long",
  "racer_place_long", "motor_win", "motor_place", "hull_win", "hull_place", "meet_win", "meet_place"];
const CARD = ["weight", "win_rate", "momentum", "class", "age", "avg_st", "top3", "motor2", "motor3", "series",
  "local_win", "recent_st", "hull2"];
const LIVE = ["exhibition", "exhibition_st", "tilt"];
const ITEMS = [...FORM, ...CARD, ...LIVE];
const AT = Object.fromEntries(ITEMS.map((name, i) => [name, i]));

// The published numbers fit this code and this forecast model.
export function usableRefinement(params, model) {
  return params?.version === 2 && String(params.items) === String(ITEMS) && params.base_version === model?.version;
}

// Long-run forecast (scripts/boat_long.py) for these six racers in frame order, or null: `logs` holds its numbers,
// `exh` the usual exhibition of racer, motor and meet and the expected course (none before 2026-12-31).
// Like the form, `file` (long_forecast.json) must end with the results that the forecast is built on.
export function longRace(file, params, featuresAsOf, venue, raceDay, number, ids) {
  if (file?.version !== 1 || file.model !== params.long.model || file.date !== raceDay || file.as_of !== featuresAsOf) return null;
  const race = file.venues[venue]?.[number];
  return race && String(race.ids) === String(ids) ? race : null;
}

// Form before the race day of the six boats [registration, motor number, hull number] (scripts/boat_form.py).
// null unless the state ends with the results that the forecast is built on, before the race day.
// `card` is the whole venue day.
export function formRows(state, featuresAsOf, venue, raceDay, boats, card) {
  if (state?.version !== 1 || state.as_of !== featuresAsOf || !raceDay || !(state.as_of < raceDay)) return null;
  const day = Date.parse(`${raceDay}T00:00:00Z`) / 86400000;
  const replaced = motorDayResets(state, venue, raceDay, card);
  return boats.map(([reg, motor, hull]) => {
    const key = `${venue}-${motor}`;
    const r = state.racers[reg] ?? [0, 0, 0, 0, 0];
    const m = (replaced.has(motor) ? null : state.motors[key]) ?? [0, 0, 0];
    const h = state.hulls[`${venue}-${hull}`] ?? [0, 0, 0];
    const meet = state.meets[reg];
    const s = meet && meet[0] === key && day - meet[1] <= MEET_GAP ? meet.slice(2) : [0, 0, 0];
    return [r[0], m[0], h[0], s[0], ...r.slice(1), ...m.slice(1), ...h.slice(1), ...s.slice(1)].map(v => v / UNIT);
  });
}

const known = (value, low, high) => value != null && value >= low && value <= high ? Number(value) : NaN;

function cardItems(slots, contexts) {
  return slots.map((slot, i) => {
    const ext = slot[10] ?? [];
    const seen = slot[11] ?? [];
    const fan = contexts[i][0][1];
    const win = slot[5] != null && slot[5] > 0 ? slot[5] : fan;
    return [
      known(ext[7], 40, 70), win, win - fan, ext[9] ?? -.33, known(ext[8], 15, 80),
      known(ext[2], .05, .4), known(ext[3], .01, 100), known(slot[2], .01, 100), known(ext[5], .01, 100),
      parseSeries(slot[9]), known(slot[7], .01, 12), contexts[i][9][3], known(slot[4], .01, 100),
      known(slot[3], 5, 9), Math.min(.4, Math.max(-.1, known(seen[1], -9, 9))), known(seen[2], -9, 9),
    ];
  });
}

// Distance from the mean of the race in units of the usual spread. Unknown values count as the mean.
function centre(items, sd) {
  const out = BOATS.map(() => []);
  sd.forEach((spread, c) => {
    const seen = items.map(row => row[c]).filter(Number.isFinite);
    const mean = seen.reduce((a, b) => a + b, 0) / Math.max(1, seen.length);
    items.forEach((row, i) => { out[i][c] = Number.isFinite(row[c]) ? (row[c] - mean) / spread : 0; });
  });
  return out;
}

const cube = race => {
  const p = BOATS.map(() => BOATS.map(() => new Array(6).fill(0)));
  for (const [code, value] of race.trifecta) p[code[0] - 1][code[2] - 1][code[4] - 1] = value;
  return p;
};
const sum = values => values.reduce((a, b) => a + b, 0);
// The published numbers of the 120 orders as probabilities by 1st, 2nd and 3rd frame.
function ticketCube(numbers) {
  let n = 0;
  return BOATS.map(i => BOATS.map(j => BOATS.map(k =>
    i !== j && i !== k && j !== k ? Math.exp(-numbers[n++] / LONG_UNIT) : 0)));
}
function softmax(z) {
  const top = Math.max(...z);
  const e = z.map(v => Math.exp(v - top));
  const total = sum(e);
  return e.map(v => v / total);
}

// Logs of P(1st), P(2nd | 1st) and P(3rd | 1st, 2nd) by frame. Impossible places are -Infinity.
function split(p) {
  const pair = p.map(rows => rows.map(sum));
  const win = pair.map(sum);
  return {
    win: win.map(Math.log),
    second: pair.map((row, i) => row.map(v => v > 0 ? Math.log(v / win[i]) : -Infinity)),
    third: p.map((rows, i) => rows.map((row, j) => row.map(v => v > 0 ? Math.log(v / pair[i][j]) : -Infinity))),
  };
}
const given = (logs, picks) => picks.length === 0 ? logs.win : picks.length === 1 ? logs.second[picks[0]] : logs.third[picks[0]][picks[1]];

// A tree is [input, threshold, tree if <=, tree if >], a leaf a number.
function treeSum(trees, row) {
  let total = 0;
  for (let node of trees) {
    while (node.length) node = row[node[0]] <= node[1] ? node[2] : node[3];
    total += node;
  }
  return total / LEAF;
}

// Probabilities of the next finisher after the frames in `picks`.
function step(par, race, picks) {
  const { logs, lanes, frameAt, x, items, power } = race;
  const base = given(logs, picks);
  const beside = (values, lane) => lane >= 0 && lane <= 5 ? values[frameAt[lane]] : -9;
  const z = BOATS.map(i => {
    if (picks.includes(i)) return -Infinity;
    const lane = lanes[i];
    const w = picks.length === 0 ? par.win[lane] : null;
    let score = w ? base[i] + w[0] + w[1] * base[i] : base[i];
    const items_w = w ? w.slice(2) : picks.length === 1 ? par.second : par.third;
    for (let c = 0; c < items_w.length; c++) score += items_w[c] * x[i][c];
    const row = [lane, ...x[i], beside(logs.win, lane - 1), beside(logs.win, lane + 1), beside(power, lane - 1),
      beside(power, lane + 1), logs.win[i], items[i][AT.win_rate], items[i][AT.class]];
    picks.forEach((pick, k) => row.push(given(logs, picks.slice(0, k + 1))[i], lanes[pick], lane - lanes[pick],
      logs.win[pick], power[pick]));
    return score + treeSum(par.trees[picks.length], row.map(v => Math.floor(v * GRID + .5)));
  });
  return softmax(z);
}

function refine(par, p, lanes, items) {
  const x = centre(items, par.sd);
  const race = {
    logs: split(p), lanes, x, items,
    frameAt: BOATS.map(lane => lanes.indexOf(lane)),
    power: x.map(row => .5 * row[AT.motor_exh] + .5 * row[AT.racer_exh] + .3 * row[AT.meet_exh]),
  };
  const first = step(par, race, []);
  return BOATS.map(i => {
    const second = step(par, race, [i]);
    return BOATS.map(j => i === j ? new Array(6).fill(0) : step(par, race, [i, j]).map(q => first[i] * second[j] * q));
  });
}

// Weighted logs of both forecasts, place by place. weights: [own, long-run] for 1st, 2nd and 3rd.
function mix(weights, p, numbers) {
  const long = split(ticketCube(numbers));
  const own = split(p);
  const next = (stage, a, b) =>
    softmax(a.map((v, i) => v === -Infinity ? v : weights[2 * stage] * v + weights[2 * stage + 1] * b[i]));
  const first = next(0, own.win, long.win);
  return BOATS.map(i => {
    const second = next(1, own.second[i], long.second[i]);
    return BOATS.map(j => i === j ? new Array(6).fill(0)
      : next(2, own.third[i][j], long.third[i][j]).map(q => first[i] * second[j] * q));
  });
}

const blend = (a, b, f) => a.map((rows, i) => rows.map((row, j) => row.map((v, k) => f(v, b[i][j][k]))));

const usableTime = value => value != null && value > 5 && value < 9;

// Whether these exhibition times can correct the long-run forecast `long`, given the trees.
export function takesExhibition(params, long, slots) {
  return Boolean(params?.long?.seen && long?.exh) && slots.filter(s => usableTime(s[3])).length >= TIMES;
}

// The numbers of the long-run forecast after the exhibition, or null where the trees or the times are missing.
// live: long_live.json, made together with params.long.seen, or null.
export function longAfterExhibition(live, params, long, slots) {
  if (live?.version !== 1 || live.id !== params.long.trees || !takesExhibition(params, long, slots)) return null;
  const times = slots.map(s => usableTime(s[3]) ? Number(s[3]) : NaN);
  const seen = times.filter(Number.isFinite);
  const mean = sum(seen) / seen.length;
  const best = Math.min(...seen);
  const [own, motor, meet] = long.exh.map(row => row.map(v => v / HABIT_UNIT));
  const lanes = long.exh[3];
  const speed = times.map((t, i) => Math.min(2, Math.max(-2, -10 * (t - mean))) - live.frames[i]);
  const fresh = speed.map((v, i) => v - own[i] - motor[i]);
  const at = lane => lane >= 0 && lane <= 5 ? speed[lanes.indexOf(lane)] : NaN;
  const logs = split(ticketCube(long.logs));
  const boats = BOATS.map(i => [
    lanes[i], speed[i], speed[i] - own[i], fresh[i], speed[i] - own[i] - meet[i],
    speed[i] - at(lanes[i] - 1), speed[i] - at(lanes[i] + 1), speed[i] - at(0),
    times.filter((t, j) => t < times[i] || t === times[i] && j < i).length + (Number.isFinite(times[i]) ? 0 : NaN),
    10 * (times[i] - best), logs.win[i],
  ]);
  const next = picks => {
    const base = given(logs, picks);
    return softmax(BOATS.map(i => {
      if (picks.includes(i)) return -Infinity;
      const row = [...boats[i]];
      picks.forEach((pick, k) => row.push(given(logs, picks.slice(0, k + 1))[i], lanes[pick], lanes[i] - lanes[pick],
        speed[i] - speed[pick], fresh[i] - fresh[pick]));
      return base[i] + treeSum(live.trees[picks.length], row.map(v => Math.floor((Number.isFinite(v) ? v : -9) * GRID + .5)));
    }));
  };
  const first = next([]);
  const out = [];
  for (const i of BOATS) {
    const second = next([i]);
    for (const j of BOATS) {
      if (i === j) continue;
      const third = next([i, j]);
      for (const k of BOATS) if (k !== i && k !== j) out.push(-LONG_UNIT * Math.log(Math.max(1e-15, first[i] * second[j] * third[k])));
    }
  }
  return out;
}

// Same result shape as predictRace(). Without exhibition times this is the forecast from the race card.
// long: the race from longRace(), or null to do without. live: long_live.json, or null.
export function refinedRace(model, params, slots, contexts, form, long = null, live = null) {
  const own = { ...model, rank_heads: { pre: params.pre.heads, live: params.live.heads } };
  const share = liveFraction(slots.filter(s => s[3] != null).length);
  const rows = cardItems(slots, contexts).map((row, i) => [...form[i], ...row]);
  const part = (mode, p, lanes) => {
    const own = refine(params[mode], p, lanes, rows);
    if (!long) return own;
    const seen = mode === "live" ? longAfterExhibition(live, params, long, slots) : null;
    return seen ? mix(params.long.seen, own, seen) : mix(params.long[mode], own, long.logs);
  };
  const before = share < 1 ? cube(predictRace(own, slots.map(s => [...s.slice(0, 3), null, ...s.slice(4)]), contexts)) : null;
  let result = before && part("pre", before, slots.map(s => s[1] - 1));
  if (share > 0) {
    const mixed = cube(predictRace(own, slots, contexts));
    const live = part("live", before ? blend(mixed, before, (m, b) => (m - (1 - share) * b) / share) : mixed, effectiveLiveCourses(slots));
    result = before ? blend(result, live, (a, b) => (1 - share) * a + share * b) : live;
  }
  const tickets = [];
  for (const i of BOATS) for (const j of BOATS) for (const k of BOATS) if (i !== j && i !== k && j !== k) tickets.push(result[i][j][k]);
  return summarizeRace(tickets);
}
