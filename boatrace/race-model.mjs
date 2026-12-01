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

function boatScores(model, weights, slot, context, motorMean, hullMean, times, live) {
  const course = slot[1] - 1;
  return weights[course].map((row, target) => {
    const prior = model.prior[course][target];
    const values = features(slot, motorMean, hullMean, times, context, target, prior, live);
    return row.reduce((sum, w, i) => sum + w * values[i], logit(prior));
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

export function liveFraction(count) {
  return count < 3 ? 0 : (count - 1) / 5;
}

export function assembleModelContext(racer, stadium, course, frame, season, grade, wind, wave, local, home) {
  const neutral = [0, 0, 0, 0, .17];
  const empty = [0, 0, 0, 0];
  const courseStats = racer.courses?.[course - 1];
  const windows = [...(racer.features?.[course - 1] ?? [neutral, neutral]),
    racer.features && courseStats ? courseStats.slice(0, 5) : neutral];
  return [
    [windows, racer.eff_wr ?? 5.45, racer.ability ?? 0],
    stadium.history?.[course - 1] ?? empty, stadium.season_history?.[season]?.[course - 1] ?? empty,
    local?.slice(5, 8) ?? [0, 0, 0], racer.entryChanges?.[frame - 1] ?? 0, home,
    grade, wind ?? stadium.weather_proxy?.[0] ?? stadium.wind, wave ?? stadium.weather_proxy?.[1] ?? stadium.wave,
  ];
}

const orders = [];
for (let i = 0; i < 6; i++) {
  for (let j = 0; j < 6; j++) {
    if (j === i) continue;
    for (let k = 0; k < 6; k++) {
      if (k !== i && k !== j) orders.push([i, j, k]);
    }
  }
}

export function finishDistribution(win, scores, heads) {
  function conditional(head, previous) {
    const z = win.map((p, i) => {
      if (previous.includes(i)) return -Infinity;
      let score = head[0] * Math.log(p) + head[1] * scores[i][1] + head[2] * scores[i][2];
      if (i > 0) score += head[2 + i];
      previous.forEach((j, step) => {
        const gap = i - j;
        const offset = 8 + 4 * step;
        score += head[offset] * Number(gap > 0) + head[offset + 1] * Number(gap === 1) +
          head[offset + 2] * Number(gap === -1) + head[offset + 3] * Math.abs(gap) / 5;
      });
      return score;
    });
    const max = Math.max(...z);
    const strength = z.map(value => Math.exp(value - max));
    const total = strength.reduce((sum, value) => sum + value, 0);
    return strength.map(value => value / total);
  }

  const second = win.map((_, i) => conditional(heads[0], [i]));
  const third = win.map((_, i) => win.map((_, j) => i === j ? null : conditional(heads[1], [i, j])));
  return orders.map(([i, j, k]) => win[i] * second[i][j] * third[i][j][k]);
}

export function harville(win) {
  const neutral = win.map(() => [0, 0, 0]);
  const heads = [12, 16].map(size => Array.from({ length: size }, (_, i) => Number(i === 0)));
  return finishDistribution(win, neutral, heads);
}

export function summarizeRace(tickets) {
  const probabilities = Array.from({ length: 6 }, () => [0, 0, 0]);
  const pairs = new Map();
  const trifecta = tickets.map((p, index) => {
    const [i, j, k] = orders[index];
    probabilities[i][0] += p;
    probabilities[i][1] += p;
    probabilities[i][2] += p;
    probabilities[j][1] += p;
    probabilities[j][2] += p;
    probabilities[k][2] += p;
    const code = `${i + 1}-${j + 1}`;
    pairs.set(code, (pairs.get(code) ?? 0) + p);
    return [`${code}-${k + 1}`, p, i + 1];
  });
  const descending = (a, b) => b[1] - a[1];
  const exacta = [...pairs].map(([code, p]) => [code, p, Number(code[0])]).sort(descending);
  return { probabilities, exacta, trifecta: trifecta.sort(descending) };
}

export function predictRace(model, slots, contexts) {
  const liveTimes = slots.map(slot => slot[3]).filter(x => x !== null);
  const fraction = liveFraction(liveTimes.length);
  const mean = values => {
    const present = values.filter(x => x !== null);
    return present.length ? present.reduce((sum, x) => sum + x, 0) / present.length : 35;
  };
  const motor = mean(slots.map(s => s[2]));
  const hull = mean(slots.map(s => s[4]));
  function tickets(mode) {
    const live = mode === "live";
    const weights = live ? model.live_weights : model.pre_race_weights;
    const scores = slots.map((slot, i) => boatScores(model, weights, slot, contexts[i], motor, hull, liveTimes, live));
    const win = normalizeWin(scores.map(row => sigmoid(row[0])));
    return model.rank_heads ? finishDistribution(win, scores, model.rank_heads[mode]) : harville(win);
  }

  if (fraction === 0) return summarizeRace(tickets("pre"));
  if (fraction === 1) return summarizeRace(tickets("live"));
  const before = tickets("pre");
  const after = tickets("live");
  return summarizeRace(before.map((p, i) => (1 - fraction) * p + fraction * after[i]));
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
  const probabilities = boatScores(model, model.pre_race_weights, slot, modelContext, mean, 35, [], false).map(sigmoid);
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
