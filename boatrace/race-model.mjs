import { neutralRatings } from "./ratings.mjs";

const clamp = (value) => Math.max(0.0001, Math.min(0.9999, value));
const logit = (p) => Math.log(clamp(p) / (1 - clamp(p)));
const sigmoid = (x) => 1 / (1 + Math.exp(-x));
const shrunk = (row, target, prior, strength) =>
  (row[target + 1] + strength * prior) / (row[0] + strength);

const SERIES_PTS = new Map([["1", 10], ["2", 8], ["3", 6], ["4", 4], ["5", 2], ["6", 1]]);
const INCIDENT_CHARS = new Set(["F", "L", "S", "K"]);
const NEUTRAL_WINDOW = [0, 0, 0, 0, 0.17];
const EMPTY_COUNTS = [0, 0, 0, 0];
const DEFAULT_RECENT = [0, 0, 0, 0.17, 0];
const DEFAULT_TACTICAL = [0.55, 0.54, 0.11, 0.10, 0.05];
const DEFAULT_RACE_META = [0, null, null, null, null, 0, 0, 0, 0, 0, 0];
export const CLASS_MAP = { A1: 1.0, A2: 0.33, B1: -0.33, B2: -1.0 };

export function effectiveLiveCourses(slots) {
  if (slots.some(s => s[1] !== s[0])) {
    return slots.map(s => s[1] - 1);
  }
  const pvs = slots.map(s => (s.length > 11 && s[11] != null ? s[11] : null));
  if (pvs.some(p => p !== null && Number.isInteger(p[0]) && p[0] >= 1 && p[0] <= 6)) {
    const pvC = pvs.map((p, i) => (
      p !== null && Number.isInteger(p[0]) && p[0] >= 1 && p[0] <= 6 ? p[0] - 1 : slots[i][1] - 1
    ));
    if (new Set(pvC).size === 6) return pvC;
  }
  return slots.map(s => s[1] - 1);
}

export function parseSeries(text) {
  if (!text) return 0;
  let pts = 0;
  let n = 0;
  for (const ch of String(text)) {
    const val = SERIES_PTS.get(ch);
    if (val !== undefined) {
      pts += val;
      n += 1;
    } else if (INCIDENT_CHARS.has(ch)) {
      n += 1;
    }
  }
  if (n === 0) return 0;
  const avg = (pts + 3 * 5.1667) / (n + 3);
  return (avg - 5.1667) / 3;
}

function softmax(values) {
  const max = Math.max(...values);
  const exp = values.map(v => Math.exp(v - max));
  const total = exp.reduce((sum, v) => sum + v, 0);
  return exp.map(v => v / total);
}

function evalTrees(trees, row, featureScale) {
  if (!trees || !trees.length) return 0;
  // Older models do not declare a scale and retain exact legacy inputs.
  if (featureScale != null) {
    row = row.map(v => Math.fround(Math.floor(v * featureScale + 0.5) / featureScale));
  }
  let total = 0;
  for (let t = 0; t < trees.length; t++) {
    const [feat, thresh, left, right, vals] = trees[t];
    let node = 0;
    while (node >= 0) {
      node = row[feat[node]] <= thresh[node] ? left[node] : right[node];
    }
    total += vals[-node - 1];
  }
  return total;
}

