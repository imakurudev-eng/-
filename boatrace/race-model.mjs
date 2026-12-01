const clamp = (value) => Math.max(0.0001, Math.min(0.9999, value));
const logit = (p) => Math.log(clamp(p) / (1 - clamp(p)));
const sigmoid = (x) => 1 / (1 + Math.exp(-x));
const shrunk = (row, target, prior, strength) =>
  (row[target + 1] + strength * prior) / (row[0] + strength);

function features(slot, meanMotor, meanHull, times, modelContext, target, prior, live) {
  const [, , motor, exhibition, hull] = slot;
  const [racer, venue, seasonal, local, entry, home, grade, wind, wave] = modelContext;
  const [windows, wr, ability] = racer;
  const base = logit(prior);
  const atVenue = logit(shrunk(venue, target, prior, 180));
  const atSeason = logit(shrunk(seasonal, target, sigmoid(atVenue), 90));
  const hasExhibition = live && times.length >= 2 && exhibition !== null;
  return [
    1, ...windows.map(row => logit(shrunk(row, target, prior, 24)) - base),
    wr - 5.45, ability > 0 ? (ability - 55) / 10 : 0, (0.17 - windows[2][4]) * 10,
    atVenue - base, atSeason - atVenue, local[target],
    Number(home), entry, Number(grade === "SG"), Number(grade === "G1"), Number(grade === "women"),
    (wind - 3) / 3, (wave - 2) / 3,
    motor === null ? 0 : (motor - 35) / 10, motor === null ? 0 : (motor - meanMotor) / 10,
    Number(motor === null),
    hull === null ? 0 : (hull - 35) / 10, hull === null ? 0 : (hull - meanHull) / 10,
    Number(hull === null),
    hasExhibition ? (exhibition - Math.min(...times)) * 10 : 0,
    hasExhibition ? times.filter(t => t < exhibition).length / 5 : 0, Number(!hasExhibition),
  ];
}

export function predictBoat(model, weights, slot, context, motorMean, hullMean, times, live) {
  const course = slot[1] - 1;
  return weights[course].map((row, target) => {
    const prior = model.prior[course][target];
    const values = features(slot, motorMean, hullMean, times, context, target, prior, live);
    return sigmoid(row.reduce((sum, w, i) => sum + w * values[i], logit(prior)));
  });
}

export function normalizeWin(raw) {
  const logits = raw.map(logit);
  let lo = -20;
  let hi = 20;
  for (let i = 0; i < 46; i++) {
    const mid = (lo + hi) / 2;
    const sum = logits.reduce((total, value) => total + sigmoid(value + mid), 0);
    if (sum > 1) hi = mid;
    else lo = mid;
  }
  const adjusted = logits.map(value => sigmoid(value + (lo + hi) / 2));
  const total = adjusted.reduce((sum, value) => sum + value, 0);
  return adjusted.map(v => v / total);
}

export function predictRace(model, slots, contexts, mode) {
  const live = mode === "live";
  const weights = live ? model.live_weights : model.pre_race_weights;
  const motors = slots.map(slot => slot[2]).filter(x => x !== null);
  const times = slots.map(slot => slot[3]).filter(x => x !== null);
  const hulls = slots.map(slot => slot[4]).filter(x => x !== null);
  const mean = values => values.length ? values.reduce((sum, v) => sum + v, 0) / values.length : 35;
  const motorMean = mean(motors);
  const hullMean = mean(hulls);
  const raw = slots.map((slot, i) => predictBoat(model, weights, slot, contexts[i], motorMean, hullMean, times, live));
  const normalized = normalizeWin(raw.map(row => row[0]));
  return raw.map((row, i) => {
    const win = normalized[i];
    const top2 = Math.max(win, row[1]);
    return [win, top2, Math.max(top2, row[2])];
  });
}

export function harville(win) {
  const exacta = [];
  const trifecta = [];
  for (const [i, first] of win.entries()) {
    for (const [j, second] of win.entries()) {
      if (j === i) continue;
      const pair = first * second / (1 - first);
      exacta.push([`${i + 1}-${j + 1}`, pair, i + 1]);
      for (const [k, third] of win.entries()) {
        if (k === i || k === j) continue;
        const p = pair * third / (1 - first - second);
        trifecta.push([`${i + 1}-${j + 1}-${k + 1}`, p, i + 1]);
      }
    }
  }
  const descending = (a, b) => b[1] - a[1];
  return { exacta: exacta.sort(descending), trifecta: trifecta.sort(descending) };
}

export function explainSingle(model, slot, modelContext) {
  const [, course, motor] = slot;
  const row = model.pre_race_weights[course - 1][0];
  const prior = model.prior[course - 1][0];
  // With no other boats, the race-relative motor term is zero.
  const mean = motor ?? 35;
  const values = features(slot, mean, 35, [], modelContext, 0, prior, false);
  const contributions = row.map((weight, i) => weight * values[i]);
  const groups = [
    ["選手コース実力", [1, 2, 3, 4, 5]],
    ["競艇場・季節特性", [7, 8]],
    ["コース別ST力", [6]],
    ["当地相性", [9]],
    ["地元支部・進入傾向", [10, 11]],
    ["気象・開催区分・機力", [12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22]],
    ["コース別切片", [0]],
  ];
  const probabilities = predictBoat(model, model.pre_race_weights, slot, modelContext, mean, 35, [], false);
  const [win, top2, top3] = probabilities;
  return {
    win: win * 100,
    top2: Math.max(win, top2) * 100,
    top3: Math.max(win, top2, top3) * 100,
    terms: groups.map(([label, indices]) => ({ label, val: indices.reduce((sum, i) => sum + contributions[i], 0) })),
    pNat: prior * 100,
    pVen: shrunk(modelContext[1], 0, prior, 180) * 100,
  };
}
