/**
 * TURFRATE (JRA v3) Pure-JS Inference Engine
 * Exact <1e-9 mathematical parity with scripts/jra/train_jra.py & scripts/jra/rank_jra.py.
 * Supports variable field sizes (N = 2..18), 100 features (Multiplayer Elo, Grade+DayVariant Speed,
 * Stretch Kick / Makuri, Pace Suitability, Prior-Race Standing & Bounce-Back, Continuous Prize Class,
 * Proven Class Ceiling, Direction Affinity, Horse-Jockey Pair, Trainer Surface, Jockey Distance,
 * Handicap Elo Compression & Burden Ratio), Pre-Weight & Live-Weight modes,
 * Plackett-Luce Top-3 CondLogit + 3-Seed Residual GBDT Ensemble + Sequential Rank Model.
 * Zero current-race market odds used.
 */

export const N_FEATURES = 100;
const COND_HEAVY = [0.0, 0.35, 0.70, 1.0];

export const SURF_CODE = { "芝": 0, "ダート": 1, "障害": 2 };
export const COND_CODE = { "良": 0, "稍重": 1, "重": 2, "不良": 3 };
export const GRADE_ORD = {
  "新馬": 0, "未勝利": 1, "一般": 2, "1勝": 2, "2勝": 3,
  "3勝": 4, "OP": 5, "L": 5, "G3": 6, "G2": 7, "G1": 8,
};
export const GRADE_DEFAULT_PRIZE = [720.0, 550.0, 800.0, 1140.0, 1840.0, 2400.0, 4300.0, 6700.0, 15000.0];
export const SEX_CODE = { "牡": 0, "牝": 1, "セ": 2 };

export function logPrizeVal(prize1, gradeOrd) {
  const p = prize1 != null && Number(prize1) > 0
    ? Number(prize1)
    : (GRADE_DEFAULT_PRIZE[Math.max(0, Math.min(8, Math.trunc(gradeOrd || 2)))] ?? 550.0);
  return Math.log1p(Math.max(100.0, p));
}

export const NEUTRAL_SNAP = {
  h: [
    0, 0, 0, 0, 0, 0, -0.55, -0.55, 0, 0, 0.5, 0.22, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
  ],
  tr: [null, 2, 1600, 0, 0, 0, 0, 0, 0, 0, null, null, 0],
  j: [0, 0, 0, 0, 0, 0, 0],
  t: [0, 0, 0, 0, 0],
  s: [0, 0, 0, 0, 0, 0, 0],
};

// Grouped feature index buckets for human-readable diverging logit factor bars (all 100/100 features)
const FACTOR_GROUPS = [
  { key: "horse", label: "馬の実績・Elo・スピード", idxs: [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 25, 26, 27, 28, 29, 30, 31, 32, 63, 64, 65, 66, 67, 68, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 94] },
  { key: "prior", label: "前走格・昇降級・格上限・巻き返し", idxs: [87, 88, 89, 90, 91, 92, 93, 98] },
  { key: "jockey", label: "騎手実力・距離/場相性・馬コンビ", idxs: [33, 34, 35, 36, 37, 38, 39, 69, 86, 95, 97] },
  { key: "trainer", label: "調教師・芝ダ適性・厩舎コンビ", idxs: [40, 41, 42, 43, 58, 96] },
  { key: "blood", label: "種牡馬・母父 血統適性", idxs: [44, 45, 46, 47, 48, 49, 50] },
  { key: "pace", label: "脚質・末脚・捲り・展開適性", idxs: [70, 71, 83, 84, 85] },
  { key: "gate", label: "枠順・コース傾向", idxs: [0, 1, 2, 3, 4, 5, 6, 7] },
  { key: "cond", label: "馬場・斤量比・性齢・馬体重", idxs: [8, 24, 51, 52, 53, 54, 55, 56, 57, 59, 60, 61, 62, 99] },
];

export function distBand(dist) {
  if (dist <= 1400) return 0;
  if (dist <= 1800) return 1;
  if (dist <= 2200) return 2;
  return 3;
}

