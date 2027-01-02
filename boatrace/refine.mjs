// Correction of the v6 forecast with the daily form and the race card, then mixed with the long-run forecast.
// That one is made the evening before, so exhibit() ends with what the exhibition would have changed in it.
// Reference implementation: scripts/boat_refine.py. Both must agree within 1e-9.
import { effectiveLiveCourses, liveFraction, parseSeries, predictRace, summarizeRace } from "./race-model.mjs?v=7-support1";
import { motorDayResets } from "./ratings.mjs";

const UNIT = 1000; // of the values in form_state.json
const MEET_GAP = 2;
const GRID = 1024; // the inputs, thresholds and leaves of the trees are whole numbers in units of 1/GRID and 1/LEAF
const LEAF = 1000;
const LONG_UNIT = 100; // -log(probability) of the long-run forecast is published in units of 1/LONG_UNIT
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

// Numbers of the long-run forecast (scripts/boat_long.py) for these six racers in frame order, or null.
// Like the form, `file` (long_forecast.json) must end with the results that the forecast is built on.
export function longLogs(file, params, featuresAsOf, venue, raceDay, number, ids) {
  if (file?.version !== 1 || file.model !== params.long.model || file.date !== raceDay || file.as_of !== featuresAsOf) return null;
  const race = file.venues[venue]?.[number];
  return race && String(race.ids) === String(ids) ? race.logs : null;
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

function softmax(z) {
  const top = Math.max(...z);
  const e = z.map(v => Math.exp(v - top));
  const total = sum(e);
  return e.map(v => v / total);
}

// Probabilities of all orders by frame from step(picks), those of the next finisher after the frames in `picks`.
function chain(step) {
  const first = step([]);
  return BOATS.map(i => {
    const second = step([i]);
    return BOATS.map(j => i === j ? new Array(6).fill(0) : step([i, j]).map(q => first[i] * second[j] * q));
  });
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
  return chain(picks => step(par, race, picks));
}

// Weighted logs of both forecasts, place by place. weights: [own, long-run] for 1st, 2nd and 3rd.
function mix(weights, p, numbers) {
  let n = 0;
  const long = split(p.map((rows, i) => rows.map((row, j) => row.map((_, k) =>
    i !== j && i !== k && j !== k ? Math.exp(-numbers[n++] / LONG_UNIT) : 0))));
  const own = split(p);
  const next = (stage, a, b) => {
    const z = a.map((v, i) => v === -Infinity ? v : weights[2 * stage] * v + weights[2 * stage + 1] * b[i]);
    const top = Math.max(...z);
    const e = z.map(v => Math.exp(v - top));
    const total = sum(e);
    return e.map(v => v / total);
  };
  const first = next(0, own.win, long.win);
  return BOATS.map(i => {
    const second = next(1, own.second[i], long.second[i]);
    return BOATS.map(j => i === j ? new Array(6).fill(0)
      : next(2, own.third[i][j], long.third[i][j]).map(q => first[i] * second[j] * q));
  });
}

// The mixed forecast with what the exhibition would have changed in its long-run part. Few trees, learned from large models that
// know the exhibition times and are too big for a page. after, card: the own forecast in it after the exhibition and from the race
// card alone. Speeds are in 0.1 s. Unknown times count as the mean of the race, as do all of a race with fewer than four.
function exhibit(par, p, after, card, lanes, items) {
  const times = items.map(row => row[AT.exhibition]);
  let seen = times.map(Number.isFinite);
  const count = seen.filter(Boolean).length;
  if (count < 4) seen = seen.map(() => false);
  const centred = values => {
    const mean = sum(values.map((v, i) => seen[i] ? v : 0)) / count;
    return values.map((v, i) => seen[i] ? v - mean : 0);
  };
  const speed = centred(times).map(v => Math.min(2, Math.max(-2, -10 * v)));
  const surprise = centred(speed.map((v, i) => v - (items[i][AT.racer_exh] + items[i][AT.motor_exh] + items[i][AT.hull_exh] + par.usual[i])));
  const [top, next] = speed.map((v, i) => seen[i] ? v : -9).sort((a, b) => b - a);
  const lead = speed.map((v, i) => count < 4 ? 0 : v - (seen[i] && v >= top ? next : top));
  const [logs, own, bare] = [p, after, card].map(split);
  const frameAt = BOATS.map(lane => lanes.indexOf(lane));
  const at = (values, lane) => lane >= 0 && lane <= 5 ? values[frameAt[lane]] : -9;
  return chain(picks => {
    const base = given(logs, picks);
    return softmax(BOATS.map(i => {
      if (picks.includes(i)) return -Infinity;
      const lane = lanes[i];
      const row = [lane, lane - i, logs.win[i], speed[i], surprise[i], lead[i], at(speed, lane - 1), at(speed, lane + 1),
        at(surprise, lane - 1), at(surprise, lane + 1), at(speed, 0), at(surprise, 0), at(logs.win, lane - 1), at(logs.win, lane + 1),
        at(logs.win, 0), items[i][AT.meet_exh], items[i][AT.racer_exh], items[i][AT.motor_exh]];
      picks.forEach((pick, k) => row.push(given(logs, picks.slice(0, k + 1))[i], lanes[pick], lane - lanes[pick], speed[pick],
        surprise[pick], logs.win[pick]));
      row.push(Math.min(5, Math.max(-5, given(own, picks)[i] - given(bare, picks)[i]))); // how far the exhibition moved the own forecast
      return base[i] + treeSum(par.trees[picks.length], row.map(v => Math.floor((v === -Infinity ? -20 : v) * GRID + .5)));
    }));
  });
}

const ROUGH_FEATURES = ["w3_c1", "wv3_c1", "hw3_c2", "tw3_c2", "bw_w4", "bw_wv4"];

export function usableRoughWater(rough, params, model) {
  return Boolean(
    rough?.version === 1 &&
    rough.curve === "log1p" &&
    String(rough.features) === String(ROUGH_FEATURES) &&
    rough.base_version === model?.version &&
    rough.long_model === params?.long?.model &&
    Array.isArray(rough.weights) &&
    rough.weights.length === 3 &&
    rough.weights.every(row => Array.isArray(row) && row.length === ROUGH_FEATURES.length)
  );
}

function roughWeather(meta) {
  const wind = Array.isArray(meta) && typeof meta[1] === "number" && Number.isFinite(meta[1]) ? meta[1] : NaN;
  const wdir = Array.isArray(meta) && typeof meta[2] === "number" && Number.isFinite(meta[2]) ? meta[2] : NaN;
  const wave = Array.isArray(meta) && typeof meta[3] === "number" && Number.isFinite(meta[3]) ? meta[3] : NaN;
  const w3 = wind > 3 ? Math.log1p(Math.min(12, wind - 3)) : 0;
  const w4 = wind > 4 ? Math.log1p(Math.min(11, wind - 4)) : 0;
  const wv3 = wave > 3 ? Math.log1p(Math.min(15, wave - 3)) : 0;
  const wv4 = wave > 4 ? Math.log1p(Math.min(14, wave - 4)) : 0;
  const hw3 = w3 > 0 && wdir >= 11 && wdir <= 15 ? w3 : 0;
  const tw3 = w3 > 0 && wdir >= 3 && wdir <= 7 ? w3 : 0;
  return { wind, wave, w3, w4, wv3, wv4, hw3, tw3 };
}

export function roughWaterActive(rough, params, model, long, slots, contexts) {
  if (!long || !usableRoughWater(rough, params, model)) return false;
  if (liveFraction(slots.filter(s => s[3] != null).length) <= 0) return false;
  const { w3, wv3 } = roughWeather(contexts?.[0]?.[12]);
  return w3 > 0 || wv3 > 0;
}

// Adjust live mixed forecasts under rough water (wind > 3 m/s or wave > 3 cm).
// Calm races (wind <= 3 and wave <= 3) return `p` unchanged.
function roughWater(rough, p, lanes, meta) {
  const { w3, w4, wv3, wv4, hw3, tw3 } = roughWeather(meta);
  if (w3 === 0 && wv3 === 0) return p;
  const logs = split(p);
  return chain(picks => {
    const base = given(logs, picks);
    const w = rough.weights[picks.length];
    let finiteSum = 0;
    let finiteCount = 0;
    for (let i = 0; i < 6; i++) {
      if (Number.isFinite(base[i])) {
        finiteSum += base[i];
        finiteCount++;
      }
    }
    const bm = finiteCount > 0 ? finiteSum / finiteCount : 0;
    const temp = w[4] * w4 + w[5] * wv4;
    return softmax(BOATS.map(i => {
      if (!Number.isFinite(base[i])) return -Infinity;
      const lane = lanes[i];
      const lift = lane === 0 ? w[0] * w3 + w[1] * wv3 : lane === 1 ? w[2] * hw3 + w[3] * tw3 : 0;
      return base[i] + lift + temp * (base[i] - bm);
    }));
  });
}

const blend = (a, b, f) => a.map((rows, i) => rows.map((row, j) => row.map((v, k) => f(v, b[i][j][k]))));

// Same result shape as predictRace(). Without exhibition times this is the forecast from the race card.
// long: the race's numbers from longLogs(), or null to do without.
// rough: optional rough_water.json parameters applied in live mode when long is present and wind > 3 or wave > 3.
export function refinedRace(model, params, slots, contexts, form, long = null, rough = null) {
  const own = { ...model, rank_heads: { pre: params.pre.heads, live: params.live.heads } };
  const share = liveFraction(slots.filter(s => s[3] != null).length);
  const rows = cardItems(slots, contexts).map((row, i) => [...form[i], ...row]);
  const withLong = (mode, p) => long ? mix(params.long[mode], p, long) : p;
  const extra = long && params.long.exhibit;
  const before = share < 1 || extra ? cube(predictRace(own, slots.map(s => [...s.slice(0, 3), null, ...s.slice(4)]), contexts)) : null;
  const card = before && refine(params.pre, before, slots.map(s => s[1] - 1), rows);
  let result = share < 1 && withLong("pre", card);
  if (share > 0) {
    const mixed = cube(predictRace(own, slots, contexts));
    const lanes = effectiveLiveCourses(slots);
    const after = refine(params.live, share < 1 ? blend(mixed, before, (m, b) => (m - (1 - share) * b) / share) : mixed, lanes, rows);
    let live = extra ? exhibit(extra, withLong("live", after), after, card, lanes, rows) : withLong("live", after);
    if (long && usableRoughWater(rough, params, model)) {
      live = roughWater(rough, live, lanes, contexts?.[0]?.[12]);
    }
    result = share < 1 ? blend(result, live, (a, b) => (1 - share) * a + share * b) : live;
  }
  const tickets = [];
  for (const i of BOATS) for (const j of BOATS) for (const k of BOATS) if (i !== j && i !== k && j !== k) tickets.push(result[i][j][k]);
  return summarizeRace(tickets);
}