/* ---------- Legacy v3 26-feature helpers ---------- */
function featuresV3(slot, meanMotor, meanHull, times, modelContext, target, prior, live) {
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

function boatScoresV3(model, weights, slot, context, motorMean, hullMean, times, live) {
  const course = slot[1] - 1;
  return weights[course].map((row, target) => {
    const prior = model.prior[course][target];
    const values = featuresV3(slot, motorMean, hullMean, times, context, target, prior, live);
    return row.reduce((sum, w, i) => sum + w * values[i], logit(prior));
  });
}

/* ---------- BOATRATE v4/v5 93-feature race tensor (0..57 identical to v4) ---------- */
function raceFeatures(model, slots, contexts, live) {
  const motors = slots.map(s => s[2]).filter(x => x != null);
  const hulls = slots.map(s => s[4]).filter(x => x != null);
  const meanMotor = motors.length ? motors.reduce((a, b) => a + b, 0) / motors.length : 35;
  const meanHull = hulls.length ? hulls.reduce((a, b) => a + b, 0) / hulls.length : 35;

  const exhs = slots.map(s => s[3] ?? null);
  const validExhs = exhs.filter(e => e !== null);
  const hasExhRace = live && validExhs.length >= 2;
  const minExh = hasExhRace ? Math.min(...validExhs) : 0;
  const meanExh = hasExhRace ? validExhs.reduce((a, b) => a + b, 0) / validExhs.length : 0;
  const stdExh = hasExhRace
    ? Math.max(0.03, Math.sqrt(validExhs.reduce((a, e) => a + (e - meanExh) ** 2, 0) / validExhs.length))
    : 0.05;

  const byCourse = new Map();
  slots.forEach((s, i) => byCourse.set(s[1], i));

  const fanWrs = contexts.map(c => c[0][1]);
  const meanFanWr = fanWrs.reduce((a, b) => a + b, 0) / 6;
  const abilities = contexts.map(c => (c[0][2] > 0 ? c[0][2] : 55));
  const meanAbility = abilities.reduce((a, b) => a + b, 0) / 6;

  const progWrs = slots.map((s, i) => (s.length > 5 && s[5] != null && s[5] > 0 ? s[5] : fanWrs[i]));
  const meanProgWr = progWrs.reduce((a, b) => a + b, 0) / 6;
  const fieldStdWr = Math.sqrt(progWrs.reduce((a, w) => a + (w - meanProgWr) ** 2, 0) / 6);
  const serScores = slots.map(s => parseSeries(s.length > 9 ? s[9] : null));
  const meanSeries = serScores.reduce((a, b) => a + b, 0) / 6;

  const recents = contexts.map(c => (c.length > 9 && c[9] ? c[9] : DEFAULT_RECENT));
  const tacticals = contexts.map(c => (c.length > 10 && c[10] ? c[10] : DEFAULT_TACTICAL));
  const directs = contexts.map(c => (c.length > 11 && c[11] ? c[11] : EMPTY_COUNTS));

  const effSts = contexts.map((c, i) => 0.5 * c[0][0][2][4] + 0.5 * recents[i][3]);
  const meanSt = effSts.reduce((a, b) => a + b, 0) / 6;

  const c1Idx = byCourse.get(1);
  const c2Idx = byCourse.get(2);
  const c3Idx = byCourse.get(3);
  const c4Idx = byCourse.get(4);
  const c1Nige = c1Idx !== undefined ? tacticals[c1Idx][0] - 0.55 : 0;
  const c2Wall = c2Idx !== undefined ? tacticals[c2Idx][1] - 0.54 : 0;
  const c3Atk = c3Idx !== undefined ? tacticals[c3Idx][2] - 0.11 : 0;
  const c4Atk = c4Idx !== undefined ? tacticals[c4Idx][3] - 0.10 : 0;
  const outerVals = [4, 5, 6].map(k => byCourse.get(k)).filter(idx => idx !== undefined).map(idx => tacticals[idx][4]);
  const outerMaezuke = (outerVals.length ? Math.max(...outerVals) : 0.05) - 0.05;

  const cLogits = slots.map((s, i) => {
    const lane = s[1] - 1;
    const win1y = contexts[i][0][0][1];
    return [0, 1, 2].map(t => {
      const prior = model.prior[lane][t];
      return logit(shrunk(win1y, t, prior, 24)) - logit(prior);
    });
  });
  const meanCLogits = [0, 1, 2].map(t => cLogits.reduce((a, row) => a + row[t], 0) / 6);
  const motorAbsAll = slots.map(s => (s[2] != null ? (s[2] - 35) / 10 : 0));
  const c1Pwr = c1Idx !== undefined ? progWrs[c1Idx] : meanProgWr;

  // v5 Extended Program aggregates [58:73]
  const exts = slots.map(s => (s.length > 10 && s[10] != null ? s[10] : null));
  const flyings = exts.map(e => (e && e[0] != null ? Math.min(2, Number(e[0])) : 0));
  const lates = exts.map(e => (e && e[1] != null ? Math.min(2, Number(e[1])) : 0));
  const avgSts = exts.map(e => (e && e[2] != null && e[2] >= 0.05 && e[2] <= 0.40 ? Number(e[2]) : null));
  const validAst = avgSts.filter(v => v !== null);
  const meanAst = validAst.length ? validAst.reduce((a, b) => a + b, 0) / validAst.length : 0.17;

  const nat3s = exts.map(e => (e && e[3] != null && e[3] > 0 ? Number(e[3]) : null));
  const validN3 = nat3s.filter(v => v !== null);
  const meanN3 = validN3.length ? validN3.reduce((a, b) => a + b, 0) / validN3.length : 50;

  const mot3s = exts.map(e => (e && e[5] != null && e[5] > 0 ? Number(e[5]) : null));
  const validM3 = mot3s.filter(v => v !== null);
  const meanM3 = validM3.length ? validM3.reduce((a, b) => a + b, 0) / validM3.length : 50;

  const weights = exts.map(e => (e && e[7] != null && e[7] >= 40 && e[7] <= 70 ? Number(e[7]) : null));
  const validWt = weights.filter(v => v !== null);
  const meanWt = validWt.length ? validWt.reduce((a, b) => a + b, 0) / validWt.length : 52;

  const raceMeta = contexts[0].length > 12 && contexts[0][12] != null ? contexts[0][12] : DEFAULT_RACE_META;
  const isHighClass = raceMeta[0] ? 1 : 0;
  const c1HasF = c1Idx !== undefined && flyings[c1Idx] > 0 ? 1 : 0;

  // v6 Racer Class & Non-Stale Race Context [93:102]
  const clss = exts.map(e => (e && e.length > 9 && e[9] != null ? Number(e[9]) : -0.33));
  const meanCls = clss.reduce((a, b) => a + b, 0) / 6;
  const c1Cls = c1Idx !== undefined ? clss[c1Idx] : meanCls;
  const tideLv = raceMeta.length > 5 && raceMeta[5] != null ? Number(raceMeta[5]) : 0;
  const tideSlope = raceMeta.length > 6 && raceMeta[6] != null ? Number(raceMeta[6]) : 0;
  const isNight = raceMeta.length > 7 && raceMeta[7] != null ? Number(raceMeta[7]) : 0;
  const isMorn = raceMeta.length > 8 && raceMeta[8] != null ? Number(raceMeta[8]) : 0;
  const rnoNorm = raceMeta.length > 9 && raceMeta[9] != null ? Number(raceMeta[9]) : 0;
  const gradeP = raceMeta.length > 10 && raceMeta[10] != null ? Number(raceMeta[10]) : 0;

  // v5 Live Beforeinfo aggregates [73:93]
  const pvs = slots.map(s => (live && s.length > 11 && s[11] != null ? s[11] : null));
  const hasPv = pvs.some(p => p !== null && (p[0] != null || p[1] != null || p[2] != null));
  const pvCourses = pvs.map((p, i) => (
    hasPv && p && Number.isInteger(p[0]) && p[0] >= 1 && p[0] <= 6 ? p[0] : slots[i][0]
  ));
  const pvC1MovedOut = hasPv && pvCourses[0] !== 1 ? 1 : 0;
  const pvAnyMovedIn = hasPv && pvCourses.some((pc, k) => pc < slots[k][0]) ? 1 : 0;
  const pvByCourse = new Map();
  pvCourses.forEach((pc, k) => pvByCourse.set(pc, k));

  // v6 Permutation-safe pre-race courses for [102:108]
  const pvCPerm = new Set(pvCourses).size === 6 ? pvCourses : slots.map(s => s[0]);
  const pvPermByC = new Map();
  pvCPerm.forEach((pc, k) => pvPermByC.set(pc, k));

  const pvStsRaw = pvs.map(p => (
    hasPv && p && p[1] != null ? Math.max(-0.10, Math.min(0.40, Number(p[1]))) : null
  ));
  const validPst = pvStsRaw.filter(v => v !== null);
  const meanPst = validPst.length ? validPst.reduce((a, b) => a + b, 0) / validPst.length : 0.10;

  const pvTilts = pvs.map(p => (hasPv && p && p[2] != null ? Number(p[2]) : 0));
  const meanTilt = hasPv ? pvTilts.reduce((a, b) => a + b, 0) / 6 : 0;

  let pvWs = 0;
  let pvWv = 0;
  let pvHw = 0;
  let pvTw = 0;
  let pvWat = 0;
  if (live) {
    const [, ws, wd, wv, wat] = raceMeta;
    if (ws != null) {
      pvWs = (ws - 3) / 3;
      if (wd != null && wd !== 17) {
        if (wd >= 11 && wd <= 15) pvHw = ws / 5;
        else if (wd >= 3 && wd <= 7) pvTw = ws / 5;
      }
    }
    if (wv != null) pvWv = (wv - 2) / 3;
    if (wat != null && wat >= 0 && wat <= 40) pvWat = (wat - 18) / 10;
  }

  return slots.map((slot, i) => {
    const [frame, course, motor = null, exh = null, hull = null] = slot;
    const [racer, venue, seasonal, local, entry, home, grade, wind, wave] = contexts[i];
    const [windows, wr, ability] = racer;
    const hasExh = hasExhRace && exh !== null;

    const pWr = progWrs[i];
    const p2rRaw = slot.length > 6 ? slot[6] : null;
    const p2r = p2rRaw != null && p2rRaw > 0 ? (p2rRaw - 35) / 15 : 0;
    const locWrRaw = slot.length > 7 ? slot[7] : null;
    const loc2rRaw = slot.length > 8 ? slot[8] : null;
    const hasLoc = locWrRaw != null && locWrRaw > 0;
    const locWr = hasLoc ? locWrRaw - 5.45 : 0;
    const loc2r = hasLoc && loc2rRaw != null ? (loc2rRaw - 35) / 15 : 0;
    const serScore = serScores[i];

    const [recW, recT2, recT3, recSt, recF] = recents[i];
    const recByT = [recW, recT2, recT3];
    const inIdx = course > 1 ? byCourse.get(course - 1) : undefined;
    const outIdx = course < 6 ? byCourse.get(course + 1) : undefined;
    const stVsIn = inIdx !== undefined ? (effSts[inIdx] - effSts[i]) * 10 : 0;
    const stVsOut = outIdx !== undefined ? (effSts[i] - effSts[outIdx]) * 10 : 0;
    const atkFeat = course === 1 ? c3Atk + c4Atk : (course === 3 ? c3Atk : (course === 4 ? c4Atk : 0));

    const exhDelta = hasExh ? (exh - minExh) * 10 : 0;
    const exhRank = hasExh ? validExhs.filter(x => x < exh).length / 5 : 0;
    const exhZ = hasExh ? (exh - meanExh) / stdExh : 0;
    const exhIn = hasExh && inIdx !== undefined && exhs[inIdx] !== null ? (exhs[inIdx] - exh) * 10 : 0;
    const exhOut = hasExh && outIdx !== undefined && exhs[outIdx] !== null ? (exh - exhs[outIdx]) * 10 : 0;
    const isFastestExh = hasExh && exhDelta < 0.01 ? 1 : 0;

    let maxOtherWr = -Infinity;
    let maxOtherMot = -Infinity;
    for (let j = 0; j < 6; j++) {
      if (j === i) continue;
      if (progWrs[j] > maxOtherWr) maxOtherWr = progWrs[j];
      if (motorAbsAll[j] > maxOtherMot) maxOtherMot = motorAbsAll[j];
    }
    const wrVsBestOther = pWr - maxOtherWr;
    const wrVsC1 = course === 1 ? wrVsBestOther : pWr - c1Pwr;
    const motVsBestOther = motorAbsAll[i] - maxOtherMot;
    const direct = directs[i];

    // v5 Extended Program per-boat [58:73]
    const e = exts[i];
    const insideHasF = inIdx !== undefined && flyings[inIdx] > 0 ? 1 : 0;
    const ast = avgSts[i];
    const n3 = nat3s[i];
    const l3 = e && e[4] != null && e[4] > 0 ? Number(e[4]) : null;
    const m3 = mot3s[i];
    const b3 = e && e[6] != null && e[6] > 0 ? Number(e[6]) : null;
    const wt = weights[i];
    const age = e && e[8] != null && e[8] >= 15 && e[8] <= 80 ? Number(e[8]) : null;

    const extTail = [
      flyings[i],
      c1HasF,
      insideHasF,
      lates[i],
      ast !== null ? (0.17 - ast) * 10 : 0,
      ast !== null ? (meanAst - ast) * 10 : 0,
      n3 !== null ? (n3 - 50) / 20 : 0,
      n3 !== null ? (n3 - meanN3) / 20 : 0,
      l3 !== null ? (l3 - 50) / 20 : 0,
      m3 !== null ? (m3 - 50) / 20 : 0,
      m3 !== null ? (m3 - meanM3) / 20 : 0,
      b3 !== null ? (b3 - 50) / 20 : 0,
      wt !== null ? (meanWt - wt) / 3 : 0,
      age !== null ? (age - 38) / 10 : 0,
      isHighClass,
    ];

    // v5 Live Beforeinfo per-boat [73:93]
    const p = pvs[i];
    let pvTail;
    if (hasPv && p !== null) {
      const pc = pvCourses[i];
      const pst = pvStsRaw[i];
      const pvIn = pc > 1 ? pvByCourse.get(pc - 1) : undefined;
      const pvOut = pc < 6 ? pvByCourse.get(pc + 1) : undefined;
      const pstIn = pst !== null && pvIn !== undefined && pvStsRaw[pvIn] !== null ? (pvStsRaw[pvIn] - pst) * 10 : 0;
      const pstOut = pst !== null && pvOut !== undefined && pvStsRaw[pvOut] !== null ? (pst - pvStsRaw[pvOut]) * 10 : 0;
      pvTail = [
        Number(pc !== frame),
        frame - pc,
        pvC1MovedOut,
        pvAnyMovedIn,
        pst !== null ? (0.10 - pst) * 10 : 0,
        pst !== null && pst < 0 ? 1 : 0,
        pst !== null ? (meanPst - pst) * 10 : 0,
        pstIn,
        pstOut,
        pvTilts[i],
        pvTilts[i] >= 0.5 ? 1 : 0,
        pvTilts[i] - meanTilt,
        p[3] != null ? Number(p[3]) : 0,
        p[4] ? 1 : 0,
        p[5] != null ? Math.min(3, Number(p[5])) : 0,
        pvWs,
        pvWv,
        pvHw,
        pvTw,
        pvWat,
      ];
    } else {
      pvTail = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, pvWs, pvWv, pvHw, pvTw, pvWat];
    }

    // v6 [93:102] Pre+Live context + [102:108] Live-only pv-course interactions
    const v6PreTail = [
      clss[i],
      clss[i] - meanCls,
      clss[i] - c1Cls,
      tideLv,
      tideSlope,
      isNight,
      isMorn,
      rnoNorm,
      gradeP,
    ];
    let v6PvTail;
    if (live) {
      const pcP = pvCPerm[i];
      const pvinI = pcP > 1 ? pvPermByC.get(pcP - 1) : undefined;
      const pvoutI = pcP < 6 ? pvPermByC.get(pcP + 1) : undefined;
      const pvExhIn = hasExh && pvinI !== undefined && exhs[pvinI] !== null ? (exhs[pvinI] - exh) * 10 : 0;
      const pvExhOut = hasExh && pvoutI !== undefined && exhs[pvoutI] !== null ? (exh - exhs[pvoutI]) * 10 : 0;
      const pvInF = pvinI !== undefined && flyings[pvinI] > 0 ? 1 : 0;
      const pvStInP = hasPv && pvStsRaw[i] !== null && pvinI !== undefined && pvStsRaw[pvinI] !== null
        ? (pvStsRaw[pvinI] - pvStsRaw[i]) * 10
        : 0;
      const pvSlit = 0.5 * pvExhIn + 0.5 * pvStInP;
      v6PvTail = [
        pvExhIn,
        pvExhOut,
        pvInF,
        pvSlit,
        pcP >= 4 ? pvHw : 0,
        pcP === 1 ? pvWs : 0,
      ];
    } else {
      v6PvTail = [0, 0, 0, 0, 0, 0];
    }

    return [0, 1, 2].map(t => {
      const prior = model.prior[course - 1][t];
      const base = logit(prior);
      const venP = shrunk(venue, t, prior, 180);
      const seasP = shrunk(seasonal, t, venP, 90);
      const directVc = (direct[t + 1] - direct[0] * venP) / (direct[0] + 16);
      return [
        // [0:26] v3 baseline
        1,
        logit(shrunk(windows[0], t, prior, 24)) - base,
        logit(shrunk(windows[1], t, prior, 24)) - base,
        logit(shrunk(windows[2], t, prior, 24)) - base,
        wr - 5.45,
        ability > 0 ? (ability - 55) / 10 : 0,
        (0.17 - windows[2][4]) * 10,
        logit(venP) - base,
        logit(seasP) - logit(venP),
        local[t],
        Number(home),
        entry,
        Number(grade === "SG"),
        Number(grade === "G1"),
        Number(grade === "women"),
        (wind - 3) / 3,
        (wave - 2) / 3,
        motorAbsAll[i],
        motor != null ? (motor - meanMotor) / 10 : 0,
        Number(motor == null),
        hull != null ? (hull - 35) / 10 : 0,
        hull != null ? (hull - meanHull) / 10 : 0,
        Number(hull == null),
        exhDelta,
        exhRank,
        Number(!hasExh),
        // [26:34] Live B-file program features
        pWr - 5.45,
        pWr - meanProgWr,
        p2r,
        locWr,
        Number(!hasLoc),
        loc2r,
        serScore,
        serScore - meanSeries,
        // [34:40] Walk-forward recent form + ST + F + direct VC + momentum + maezuke
        recByT[t],
        (0.17 - recSt) * 10,
        Math.min(2, recF),
        directVc,
        pWr - wr,
        tacticals[i][4] - 0.05,
        // [40:50] Opponent / neighbor / tactical interactions
        wr - meanFanWr,
        (abilities[i] - meanAbility) / 10,
        (meanSt - effSts[i]) * 10,
        stVsIn,
        stVsOut,
        c1Nige,
        c2Wall,
        atkFeat,
        outerMaezuke,
        cLogits[i][t] - meanCLogits[t],
        // [50:53] Richer exhibition features
        exhZ,
        exhIn,
        exhOut,
        // [53:58] Race dominance / seed-race structure
        wrVsBestOther,
        wrVsC1,
        fieldStdWr,
        isFastestExh,
        motVsBestOther,
        // [58:73] Extended program + [73:93] Live beforeinfo + [93:108] v6 features
        ...extTail,
        ...pvTail,
        ...v6PreTail,
        ...v6PvTail,
        ...(model.version === 7 ? slot[12] ?? neutralRatings : []),
      ];
    });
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

export function assembleModelContext(
  racer, stadium, course, frame, season, grade, wind, wave, local, home, directCounts, raceMeta
) {
  const courseStats = racer.courses?.[course - 1];
  const windows = [...(racer.features?.[course - 1] ?? [NEUTRAL_WINDOW, NEUTRAL_WINDOW]),
    racer.features && courseStats ? courseStats.slice(0, 5) : NEUTRAL_WINDOW];
  const base = [
    [windows, racer.eff_wr ?? 5.45, racer.ability ?? 0],
    stadium.history?.[course - 1] ?? EMPTY_COUNTS, stadium.season_history?.[season]?.[course - 1] ?? EMPTY_COUNTS,
    local?.slice(5, 8) ?? [0, 0, 0], racer.entryChanges?.[frame - 1] ?? 0, home,
    grade, wind ?? stadium.weather_proxy?.[0] ?? stadium.wind, wave ?? stadium.weather_proxy?.[1] ?? stadium.wave,
  ];
  if (directCounts !== undefined || raceMeta !== undefined || racer.recent !== undefined || racer.tactical !== undefined) {
    base.push(
      racer.recent ?? DEFAULT_RECENT,
      racer.tactical ?? DEFAULT_TACTICAL,
      directCounts ?? EMPTY_COUNTS,
    );
    if (raceMeta !== undefined) {
      base.push(raceMeta ?? DEFAULT_RACE_META);
    }
  }
  return base;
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
    return softmax(z);
  }

  const second = win.map((_, i) => conditional(heads[0], [i]));
  const third = win.map((_, i) => win.map((_, j) => i === j ? null : conditional(heads[1], [i, j])));
  return orders.map(([i, j, k]) => win[i] * second[i][j] * third[i][j][k]);
}

export function finishDistributionV4(win, winLogits, scores, heads, courses) {
  const lanes = courses ?? [0, 1, 2, 3, 4, 5];
  const logw = win.map(p => Math.log(Math.max(1e-7, Math.min(1, p))));
  const s2m1 = scores.map((row, i) => row[1] - winLogits[i]);
  const s3m2 = scores.map(row => row[2] - row[1]);

  const base = heads.map(h => win.map((_, i) => {
    const lane = lanes[i];
    return logw[i] * h[0] + winLogits[i] * h[1] + scores[i][1] * h[2] + scores[i][2] * h[3]
      + s2m1[i] * h[4] + s3m2[i] * h[5] + (lane > 0 ? h[5 + lane] : 0);
  }));

  function conditional(stage, previous) {
    const h = heads[stage];
    const w0Lane = lanes[previous[0]];
    const w0Is1 = Number(w0Lane === 0);
    const w0Is2 = Number(w0Lane === 1);
    const w0Out = Number(w0Lane >= 2);
    const z = win.map((_, i) => {
      if (previous.includes(i)) return -Infinity;
      const lane = lanes[i];
      let score = base[stage][i]
        + w0Is1 * Number(lane === 1) * h[11]
        + w0Is1 * Number(lane === 2) * h[12]
        + w0Is1 * Number(lane >= 3) * h[13]
        + w0Is2 * Number(lane === 0) * h[14]
        + w0Out * Number(lane === 0) * h[15];
      for (let k = 0; k < previous.length; k++) {
        const gap = lane - lanes[previous[k]];
        const off = 16 + 6 * k;
        score += Number(gap > 0) * h[off]
          + Number(gap === 1) * h[off + 1]
          + Number(gap === -1) * h[off + 2]
          + (Math.abs(gap) / 5) * h[off + 3];
        if (k === 0) {
          score += w0Out * Number(gap === 1) * h[off + 4]
            + w0Out * Number(gap > 0) * h[off + 5];
        } else {
          score += w0Out * Number(gap > 0) * h[off + 4]
            + Number(lane - w0Lane === 1) * h[off + 5];
        }
      }
      return score;
    });
    return softmax(z);
  }

  const second = win.map((_, i) => conditional(0, [i]));
  const third = win.map((_, i) => win.map((_, j) => i === j ? null : conditional(1, [i, j])));
  return orders.map(([i, j, k]) => win[i] * second[i][j] * third[i][j][k]);
}

export function finishDistributionV5(win, winLogits, scores, heads, courses) {
  const lanes = courses ?? [0, 1, 2, 3, 4, 5];
  const logw = win.map(p => Math.log(Math.max(1e-7, Math.min(1, p))));
  const s2m1 = scores.map((row, i) => row[1] - winLogits[i]);
  const s3m2 = scores.map(row => row[2] - row[1]);

  const base = heads.map(h => win.map((_, i) => {
    const lane = lanes[i];
    return logw[i] * h[0] + winLogits[i] * h[1] + scores[i][1] * h[2] + scores[i][2] * h[3]
      + s2m1[i] * h[4] + s3m2[i] * h[5] + (lane > 0 ? h[5 + lane] : 0);
  }));

  function conditional(stage, previous) {
    const h = heads[stage];
    const w0Idx = previous[0];
    const w0Lane = lanes[w0Idx];
    const w0P = win[w0Idx];
    const w0Out = Number(w0Lane >= 2);
    const z = win.map((_, i) => {
      if (previous.includes(i)) return -Infinity;
      const lane = lanes[i];
      let score = base[stage][i]
        + Number(w0Lane === 0 && lane === 1) * h[11]
        + Number(w0Lane === 0 && lane === 2) * h[12]
        + Number(w0Lane === 0 && lane === 3) * h[13]
        + Number(w0Lane === 0 && lane === 4) * h[14]
        + Number(w0Lane === 1 && lane === 0) * h[15]
        + Number(w0Lane === 1 && lane === 2) * h[16]
        + Number(w0Lane === 1 && lane === 3) * h[17]
        + Number(w0Lane === 2 && lane === 0) * h[18]
        + Number(w0Lane === 2 && lane === 1) * h[19]
        + Number(w0Lane === 2 && lane === 3) * h[20]
        + Number(w0Lane === 3 && lane === 0) * h[21]
        + Number(w0Lane === 3 && lane === 1) * h[22]
        + Number(w0Lane === 3 && lane === 4) * h[23]
        + Number(w0Lane >= 4 && lane === 0) * h[24]
        + Number(w0Lane >= 4 && lane === 1) * h[25]
        + (w0P * logw[i]) * h[26]
        + (w0P * Number(lane === 0)) * h[27];
      for (let k = 0; k < previous.length; k++) {
        const gap = lane - lanes[previous[k]];
        const off = 28 + 6 * k;
        score += Number(gap > 0) * h[off]
          + Number(gap === 1) * h[off + 1]
          + Number(gap === -1) * h[off + 2]
          + (Math.abs(gap) / 5) * h[off + 3];
        if (k === 0) {
          score += w0Out * Number(gap === 1) * h[off + 4]
            + w0Out * Number(gap > 0) * h[off + 5];
        } else {
          score += w0Out * Number(gap > 0) * h[off + 4]
            + Number(lane - w0Lane === 1) * h[off + 5];
        }
      }
      return score;
    });
    return softmax(z);
  }

  const second = win.map((_, i) => conditional(0, [i]));
  const third = win.map((_, i) => win.map((_, j) => i === j ? null : conditional(1, [i, j])));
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
  const liveTimes = slots.map(slot => slot[3]).filter(x => x != null);
  const fraction = liveFraction(liveTimes.length);
  const version = model.version ?? 3;

  if (version < 4) {
    const mean = values => {
      const present = values.filter(x => x != null);
      return present.length ? present.reduce((sum, x) => sum + x, 0) / present.length : 35;
    };
    const motor = mean(slots.map(s => s[2]));
    const hull = mean(slots.map(s => s[4]));
    function ticketsV3(mode) {
      const live = mode === "live";
      const weights = live ? model.live_weights : model.pre_race_weights;
      const scores = slots.map((slot, i) => boatScoresV3(model, weights, slot, contexts[i], motor, hull, liveTimes, live));
      const win = normalizeWin(scores.map(row => sigmoid(row[0])));
      return model.rank_heads ? finishDistribution(win, scores, model.rank_heads[mode]) : harville(win);
    }
    if (fraction === 0) return summarizeRace(ticketsV3("pre"));
    if (fraction === 1) return summarizeRace(ticketsV3("live"));
    const before = ticketsV3("pre");
    const after = ticketsV3("live");
    return summarizeRace(before.map((p, i) => (1 - fraction) * p + fraction * after[i]));
  }

  const preCourses = slots.map(s => s[1] - 1);
  const liveCourses = effectiveLiveCourses(slots);
  function ticketsModern(mode) {
    const live = mode === "live";
    const cols = live ? model.live_cols : model.pre_cols;
    const wBin = live ? model.live_weights : model.pre_race_weights;
    const wWin = live ? model.live_win_weights : model.pre_win_weights;
    const temp = live ? model.live_win_temp : model.pre_win_temp;
    const gb = version >= 5 ? (live ? model.live_gbdt : model.pre_gbdt) : null;
    const alpha = gb && gb.trees && gb.trees.length ? gb.alpha : 0;
    const trees = alpha > 0 ? gb.trees : null;
    const feats = raceFeatures(model, slots, contexts, live);

    const scores = slots.map((slot, i) => {
      const c = slot[1] - 1;
      return [0, 1, 2].map(t => {
        const fvec = feats[i][t];
        const row = wBin[c][t];
        let acc = logit(model.prior[c][t]);
        for (let k = 0; k < cols.length; k++) acc += row[k] * fvec[cols[k]];
        return acc;
      });
    });

    const winLogits = slots.map((slot, i) => {
      const c = slot[1] - 1;
      const fwin = feats[i][0];
      const row = wWin[c];
      let acc = Math.log(model.prior[c][0]);
      for (let k = 0; k < cols.length; k++) acc += row[k] * fwin[cols[k]];
      if (trees) {
        const gbRow = new Array(cols.length + 1);
        gbRow[0] = c;
        for (let k = 0; k < cols.length; k++) gbRow[k + 1] = fwin[cols[k]];
        acc += alpha * evalTrees(trees, gbRow, gb.feature_scale);
      }
      return temp * acc;
    });

    const win = softmax(winLogits);
    if (version >= 6) {
      return finishDistributionV5(win, winLogits, scores, model.rank_heads[mode], live ? liveCourses : preCourses);
    }
    return finishDistributionV4(win, winLogits, scores, model.rank_heads[mode], preCourses);
  }

  if (fraction === 0) return summarizeRace(ticketsModern("pre"));
  if (fraction === 1) return summarizeRace(ticketsModern("live"));
  const before = ticketsModern("pre");
  const after = ticketsModern("live");
  return summarizeRace(before.map((p, i) => (1 - fraction) * p + fraction * after[i]));
}

export function explainSingle(model, slot, modelContext, stadium = null, season = "") {
  const [, course, motor] = slot;
  const prior = model.prior[course - 1][0];
  const version = model.version ?? 3;
  if (version < 4) {
    const row = model.pre_race_weights[course - 1][0];
    const mean = motor ?? 35;
    const values = featuresV3(slot, mean, 35, [], modelContext, 0, prior, false);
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
    const probabilities = boatScoresV3(model, model.pre_race_weights, slot, modelContext, mean, 35, [], false).map(sigmoid);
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

  // Evaluate chosen boat against 5 league-average opponents at the same venue & conditions
  const grade = modelContext[6];
  const wind = modelContext[7];
  const wave = modelContext[8];
  const avgWindows = [NEUTRAL_WINDOW, NEUTRAL_WINDOW, NEUTRAL_WINDOW];
  const targetExt = slot.length > 10 && slot[10] != null ? slot[10] : null;
  const synSlots = [];
  const synContexts = [];
  for (let c = 1; c <= 6; c++) {
    if (c === course) {
      synSlots.push([c, c, motor ?? null, null, null, null, null, null, null, "", targetExt, null]);
      synContexts.push(modelContext);
    } else {
      synSlots.push([c, c, 35, null, 35, null, null, null, null, "", null, null]);
      synContexts.push([
        [avgWindows, 5.45, 55],
        stadium?.history?.[c - 1] ?? EMPTY_COUNTS,
        stadium?.season_history?.[season]?.[c - 1] ?? EMPTY_COUNTS,
        [0, 0, 0],
        0,
        false,
        grade,
        wind,
        wave,
        DEFAULT_RECENT,
        DEFAULT_TACTICAL,
        EMPTY_COUNTS,
        DEFAULT_RACE_META,
      ]);
    }
  }

  const race = predictRace(model, synSlots, synContexts);
  const [win, top2, top3] = race.probabilities[course - 1];
  const feats = raceFeatures(model, synSlots, synContexts, false)[course - 1][0];
  const cols = model.pre_cols;
  const wRow = model.pre_win_weights[course - 1];
  const temp = model.pre_win_temp;
  const contribByCol = new Map();
  for (let k = 0; k < cols.length; k++) {
    contribByCol.set(cols[k], temp * wRow[k] * feats[cols[k]]);
  }
  const groups = [
    ["選手コース実力・級別・勝率", [1, 2, 3, 4, 5, 26, 27, 28, 38, 40, 41, 49, 53, 54, 55, 64, 65, 70, 71, 93, 94, 95]],
    ["直近調子・F・決まり手", [34, 35, 36, 39, 45, 46, 47, 48, 58, 59, 60, 61]],
    ["競艇場・季節特性", [7, 8]],
    ["ST力（平均・スリット）", [6, 42, 43, 44, 62, 63]],
    ["当地相性（全体・コース別）", [9, 29, 30, 31, 37, 66]],
    ["地元支部・進入傾向", [10, 11]],
    ["気象・潮位・時間帯・機力", [12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 32, 33, 57, 67, 68, 69, 72, 96, 97, 98, 99, 100, 101]],
    ["コース別切片", [0]],
  ];
  const terms = groups.map(([label, indices]) => ({
    label,
    val: indices.reduce((sum, idx) => sum + (contribByCol.get(idx) ?? 0), 0),
  }));
  const gb = version >= 5 ? model.pre_gbdt : null;
  if (gb && gb.trees && gb.trees.length && gb.alpha > 0) {
    const gbRow = [course - 1, ...cols.map(col => feats[col])];
    terms.push({ label: "非線形補正（残差GBDT）", val: temp * gb.alpha * evalTrees(gb.trees, gbRow, gb.feature_scale) });
  }
  return {
    win: win * 100,
    top2: Math.max(win, top2) * 100,
    top3: Math.max(win, top2, top3) * 100,
    terms,
    pNat: prior * 100,
    pVen: shrunk(modelContext[1], 0, prior, 180) * 100,
  };
}