function softmax(values) {
  let max = -Infinity;
  for (let i = 0; i < values.length; i++) {
    if (values[i] > max) max = values[i];
  }
  const exp = new Float64Array(values.length);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    const e = values[i] === -Infinity ? 0 : Math.exp(values[i] - max);
    exp[i] = e;
    sum += e;
  }
  const out = new Array(values.length);
  for (let i = 0; i < values.length; i++) out[i] = exp[i] / sum;
  return out;
}

export function evalTrees(trees, row, featureScale = null) {
  if (!trees || !trees.length) return 0;
  if (featureScale != null) {
    const quantized = new Float64Array(row.length);
    for (let i = 0; i < row.length; i++) {
      quantized[i] = Math.fround(Math.floor(row[i] * featureScale + 0.5) / featureScale);
    }
    row = quantized;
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

/**
 * Exact 92-feature matrix builder matching Python build_race_features().
 * raceCtx = [surf_code, dist, cond_code, grade_ord, gate_b0, gate_b1, gate_b2, style_b0, style_b1]
 * entries[i] = [umaban, waku, sex_code, age, wt, alw, blk, is_ritto, hw, hwd]
 * snaps[i] = { h[26], tr[10], j[6], t[4], s[7] }
 */
export function buildRaceFeatures(raceCtx, entries, snaps, liveWeight) {
  const n = entries.length;
  const surfCode = Math.trunc(raceCtx[0]);
  const dist = Number(raceCtx[1] || 1600);
  const condCode = Math.trunc(raceCtx[2]);
  const gradeOrd = Number(raceCtx[3]);
  const gb0 = Number(raceCtx[4]);
  const gb1 = Number(raceCtx[5]);
  const gb2 = Number(raceCtx[6]);
  const sb0 = Number(raceCtx[7]);
  const sb1 = Number(raceCtx[8]);
  const curLogPrize = raceCtx.length > 9 ? Number(raceCtx[9]) : logPrizeVal(null, gradeOrd);
  const isHcap = raceCtx.length > 10 ? Number(raceCtx[10]) : 0.0;

  const isDirt = surfCode === 1 ? 1.0 : 0.0;
  const isShortTurf = surfCode === 0 && dist <= 1400.0 ? 1.0 : 0.0;
  const trackHeavy = condCode >= 0 && condCode <= 3 ? COND_HEAVY[condCode] : 0.0;
  const logInvN = Math.log(1.0 / Math.max(1, n));

  const wts = new Array(n);
  const hTop3s = new Array(n);
  const hSpeeds = new Array(n);
  const hMargins = new Array(n);
  const hL3s = new Array(n);
  const jWins = new Array(n);
  const frontRates = new Array(n);
  const hElos = new Array(n);
  const hCSpeeds = new Array(n);
  const hPops = new Array(n);

  let sumWt = 0, sumHT3 = 0, sumSp = 0, sumMg = 0, sumL3 = 0, sumJw = 0, nFront = 0;
  let sumElo = 0, sumCSp = 0, sumPop = 0;
  for (let i = 0; i < n; i++) {
    const e = entries[i];
    const sn = snaps[i] || NEUTRAL_SNAP;
    const wt = e[4] != null ? Number(e[4]) : 56.0;
    wts[i] = wt;
    sumWt += wt;
    const ht3 = Number(sn.h[2]);
    const hsp = Number(sn.h[9]);
    const hmg = Number(sn.h[6]);
    const hl3 = Number(sn.h[8]);
    const jw = Number(sn.j[0]);
    const fr = Number(sn.h[11]);
    const elo = sn.h.length > 16 ? Number(sn.h[16]) : 0.0;
    const csp = sn.h.length > 19 ? Number(sn.h[19]) : 0.0;
    const pop = sn.tr.length > 7 ? Number(sn.tr[7]) : 0.0;
    hTop3s[i] = ht3; sumHT3 += ht3;
    hSpeeds[i] = hsp; sumSp += hsp;
    hMargins[i] = hmg; sumMg += hmg;
    hL3s[i] = hl3; sumL3 += hl3;
    jWins[i] = jw; sumJw += jw;
    frontRates[i] = fr; nFront += fr;
    hElos[i] = elo; sumElo += elo;
    hCSpeeds[i] = csp; sumCSp += csp;
    hPops[i] = pop; sumPop += pop;
  }

  const meanWt = sumWt / n;
  const meanHT3 = sumHT3 / n;
  const meanSp = sumSp / n;
  const meanMg = sumMg / n;
  const meanL3 = sumL3 / n;
  const meanJw = sumJw / n;
  const meanElo = sumElo / n;
  const meanCSp = sumCSp / n;
  const meanPop = sumPop / n;

  const orderIdx = Array.from({ length: n }, (_, k) => k).sort((a, b) => entries[a][0] - entries[b][0]);
  const gateRank = new Array(n);
  for (let pos = 0; pos < n; pos++) gateRank[orderIdx[pos]] = pos;

  const X = new Array(n);
  for (let i = 0; i < n; i++) {
    const e = entries[i];
    const sn = snaps[i] || NEUTRAL_SNAP;
    const h = sn.h;
    const tr = sn.tr;
    const j = sn.j;
    const t = sn.t;
    const s = sn.s;

    const gp = gateRank[i] / Math.max(1.0, n - 1.0);
    const waku = Math.trunc(e[1] || 0);
    const isInner = waku >= 1 && waku <= 2 ? 1.0 : 0.0;
    const isOuter = waku >= 7 ? 1.0 : 0.0;
    const cGb = gp < 0.34 ? gb0 : (gp < 0.67 ? gb1 : gb2);

    const starts = Number(h[0]);
    const isDebut = starts <= 0.0 ? 1.0 : 0.0;
    const days = tr[0];
    let daysLog = 0.0, isRento = 0.0, isLayoff = 0.0, isFresh = 0.0;
    if (days != null) {
      const dVal = Number(days);
      daysLog = (Math.log1p(Math.min(dVal, 365.0)) - 3.5) / 1.2;
      isRento = dVal <= 10.0 ? 1.0 : 0.0;
      isLayoff = dVal >= 90.0 ? 1.0 : 0.0;
      isFresh = dVal >= 14.0 && dVal <= 45.0 ? 1.0 : 0.0;
    }

    const ageVal = Number(e[3] || 4);
    const ageZ = (Math.min(ageVal, 9.0) - 3.5) / 1.5;

    const hw = e[8];
    const hwd = e[9];
    let hwZ = 0.0, hwDirt = 0.0, hwdVal = 0.0, hwdAbs = 0.0, burdenRatio = 0.0;
    if (liveWeight && hw != null && hw >= 340 && hw <= 640) {
      hwZ = (Number(hw) - 475.0) / 30.0;
      hwDirt = hwZ * isDirt;
      burdenRatio = ((wts[i] / Number(hw)) - 0.116) * 50.0;
      if (hwd != null) {
        const cHwd = Math.max(-24.0, Math.min(24.0, Number(hwd))) / 10.0;
        hwdVal = cHwd;
        hwdAbs = Math.abs(cHwd);
      }
    }

    let otherT3 = -Infinity;
    let otherSp = -Infinity;
    let otherElo = -Infinity;
    let otherPop = -Infinity;
    for (let k = 0; k < n; k++) {
      if (k === i) continue;
      if (hTop3s[k] > otherT3) otherT3 = hTop3s[k];
      if (hSpeeds[k] > otherSp) otherSp = hSpeeds[k];
      if (hElos[k] > otherElo) otherElo = hElos[k];
      if (hPops[k] > otherPop) otherPop = hPops[k];
    }
    if (n <= 1) {
      otherT3 = 0.0;
      otherSp = 0.0;
      otherElo = 0.0;
      otherPop = 0.0;
    }

    const runStyle = Number(h[10]);
    const frontRate = Number(h[11]);

    const elo = hElos[i];
    const oppElo = h.length > 17 ? Number(h[17]) : 0.0;
    const eloDelta = h.length > 18 ? Number(h[18]) : 0.0;
    const cspeed = hCSpeeds[i];
    const peakSp = h.length > 20 ? Number(h[20]) : 0.0;
    const lastCSp = h.length > 21 ? Number(h[21]) : 0.0;
    const midSp = h.length > 22 ? Number(h[22]) : 0.0;
    const stretchG = h.length > 23 ? Number(h[23]) : 0.0;
    const makuriG = h.length > 24 ? Number(h[24]) : 0.0;
    const pacePref = h.length > 25 ? Number(h[25]) : 0.0;
    const dirT3 = h.length > 26 ? Number(h[26]) : 0.0;
    const jPosB = j.length > 5 ? Number(j[5]) : 0.0;
    const jDistW = j.length > 6 ? Number(j[6]) : 0.0;
    const tSurfW = t.length > 4 ? Number(t[4]) : 0.0;
    const prevPop = hPops[i];
    const lastPop = tr.length > 8 ? Number(tr[8]) : 0.0;
    const bounceG = tr.length > 9 ? Number(tr[9]) : 0.0;
    const lastLPrize = tr.length > 10 ? tr[10] : null;
    const maxPT3 = tr.length > 11 ? tr[11] : null;
    const hjT3 = tr.length > 12 ? Number(tr[12]) : 0.0;

    const logPrizeDiff = lastLPrize != null ? Math.max(-2.5, Math.min(2.5, curLogPrize - Number(lastLPrize))) : 0.0;
    const maxPrizeGap = maxPT3 != null
      ? Math.max(-2.5, Math.min(2.5, Number(maxPT3) - curLogPrize))
      : (starts > 0.0 ? -0.5 : 0.0);

    const row = new Float64Array(N_FEATURES);
    row[0] = gp;
    row[1] = gp * gp;
    row[2] = isInner;
    row[3] = isOuter;
    row[4] = gp * isDirt;
    row[5] = gp * isShortTurf;
    row[6] = cGb;
    row[7] = logInvN;
    row[8] = trackHeavy;

    row[9] = Math.log1p(starts) / 3.0;
    row[10] = isDebut;
    row[11] = Number(h[1]);
    row[12] = Number(h[2]);
    row[13] = Number(h[3]);
    row[14] = Number(h[4]);
    row[15] = Number(h[5]);
    row[16] = Number(h[4]) - Number(h[3]);
    row[17] = Number(h[6]);
    row[18] = Number(h[7]);
    row[19] = Number(h[8]);
    row[20] = Number(h[9]);
    row[21] = Number(h[12]);
    row[22] = Number(h[13]);
    row[23] = Number(h[14]);
    row[24] = Number(h[15]) * trackHeavy;

    row[25] = daysLog;
    row[26] = isRento;
    row[27] = isLayoff;
    row[28] = isFresh;
    row[29] = (gradeOrd - Number(tr[1])) / 2.0;
    row[30] = (Number(tr[1]) - 2.0) / 3.0;
    row[31] = (dist - Number(tr[2])) / 400.0;
    row[32] = Number(tr[3]);
    row[33] = Number(tr[4]);

    row[34] = Number(j[0]);
    row[35] = Number(j[1]);
    row[36] = Number(j[2]);
    row[37] = Number(j[3]);
    row[38] = Number(j[4]);
    row[39] = starts > 0.0 ? Number(j[0]) - Number(tr[5]) : 0.0;
    row[40] = Number(t[0]);
    row[41] = Number(t[1]);
    row[42] = Number(t[2]);
    row[43] = Number(t[3]);

    row[44] = Number(s[0]);
    row[45] = Number(s[1]);
    row[46] = Number(s[2]);
    row[47] = Number(s[3]);
    row[48] = Number(s[4]) * trackHeavy;
    row[49] = Number(s[5]) * isDebut;
    row[50] = Number(s[6]);

    row[51] = Math.trunc(e[2]) === 1 ? 1.0 : 0.0;
    row[52] = Math.trunc(e[2]) === 2 ? 1.0 : 0.0;
    row[53] = ageZ;
    row[54] = ageZ * ageZ;
    row[55] = (wts[i] - meanWt) / 2.0;
    row[56] = Number(e[5] || 0) / 3.0;
    row[57] = Number(e[6] || 0);
    row[58] = Number(e[7] || 0);

    row[59] = hwZ;
    row[60] = hwDirt;
    row[61] = hwdVal;
    row[62] = hwdAbs;

    row[63] = hTop3s[i] - meanHT3;
    row[64] = hTop3s[i] - otherT3;
    row[65] = hSpeeds[i] - meanSp;
    row[66] = hSpeeds[i] - otherSp;
    row[67] = hMargins[i] - meanMg;
    row[68] = hL3s[i] - meanL3;
    row[69] = jWins[i] - meanJw;
    row[70] = frontRate * (nFront - 2.5);
    row[71] = (1.0 - runStyle) * sb0 + runStyle * sb1;
    row[72] = Number(tr[6]);

    // v2 [73..91]
    row[73] = elo;
    row[74] = elo - meanElo;
    row[75] = elo - otherElo;
    row[76] = oppElo;
    row[77] = eloDelta;

    row[78] = cspeed;
    row[79] = cspeed - meanCSp;
    row[80] = peakSp;
    row[81] = lastCSp - cspeed;
    row[82] = midSp;

    row[83] = stretchG;
    row[84] = makuriG;
    row[85] = pacePref * (nFront - 2.5);
    row[86] = jPosB;

    row[87] = prevPop;
    row[88] = lastPop;
    row[89] = bounceG;
    row[90] = prevPop - meanPop;
    row[91] = prevPop - otherPop;

    // v3 [92..99]
    row[92] = logPrizeDiff;
    row[93] = maxPrizeGap;
    row[94] = dirT3;
    row[95] = hjT3;
    row[96] = tSurfW;
    row[97] = jDistW;
    row[98] = isHcap * (elo - meanElo);
    row[99] = burdenRatio;

    X[i] = row;
  }
  return X;
}

function dot(row, w) {
  let s = 0;
  for (let i = 0; i < w.length; i++) s += row[i] * w[i];
  return s;
}

/**
 * Exact variable-N sequential top-3 conditional rank distribution matching scripts/jra/rank_jra.py.
 */
export function rankDistribution(winLogits, s2, s3, win, gatePct, runStyle, heads, includeTickets = true) {
  const n = win.length;
  const logw = new Float64Array(n);
  const d2 = new Float64Array(n);
  const d3 = new Float64Array(n);
  const nScale = (n - 14.0) / 4.0;
  for (let i = 0; i < n; i++) {
    logw[i] = Math.log(Math.max(1e-7, Math.min(1.0, win[i])));
    d2[i] = s2[i] - winLogits[i];
    d3[i] = s3[i] - s2[i];
  }

  const h2 = heads[0];
  const h3 = heads[1];
  const base2 = new Float64Array(n);
  const base3 = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    base2[i] = h2[0] * logw[i] + h2[1] * d2[i] + h2[2] * d3[i] + h2[3] * gatePct[i] + h2[4] * runStyle[i] + h2[5] * (nScale * logw[i]);
    base3[i] = h3[0] * logw[i] + h3[1] * d2[i] + h3[2] * d3[i] + h3[3] * gatePct[i] + h3[4] * runStyle[i] + h3[5] * (nScale * logw[i]);
  }

  const top2 = Float64Array.from(win);
  const top3 = Float64Array.from(win);
  const exacta = includeTickets ? [] : null;
  const quinellaMap = includeTickets ? new Map() : null;
  const trioMap = includeTickets ? new Map() : null;
  const trifecta = includeTickets ? [] : null;

  const sc2 = new Float64Array(n);
  const sc3 = new Float64Array(n);

  for (let i = 0; i < n; i++) {
    const wi = win[i];
    const gpi = gatePct[i];
    const rsi = runStyle[i];
    for (let j = 0; j < n; j++) {
      sc2[j] = j === i ? -Infinity : base2[j] + h2[6] * Math.abs(gatePct[j] - gpi) + h2[7] * Math.abs(runStyle[j] - rsi);
    }
    const p2 = softmax(sc2);

    for (let j = 0; j < n; j++) {
      if (j === i) continue;
      const pij = wi * p2[j];
      top2[j] += pij;
      top3[j] += pij;
      if (includeTickets) {
        exacta.push([i, j, pij]);
        const qKey = i < j ? ((i << 5) | j) : ((j << 5) | i);
        quinellaMap.set(qKey, (quinellaMap.get(qKey) || 0) + pij);
      }

      const gpj = gatePct[j];
      const rsj = runStyle[j];
      for (let k = 0; k < n; k++) {
        if (k === i || k === j) {
          sc3[k] = -Infinity;
        } else {
          sc3[k] = base3[k]
            + h3[6] * Math.abs(gatePct[k] - gpi)
            + h3[7] * Math.abs(runStyle[k] - rsi)
            + h3[8] * Math.abs(gatePct[k] - gpj)
            + h3[9] * Math.abs(runStyle[k] - rsj);
        }
      }
      const p3 = softmax(sc3);
      for (let k = 0; k < n; k++) {
        if (k === i || k === j) continue;
        const pijk = pij * p3[k];
        top3[k] += pijk;
        if (includeTickets) {
          trifecta.push([i, j, k, pijk]);
          let a = i, b = j, c = k;
          if (a > b) { const t = a; a = b; b = t; }
          if (b > c) { const t = b; b = c; c = t; }
          if (a > b) { const t = a; a = b; b = t; }
          const tKey = (((a << 5) | b) << 5) | c;
          trioMap.set(tKey, (trioMap.get(tKey) || 0) + pijk);
        }
      }
    }
  }

  if (!includeTickets) {
    return {
      win: Array.from(win),
      top2: Array.from(top2, v => Math.max(0, Math.min(1, v))),
      top3: Array.from(top3, v => Math.max(0, Math.min(1, v))),
      exacta: [],
      quinella: [],
      trio: [],
      trifecta: [],
    };
  }

  exacta.sort((a, b) => b[2] - a[2]);
  trifecta.sort((a, b) => b[3] - a[3]);
  const quinella = [];
  for (const [k, p] of quinellaMap) {
    quinella.push([k >> 5, k & 31, p]);
  }
  quinella.sort((a, b) => b[2] - a[2]);
  const trio = [];
  for (const [k, p] of trioMap) {
    trio.push([k >> 10, (k >> 5) & 31, k & 31, p]);
  }
  trio.sort((a, b) => b[3] - a[3]);

  return {
    win: Array.from(win),
    top2: Array.from(top2, v => Math.max(0, Math.min(1, v))),
    top3: Array.from(top3, v => Math.max(0, Math.min(1, v))),
    exacta,
    quinella,
    trio,
    trifecta,
  };
}

/**
 * Full race prediction (N = 2..18 horses).
 */
export function predictRace(model, raceCtx, entries, snaps, liveWeight = false, { includeTickets = true } = {}) {
  const n = entries.length;
  const hwCount = entries.filter(e => e[8] != null && e[8] >= 340 && e[8] <= 640).length;
  const allWeightsPresent = liveWeight && n > 0 && hwCount === n;
  const modeKey = allWeightsPresent ? "live" : "pre";
  const blk = model[modeKey];
  const X = buildRaceFeatures(raceCtx, entries, snaps, allWeightsPresent);
  const nFeat = blk.w.length;

  const rawLin = new Float64Array(n);
  const rawGbdt = new Float64Array(n);
  const winLogits = new Float64Array(n);
  const s2 = new Float64Array(n);
  const s3 = new Float64Array(n);
  const gatePct = new Float64Array(n);
  const runStyle = new Float64Array(n);

  let meanWL = 0, meanS2 = 0, meanS3 = 0;
  for (let i = 0; i < n; i++) {
    const row = X[i];
    const lin = dot(row, blk.w);
    const gb = evalTrees(blk.trees, row, blk.feature_scale ?? null);
    rawLin[i] = lin;
    rawGbdt[i] = gb;
    winLogits[i] = lin + gb;
    s2[i] = blk.b2 + dot(row, blk.w2);
    s3[i] = blk.b3 + dot(row, blk.w3);
    gatePct[i] = row[0];
    runStyle[i] = Number((snaps[i] || NEUTRAL_SNAP).h[10]);
    meanWL += winLogits[i];
    meanS2 += s2[i];
    meanS3 += s3[i];
  }
  meanWL /= n;
  meanS2 /= n;
  meanS3 /= n;
  for (let i = 0; i < n; i++) {
    winLogits[i] -= meanWL;
    s2[i] -= meanS2;
    s3[i] -= meanS3;
  }

  const win = softmax(winLogits);
  const dist = rankDistribution(winLogits, s2, s3, win, gatePct, runStyle, blk.rank_heads, includeTickets);

  // Per-horse grouped logit factor decomposition (relative to field mean!)
  const meanX = new Float64Array(nFeat);
  for (let i = 0; i < n; i++) {
    for (let f = 0; f < nFeat; f++) meanX[f] += X[i][f];
  }
  for (let f = 0; f < nFeat; f++) meanX[f] /= n;
  let meanGb = 0;
  for (let i = 0; i < n; i++) meanGb += rawGbdt[i];
  meanGb /= n;

  const factors = Array.from({ length: n }, (_, i) => {
    const list = [];
    for (const grp of FACTOR_GROUPS) {
      let val = 0;
      for (const fi of grp.idxs) {
        if (fi < nFeat) val += (X[i][fi] - meanX[fi]) * blk.w[fi];
      }
      list.push({ key: grp.key, label: grp.label, val });
    }
    if (blk.trees && blk.trees.length) {
      list.push({ key: "gbdt", label: "非線形補正（残差GBDT）", val: rawGbdt[i] - meanGb });
    }
    return list;
  });

  return {
    mode: modeKey,
    hwCount,
    hwTotal: n,
    engine: blk.engine,
    nTrees: blk.trees ? blk.trees.length : 0,
    winLogits: Array.from(winLogits),
    ...dist,
    factors,
  };
}

/**
 * View 1 Single-Entity Prediction: places the selected Jockey × Sire × Course × Waku × Conditions
 * into a calibrated standard field of N horses (N-1 league-average rivals) and runs the exact ML model.
 */
export function predictSingle(model, raceCtx, targetEntry, targetSnap, fieldSize = 16, liveWeight = false) {
  const n = Math.max(6, Math.min(18, Math.trunc(fieldSize)));
  const waku = Math.max(1, Math.min(8, Math.trunc(targetEntry[1] || 1)));
  const targetUma = Math.max(1, Math.min(n, Math.round(((waku - 0.5) / 8) * n)));
  const entries = [];
  const snaps = [];
  let targetIdx = 0;

  for (let u = 1; u <= n; u++) {
    const w = Math.min(8, 1 + Math.floor(((u - 1) * 8) / n));
    if (u === targetUma) {
      targetIdx = entries.length;
      const eCopy = targetEntry.slice();
      eCopy[0] = u;
      eCopy[1] = waku;
      entries.push(eCopy);
      snaps.push(targetSnap);
    } else {
      entries.push([u, w, 0, 4, 56.0, 0, 0, 0, liveWeight ? 475 : null, liveWeight ? 0 : null]);
      snaps.push(NEUTRAL_SNAP);
    }
  }

  const pred = predictRace(model, raceCtx, entries, snaps, liveWeight, { includeTickets: false });
  return {
    win: pred.win[targetIdx],
    top2: pred.top2[targetIdx],
    top3: pred.top3[targetIdx],
    baseWin: 1.0 / n,
    baseTop2: 2.0 / n,
    baseTop3: 3.0 / n,
    factors: pred.factors[targetIdx],
    mode: pred.mode,
    engine: pred.engine,
    nTrees: pred.nTrees,
  };
}
