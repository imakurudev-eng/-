import { publicRevision } from "./public-version.mjs?v=1";

const RAW_BASE = "https://raw.githubusercontent.com/imakurudev-eng/-/";
const SAFE_RACE_FILE_RE = /^odds\/[0-9A-Za-z_-]+\.json$/;
const CLOCK_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

const jstClockFmt = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

function formatJstClock(isoOrMs) {
  const t = typeof isoOrMs === "number" ? isoOrMs : Date.parse(isoOrMs);
  if (!Number.isFinite(t)) return "";
  return jstClockFmt.format(new Date(t));
}

function jstDateStr(ms = Date.now()) {
  return new Date(ms + 9 * 3600000).toISOString().slice(0, 10);
}

export function effectiveDeadlineClock(date, startTime, explicitDeadline = null) {
  if (!CLOCK_RE.test(startTime || "")) return CLOCK_RE.test(explicitDeadline || "") ? explicitDeadline : "";
  const stMs = Date.parse(`${date}T${startTime}:00+09:00`);
  if (!Number.isFinite(stMs)) return "";
  if (CLOCK_RE.test(explicitDeadline || "")) {
    const dlMs = Date.parse(`${date}T${explicitDeadline}:00+09:00`);
    if (Number.isFinite(dlMs)) return formatJstClock(Math.min(stMs, dlMs));
  }
  return formatJstClock(stMs - 60 * 1000);
}

// While the commit lookup is rate limited, the branch URL can return a copy that is minutes old.
export function isOlderFeed(current, next) {
  if (!current || !next) return false;
  if (current.date !== next.date) return next.date < current.date;
  const shown = Date.parse(current.updated_at);
  const incoming = Date.parse(next.updated_at);
  // A copy without a readable time never replaces one that has it.
  if (Number.isFinite(shown) !== Number.isFinite(incoming)) return Number.isFinite(shown);
  if (Number.isFinite(shown) && shown !== incoming) return incoming < shown;
  return Object.keys(next.races || {}).length < Object.keys(current.races || {}).length;
}

export async function fetchJraOddsIndex(request = fetch) {
  const rev = await publicRevision("jra-odds", request);
  const fetchFrom = async ref => {
    const res = await request(`${RAW_BASE}${ref}/odds.json`, {
      cache: ref === "jra-odds" ? "no-store" : "default",
      signal: AbortSignal.timeout(8000),
    });
    if (!res.ok) return null;
    const data = await res.json();
    if (!data || typeof data.date !== "string" || !data.races || typeof data.races !== "object" || Array.isArray(data.races)) {
      return null;
    }
    return data;
  };
  try {
    if (rev) {
      const pinned = await fetchFrom(rev);
      if (pinned) return { feed: pinned, revision: rev };
    }
  } catch {
    // Fall back to direct branch URL below.
  }
  try {
    const direct = await fetchFrom("jra-odds");
    return { feed: direct, revision: direct ? rev : null };
  } catch {
    return { feed: null, revision: null };
  }
}

export async function fetchJraRaceOdds(filePath, revision = null, request = fetch) {
  const clean = typeof filePath === "string" ? filePath.trim() : "";
  if (!SAFE_RACE_FILE_RE.test(clean)) return null;
  const fetchFrom = async ref => {
    const res = await request(`${RAW_BASE}${ref}/${clean}`, {
      cache: ref === "jra-odds" ? "no-store" : "default",
      signal: AbortSignal.timeout(8000),
    });
    if (!res.ok) return null;
    const data = await res.json();
    if (!data || typeof data.rid !== "string" || !Array.isArray(data.horses) || !Array.isArray(data.t)) {
      return null;
    }
    return data;
  };
  try {
    if (revision && /^[a-f0-9]{40}$/.test(revision)) {
      const pinned = await fetchFrom(revision);
      if (pinned) return pinned;
    }
  } catch {
    // Fall back to direct branch URL below.
  }
  try {
    return await fetchFrom("jra-odds");
  } catch {
    return null;
  }
}

/**
 * Decode and strictly validate per-race JRA T-3m 3連単 odds against the active racecard.
 * Never mixes odds across mismatched dates, race IDs, horse IDs, or horse number sets.
 */
export function decodeRaceAutoOdds(detail, activeRace) {
  if (!detail || !activeRace?.race) return null;
  const race = activeRace.race;
  if (detail.date !== activeRace.date || detail.rid !== race.rid) return null;
  if (!Array.isArray(detail.horses) || detail.horses.length < 3) return null;

  const horses = detail.horses;
  const n = horses.length;
  const expectedLen = n * (n - 1) * (n - 2);
  if (!Array.isArray(detail.t) || detail.t.length !== expectedLen) return null;

  const horseSet = new Set();
  for (const u of horses) {
    if (!Number.isInteger(u) || u < 1 || horseSet.has(u)) return null;
    horseSet.add(u);
  }

  const scratched = Array.isArray(detail.scratched)
    ? detail.scratched.filter(u => Number.isInteger(u) && u >= 1 && !horseSet.has(u))
    : [];
  const scratchedSet = new Set(scratched);

  const raceHorses = Array.isArray(race.horses) ? race.horses : [];
  if (raceHorses.length < 3) return null;
  const raceByU = new Map(raceHorses.map(h => [h.u, h]));

  // Every active horse in the odds payload must exist in the displayed racecard (with matching hid if present).
  const hasHids = Array.isArray(detail.hids) && detail.hids.length === n;
  for (let i = 0; i < n; i++) {
    const u = horses[i];
    const cardHorse = raceByU.get(u);
    if (!cardHorse) return null;
    if (hasHids && detail.hids[i] && cardHorse.hid && detail.hids[i] !== cardHorse.hid) {
      return null;
    }
  }

  // Every horse in the displayed racecard must be active in odds OR explicitly marked scratched.
  const lateScratched = [];
  for (const h of raceHorses) {
    if (horseSet.has(h.u)) continue;
    if (scratchedSet.has(h.u)) {
      lateScratched.push(h.u);
      continue;
    }
    return null;
  }

  const scale = Number.isFinite(detail.scale) && detail.scale > 0 ? detail.scale : 10;
  const map = new Map();
  let pos = 0;
  for (let i = 0; i < n; i++) {
    const a = horses[i];
    for (let j = 0; j < n; j++) {
      if (j === i) continue;
      const b = horses[j];
      for (let k = 0; k < n; k++) {
        if (k === i || k === j) continue;
        const raw = detail.t[pos++];
        if (Number.isInteger(raw) && raw >= scale) {
          map.set(`${a}-${b}-${horses[k]}`, raw / scale);
        }
      }
    }
  }
  if (map.size === 0) return null;

  return {
    map,
    wide: decodeWide(detail.wide, horses, scale),
    meta: {
      rid: detail.rid,
      date: detail.date,
      n,
      horses: horses.slice(),
      scratched,
      lateScratched,
      startTime: detail.start_time || race.time || "",
      deadline: detail.deadline || effectiveDeadlineClock(activeRace.date, detail.start_time || race.time, race.deadline),
      oddsUpdated: detail.odds_updated || null,
      fetchedAt: detail.fetched_at || null,
      leadSec: Number.isFinite(detail.lead_sec) ? detail.lead_sec : null,
      validCount: map.size,
      totalCount: expectedLen,
    },
  };
}

// Official ワイド odds: lowest and highest payout of each pair, in the order of `horses`. Null unless every pair is sound.
function decodeWide(wide, horses, scale) {
  const t = wide?.t;
  if (!Array.isArray(t) || t.length !== horses.length * (horses.length - 1)) return null;
  const map = new Map();
  let pos = 0;
  for (let i = 0; i < horses.length; i++) {
    for (let j = i + 1; j < horses.length; j++) {
      const low = t[pos++], high = t[pos++];
      if (low === 0 && high === 0) continue; // no votes yet
      if (!Number.isInteger(low) || !Number.isInteger(high) || low < scale || high < low) return null;
      map.set(horses[i] < horses[j] ? `${horses[i]}-${horses[j]}` : `${horses[j]}-${horses[i]}`, [low / scale, high / scale]);
    }
  }
  return map.size ? { map, oddsUpdated: wide.odds_updated || null } : null;
}

/**
 * Rank valid 3連単 combinations by EV = p * odds (manual odds override auto T-3m odds), or by p with `order: "prob"`.
 * Applies conditional renormalization ONLY when late-scratched horses remain in race.horses.
 */
export function rankTopEvTrifectas(
  horses,
  trifecta,
  { autoOdds = null, manualOdds = null, scratched = [], limit = 60, onlyPlusEv = false, order = "ev" } = {},
) {
  if (!Array.isArray(horses) || !Array.isArray(trifecta) || horses.length < 3 || trifecta.length === 0) {
    return { items: [], totalWithOdds: 0, plusCount: 0, hasAuto: false, hasManual: false, renormalized: false };
  }

  const scrSet = new Set(scratched || []);
  const activeScratched = horses.some(h => scrSet.has(h.u));

  // Filter valid surviving combinations and determine probability-descending order for probRank.
  const entries = [];
  let survivingMass = 0;
  let alreadySorted = true;
  let prevP = Infinity;
  for (let i = 0; i < trifecta.length; i++) {
    const row = trifecta[i];
    const h1 = horses[row[0]];
    const h2 = horses[row[1]];
    const h3 = horses[row[2]];
    const rawP = row[3];
    if (!h1 || !h2 || !h3 || !(rawP > 0)) continue;
    if (activeScratched && (scrSet.has(h1.u) || scrSet.has(h2.u) || scrSet.has(h3.u))) continue;
    if (rawP > prevP) alreadySorted = false;
    prevP = rawP;
    survivingMass += rawP;
    entries.push({ u1: h1.u, u2: h2.u, u3: h3.u, rawP });
  }
  if (entries.length === 0 || !(survivingMass > 0)) {
    return { items: [], totalWithOdds: 0, plusCount: 0, hasAuto: false, hasManual: false, renormalized: false };
  }
  if (!alreadySorted) {
    entries.sort((a, b) => (b.rawP - a.rawP) || (a.u1 - b.u1) || (a.u2 - b.u2) || (a.u3 - b.u3));
  }

  const renormalized = activeScratched && Math.abs(survivingMass - 1) > 1e-12;
  const probScale = renormalized ? (1 / survivingMass) : 1;

  const ranked = [];
  let hasAuto = false;
  let hasManual = false;
  for (let i = 0; i < entries.length; i++) {
    const e = entries[i];
    const code = `${e.u1}-${e.u2}-${e.u3}`;
    const man = manualOdds?.get(`3t:${code}`) ?? manualOdds?.get(code);
    const aut = autoOdds?.get(code);
    const useManual = typeof man === "number" && Number.isFinite(man) && man >= 1.0;
    const useAuto = !useManual && typeof aut === "number" && Number.isFinite(aut) && aut >= 1.0;
    if (!useManual && !useAuto) continue;
    const odds = useManual ? man : aut;
    const prob = e.rawP * probScale;
    if (useManual) hasManual = true;
    if (useAuto) hasAuto = true;
    ranked.push({
      u1: e.u1,
      u2: e.u2,
      u3: e.u3,
      code,
      prob,
      odds,
      ev: prob * odds,
      fairOdds: 1 / prob,
      probRank: i + 1,
      source: useManual ? "manual" : "auto",
    });
  }

  // The entries are in the order of probability already.
  if (order !== "prob") {
    ranked.sort(
      (a, b) => (b.ev - a.ev) || (b.prob - a.prob) || (a.u1 - b.u1) || (a.u2 - b.u2) || (a.u3 - b.u3),
    );
  }

  let plusCount = 0;
  for (let i = 0; i < ranked.length; i++) {
    if (ranked[i].ev >= 1.0) plusCount++;
  }

  const filtered = onlyPlusEv ? ranked.filter(x => x.ev >= 1.0) : ranked;
  const capped = Math.max(0, Math.trunc(limit));
  return {
    items: filtered.slice(0, capped),
    totalWithOdds: ranked.length,
    plusCount,
    hasAuto,
    hasManual,
    renormalized,
  };
}

/**
 * Rank ワイド pairs by EV. With the official odds the EV uses the lowest payout. Without them the odds are estimated
 * from the official 3連単 odds: payout rate / share of the pool on the orders that hold both horses.
 */
export const WIDE_PAYOUT_RATE = 0.775;
export const WIDE_MIN_PROB = 0.02;

export function rankWideEv(
  horses,
  trifecta,
  { autoOdds = null, wideOdds = null, scratched = [], limit = 60, onlyPlusEv = false, minProb = WIDE_MIN_PROB } = {},
) {
  const none = { items: [], totalWithOdds: 0, plusCount: 0 };
  if (!Array.isArray(horses) || !Array.isArray(trifecta) || !(wideOdds?.size || autoOdds?.size)) return none;
  const out = new Set(scratched || []);
  const pairs = new Map();
  let modelMass = 0;
  let marketMass = 0;
  let orders = 0;
  let quoted = 0;
  for (const [i, j, k, p] of trifecta) {
    const u = [horses[i]?.u, horses[j]?.u, horses[k]?.u];
    if (u.some(x => x == null || out.has(x)) || !(p > 0)) continue;
    const odds = autoOdds?.get(u.join("-"));
    const share = odds >= 1 ? 1 / odds : 0;
    orders++;
    if (share) quoted++;
    modelMass += p;
    marketMass += share;
    u.sort((a, b) => a - b);
    for (const [a, b] of [[u[0], u[1]], [u[0], u[2]], [u[1], u[2]]]) {
      const code = `${a}-${b}`;
      let row = pairs.get(code);
      if (!row) pairs.set(code, row = { u1: a, u2: b, code, model: 0, market: 0 });
      row.model += p;
      row.market += share;
    }
  }
  // With many orders unquoted the shares would be wrong.
  if (!(modelMass > 0) || !wideOdds?.size && (!(marketMass > 0) || quoted < orders * 0.9)) return none;
  const ranked = [...pairs.values()].filter(r => wideOdds?.size ? wideOdds.has(r.code) : r.market > 0).map(r => {
    const prob = r.model / modelMass;
    const [odds, oddsMax] = wideOdds?.get(r.code) ?? [Math.max(1, WIDE_PAYOUT_RATE * marketMass / r.market), null];
    return { u1: r.u1, u2: r.u2, code: r.code, prob, odds, oddsMax, ev: prob * odds, fairOdds: 1 / prob };
  }).sort((a, b) => (b.prob - a.prob) || (a.u1 - b.u1) || (a.u2 - b.u2));
  ranked.forEach((r, i) => { r.probRank = i + 1; });
  const kept = ranked.filter(r => r.prob >= minProb)
    .sort((a, b) => (b.ev - a.ev) || (b.prob - a.prob) || (a.u1 - b.u1) || (a.u2 - b.u2));
  const plus = kept.filter(r => r.ev >= 1);
  return {
    items: (onlyPlusEv ? plus : kept).slice(0, Math.max(0, Math.trunc(limit))),
    totalWithOdds: kept.length,
    plusCount: plus.length,
  };
}

/**
 * Expand a JRA formation block (A - B - C) under official JRA duplicate-horse exclusion rules.
 */
export function expandFormationBlock(first, second, third) {
  const out = [];
  for (const a of first) {
    for (const b of second) {
      if (b === a) continue;
      for (const c of third) {
        if (c === a || c === b) continue;
        out.push([a, b, c]);
      }
    }
  }
  return out;
}

function countExpanded(first, second, third) {
  let count = 0;
  for (const a of first) {
    for (const b of second) {
      if (b === a) continue;
      for (const c of third) {
        if (c === a || c === b) continue;
        count++;
      }
    }
  }
  return count;
}

function popcountBigInt(mask) {
  let x = mask;
  let c = 0;
  while (x > 0n) {
    x &= x - 1n;
    c++;
  }
  return c;
}

function sortedUnion(arr1, arr2) {
  const s = new Set(arr1);
  for (const x of arr2) s.add(x);
  return Array.from(s).sort((a, b) => a - b);
}

function arraysEqual(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function trimFormationSets(first, second, third) {
  const usedA = new Set();
  const usedB = new Set();
  const usedC = new Set();
  let count = 0;
  for (const a of first) {
    for (const b of second) {
      if (b === a) continue;
      for (const c of third) {
        if (c === a || c === b) continue;
        usedA.add(a);
        usedB.add(b);
        usedC.add(c);
        count++;
      }
    }
  }
  return {
    A: Array.from(usedA).sort((x, y) => x - y),
    B: Array.from(usedB).sort((x, y) => x - y),
    C: Array.from(usedC).sort((x, y) => x - y),
    count,
  };
}

/**
 * Stage 1: For a fixed 1st-place horse `a`, find the exact minimum number of lossless
 * formation blocks ({a}, B, C) via König's theorem on the bipartite set-candidate graph.
 *
 * Every 2nd-place horse `b` has two candidate 3rd-place masks: C0 = mask(C(a,b)) and
 * C1 = C0 | (1 << b), which always have opposite popcount parity (bipartite!).
 */
function compressFixedFirst(a, byB) {
  const leftNodes = [];
  const rightNodes = [];
  const leftIdx = new Map();
  const rightIdx = new Map();

  const getLeft = mask => {
    let idx = leftIdx.get(mask);
    if (idx === undefined) {
      idx = leftNodes.length;
      leftIdx.set(mask, idx);
      leftNodes.push(mask);
    }
    return idx;
  };
  const getRight = mask => {
    let idx = rightIdx.get(mask);
    if (idx === undefined) {
      idx = rightNodes.length;
      rightIdx.set(mask, idx);
      rightNodes.push(mask);
    }
    return idx;
  };

  const bList = Array.from(byB.keys()).sort((x, y) => x - y);
  const edges = [];
  const adjL = [];

  for (const b of bList) {
    const cSet = byB.get(b);
    let m0 = 0n;
    for (const c of cSet) m0 |= 1n << BigInt(c);
    const m1 = m0 | (1n << BigInt(b));
    const pop0 = popcountBigInt(m0);
    let l, r, m0Side;
    if (pop0 % 2 === 0) {
      l = getLeft(m0);
      r = getRight(m1);
      m0Side = "L";
    } else {
      l = getLeft(m1);
      r = getRight(m0);
      m0Side = "R";
    }
    while (adjL.length <= l) adjL.push([]);
    adjL[l].push(r);
    edges.push({ b, l, r, m0, m1, m0Side });
  }

  // Maximum bipartite matching via augmenting paths (at most 17 edges per 1st-place horse).
  const nL = leftNodes.length;
  const nR = rightNodes.length;
  const matchL = new Int32Array(nL).fill(-1);
  const matchR = new Int32Array(nR).fill(-1);

  const dfs = (u, seenR) => {
    for (const v of adjL[u]) {
      if (seenR[v]) continue;
      seenR[v] = 1;
      if (matchR[v] === -1 || dfs(matchR[v], seenR)) {
        matchL[u] = v;
        matchR[v] = u;
        return true;
      }
    }
    return false;
  };
  for (let u = 0; u < nL; u++) {
    dfs(u, new Uint8Array(nR));
  }

  // König's theorem: alternating reachability from unmatched L vertices.
  const visL = new Uint8Array(nL);
  const visR = new Uint8Array(nR);
  const stack = [];
  for (let u = 0; u < nL; u++) {
    if (matchL[u] === -1) {
      visL[u] = 1;
      stack.push(u);
    }
  }
  while (stack.length > 0) {
    const u = stack.pop();
    for (const v of adjL[u]) {
      if (matchL[u] !== v && !visR[v]) {
        visR[v] = 1;
        if (matchR[v] !== -1 && !visL[matchR[v]]) {
          visL[matchR[v]] = 1;
          stack.push(matchR[v]);
        }
      }
    }
  }

  // Minimum vertex cover K = (L \ visL) ∪ (R ∩ visR).
  const inCoverL = new Uint8Array(nL);
  const inCoverR = new Uint8Array(nR);
  for (let u = 0; u < nL; u++) if (!visL[u]) inCoverL[u] = 1;
  for (let v = 0; v < nR; v++) if (visR[v]) inCoverR[v] = 1;

  // Degree inside cover for clean tie-breaking when both endpoints of an edge are in K.
  const degL = new Int32Array(nL);
  const degR = new Int32Array(nR);
  for (const e of edges) {
    if (inCoverL[e.l]) degL[e.l]++;
    if (inCoverR[e.r]) degR[e.r]++;
  }

  const buckets = new Map(); // coverKey -> { B: [], C: Set }
  for (const e of edges) {
    const lIn = inCoverL[e.l] === 1;
    const rIn = inCoverR[e.r] === 1;
    let key;
    if (lIn && !rIn) {
      key = `L:${e.l}`;
    } else if (rIn && !lIn) {
      key = `R:${e.r}`;
    } else if (degL[e.l] !== degR[e.r]) {
      key = degL[e.l] > degR[e.r] ? `L:${e.l}` : `R:${e.r}`;
    } else {
      // Prefer m0 (avoids unnecessary self-exclusion when degrees tie).
      key = e.m0Side === "L" ? `L:${e.l}` : `R:${e.r}`;
    }
    let bucket = buckets.get(key);
    if (!bucket) {
      bucket = { B: [], C: new Set() };
      buckets.set(key, bucket);
    }
    bucket.B.push(e.b);
    for (const c of byB.get(e.b)) bucket.C.add(c);
  }

  const blocks = [];
  for (const bucket of buckets.values()) {
    const B = bucket.B.sort((x, y) => x - y);
    const C = Array.from(bucket.C).sort((x, y) => x - y);
    blocks.push(trimFormationSets([a], B, C));
  }
  return blocks;
}

/**
 * Lossless exact formation compressor for a selected set of 3連単 tickets.
 *
 * Guarantees:
 * - Disjointness: expand(block_i) ∩ expand(block_j) = ∅ for all i ≠ j
 * - Exactness:    ⋃ expand(block_i) = S (zero omissions, zero surplus)
 *
 * With `order: "prob"` the likeliest block and ticket come first, otherwise those with the highest EV.
 */
export function buildExactFormations(items, { order = "ev" } = {}) {
  if (!Array.isArray(items) || items.length === 0) return [];

  // Deduplicate defensively and index by canonical "a-b-c" key.
  const ticketByKey = new Map();
  const byFirst = new Map(); // a -> Map<b, Set<c>>
  for (const item of items) {
    const u1 = Number(item.u1);
    const u2 = Number(item.u2);
    const u3 = Number(item.u3);
    if (!Number.isInteger(u1) || !Number.isInteger(u2) || !Number.isInteger(u3)) continue;
    if (u1 === u2 || u2 === u3 || u1 === u3) continue;
    const key = `${u1}-${u2}-${u3}`;
    if (ticketByKey.has(key)) continue;
    ticketByKey.set(key, item);
    let byB = byFirst.get(u1);
    if (!byB) {
      byB = new Map();
      byFirst.set(u1, byB);
    }
    let cSet = byB.get(u2);
    if (!cSet) {
      cSet = new Set();
      byB.set(u2, cSet);
    }
    cSet.add(u3);
  }
  if (ticketByKey.size === 0) return [];

  // Stage 1: Optimal exact merge within each fixed 1st-place horse.
  let blocks = [];
  const firstHorses = Array.from(byFirst.keys()).sort((x, y) => x - y);
  for (const a of firstHorses) {
    blocks.push(...compressFixedFirst(a, byFirst.get(a)));
  }

  // Stage 2: Exact lossless merge across distinct 1st-place sets (A1 ∩ A2 = ∅).
  while (blocks.length > 1) {
    let best = null;
    for (let i = 0; i < blocks.length; i++) {
      const b1 = blocks[i];
      const setA1 = new Set(b1.A);
      for (let j = i + 1; j < blocks.length; j++) {
        const b2 = blocks[j];
        if (b2.A.some(a => setA1.has(a))) continue;
        const Au = sortedUnion(b1.A, b2.A);
        const Bu = sortedUnion(b1.B, b2.B);
        const Cu = sortedUnion(b1.C, b2.C);
        const target = b1.count + b2.count;
        if (countExpanded(Au, Bu, Cu) !== target) continue;

        const sameB = arraysEqual(b1.B, b2.B);
        const sameC = arraysEqual(b1.C, b2.C);
        const score = (sameB && sameC ? 10000 : sameC ? 2000 : sameB ? 1000 : 0) + target * 10 - (Bu.length + Cu.length);
        if (!best || score > best.score) {
          best = { i, j, score, merged: trimFormationSets(Au, Bu, Cu) };
        }
      }
    }
    if (!best) break;
    blocks[best.i] = best.merged;
    blocks.splice(best.j, 1);
  }

  // Enrich each block with stats, canonical JRA labels, and verify exact lossless invariant.
  const covered = new Set();
  const byProb = order === "prob";
  const enriched = blocks.map(blk => {
    const triples = expandFormationBlock(blk.A, blk.B, blk.C);
    const tickets = [];
    let maxEv = -Infinity;
    let sumEv = 0;
    let totalProb = 0;
    let minOdds = Infinity;
    let maxOdds = -Infinity;

    for (const [a, b, c] of triples) {
      const key = `${a}-${b}-${c}`;
      const ticket = ticketByKey.get(key);
      if (!ticket || covered.has(key)) {
        throw new Error(`Exact formation invariant violated on ${key}`);
      }
      covered.add(key);
      tickets.push(ticket);
      if (ticket.ev > maxEv) maxEv = ticket.ev;
      sumEv += ticket.ev;
      totalProb += ticket.prob;
      if (ticket.odds < minOdds) minOdds = ticket.odds;
      if (ticket.odds > maxOdds) maxOdds = ticket.odds;
    }

    tickets.sort(
      (x, y) => (byProb ? 0 : y.ev - x.ev) || (y.prob - x.prob) || (x.u1 - y.u1) || (x.u2 - y.u2) || (x.u3 - y.u3),
    );
    const count = tickets.length;
    const compact = `${blk.A.join(".")}-${blk.B.join(".")}-${blk.C.join(".")}`;
    const display = `${blk.A.join(".")} - ${blk.B.join(".")} - ${blk.C.join(".")}`;
    return {
      first: blk.A,
      second: blk.B,
      third: blk.C,
      count,
      display,
      compact,
      copyLine: `${compact} (${count}点)`,
      maxEv,
      avgEv: sumEv / count,
      totalProb,
      minOdds,
      maxOdds,
      tickets,
    };
  });

  if (covered.size !== ticketByKey.size) {
    throw new Error(`Exact formation coverage mismatch: ${covered.size} !== ${ticketByKey.size}`);
  }

  enriched.sort(
    (a, b) =>
      (byProb ? b.totalProb - a.totalProb : 0)
      || (b.maxEv - a.maxEv)
      || (b.avgEv - a.avgEv)
      || (b.totalProb - a.totalProb)
      || (a.first[0] - b.first[0])
      || a.display.localeCompare(b.display),
  );
  return enriched;
}

export function formatFormationCopyMemo(blocks, { title = "", totalTickets = 0 } = {}) {
  if (!Array.isArray(blocks) || blocks.length === 0) return "";
  const lines = [];
  if (title) {
    lines.push(`${title}（計${totalTickets || blocks.reduce((s, b) => s + b.count, 0)}点 / ${blocks.length}組）`);
  }
  for (const b of blocks) {
    lines.push(b.copyLine);
  }
  return lines.join("\n");
}

/**
 * Aggregate exact theoretical ワイド probabilities for every surviving unordered pair
 * from a race's 3連単 distribution, applying conditional renormalization on late scratches.
 */
export function computeWideProbs(horses, trifecta, { scratched = [] } = {}) {
  if (!Array.isArray(horses) || !Array.isArray(trifecta) || horses.length < 3 || trifecta.length === 0) {
    return { rows: [], renormalized: false };
  }
  const scrSet = new Set(scratched || []);
  const activeScratched = horses.some(h => scrSet.has(h.u));
  const pairs = new Map();
  let survivingMass = 0;

  for (let t = 0; t < trifecta.length; t++) {
    const [i, j, k, p] = trifecta[t];
    const hi = horses[i], hj = horses[j], hk = horses[k];
    if (!hi || !hj || !hk || !(p > 0)) continue;
    if (activeScratched && (scrSet.has(hi.u) || scrSet.has(hj.u) || scrSet.has(hk.u))) continue;
    survivingMass += p;
    const trio = [i, j, k];
    for (let x = 0; x < 3; x++) {
      for (let y = x + 1; y < 3; y++) {
        let a = trio[x], b = trio[y];
        if (horses[a].u > horses[b].u) { const tmp = a; a = b; b = tmp; }
        const key = (a << 5) | b;
        pairs.set(key, (pairs.get(key) || 0) + p);
      }
    }
  }
  if (!(survivingMass > 0) || pairs.size === 0) {
    return { rows: [], renormalized: false };
  }
  const renormalized = activeScratched && Math.abs(survivingMass - 1) > 1e-12;
  const scale = renormalized ? (1 / survivingMass) : 1;
  const rows = [];
  for (const [key, sumP] of pairs) {
    rows.push([key >> 5, key & 31, Math.min(1, sumP * scale)]);
  }
  rows.sort((a, b) => (b[2] - a[2]) || (horses[a[0]].u - horses[b[0]].u) || (horses[a[1]].u - horses[b[1]].u));
  return { rows, renormalized };
}

/**
 * Allocate a JRA 100-yen-unit budget across quoted tickets using equal-stake or discrete min-max dutching.
 */
export function allocateStake(items, budget, { mode = "dutch", unit = 100, exclusive = true } = {}) {
  const step = Math.max(100, Math.trunc(unit) || 100);
  const cleanBudget = Number.isFinite(budget)
    ? Math.min(1000000, Math.max(0, Math.floor(budget / step) * step))
    : 0;
  const valid = Array.isArray(items)
    ? items.filter(it => it && Number.isFinite(it.odds) && it.odds >= 1.0 && Number.isFinite(it.prob) && it.prob > 0)
    : [];
  const totalUnits = Math.floor(cleanBudget / step);
  const resolvedMode = mode === "equal" ? "equal" : "dutch";

  if (valid.length === 0 || totalUnits <= 0) {
    return {
      mode: resolvedMode,
      budget: cleanBudget,
      totalStake: 0,
      unallocated: cleanBudget,
      selectedCount: 0,
      skippedCount: valid.length,
      syntheticOdds: null,
      hitProb: exclusive ? 0 : null,
      expectedReturn: 0,
      expectedRoi: 0,
      minPayout: 0,
      maxPayout: 0,
      allocations: [],
    };
  }

  const affordable = Math.min(valid.length, totalUnits);
  const active = valid.slice(0, affordable);
  const skippedCount = valid.length - affordable;
  const units = new Int32Array(affordable);

  if (resolvedMode === "equal") {
    units.fill(Math.max(1, Math.floor(totalUnits / affordable)));
  } else {
    let invSum = 0;
    for (let i = 0; i < affordable; i++) invSum += 1 / active[i].odds;
    let used = 0;
    for (let i = 0; i < affordable; i++) {
      const u = Math.max(1, Math.floor((totalUnits * (1 / active[i].odds)) / invSum));
      units[i] = u;
      used += u;
    }
    while (used > totalUnits) {
      let best = -1;
      let maxPay = -Infinity;
      for (let i = 0; i < affordable; i++) {
        if (units[i] <= 1) continue;
        const pay = units[i] * active[i].odds;
        if (pay > maxPay) {
          maxPay = pay;
          best = i;
        }
      }
      if (best < 0) break;
      units[best]--;
      used--;
    }
    while (used < totalUnits) {
      let best = 0;
      let minPay = Infinity;
      for (let i = 0; i < affordable; i++) {
        const pay = units[i] * active[i].odds;
        if (
          pay < minPay - 1e-9
          || (Math.abs(pay - minPay) <= 1e-9
            && ((active[i].ev ?? active[i].prob * active[i].odds) > (active[best].ev ?? active[best].prob * active[best].odds)))
        ) {
          minPay = pay;
          best = i;
        }
      }
      units[best]++;
      used++;
    }
  }

  let totalStake = 0;
  let invSum = 0;
  let probSum = 0;
  let expectedReturn = 0;
  let minPayout = Infinity;
  let maxPayout = -Infinity;
  const allocations = active.map((it, i) => {
    const stake = units[i] * step;
    const payout = Math.round(stake * it.odds);
    const ev = Number.isFinite(it.ev) ? it.ev : it.prob * it.odds;
    totalStake += stake;
    invSum += 1 / it.odds;
    probSum += it.prob;
    expectedReturn += it.prob * stake * it.odds;
    if (payout < minPayout) minPayout = payout;
    if (payout > maxPayout) maxPayout = payout;
    return {
      code: it.code,
      prob: it.prob,
      odds: it.odds,
      oddsMax: it.oddsMax ?? null,
      ev,
      stake,
      payout,
    };
  });

  return {
    mode: resolvedMode,
    budget: cleanBudget,
    totalStake,
    unallocated: Math.max(0, cleanBudget - totalStake),
    selectedCount: allocations.length,
    skippedCount,
    // Several wide tickets can hit in one race, so they have no single combined payout.
    syntheticOdds: exclusive && invSum > 0 ? (1 / invSum) : null,
    hitProb: exclusive ? Math.min(1, probSum) : null,
    expectedReturn,
    expectedRoi: totalStake > 0 ? expectedReturn / totalStake : 0,
    minPayout: Number.isFinite(minPayout) ? minPayout : 0,
    maxPayout: Number.isFinite(maxPayout) ? maxPayout : 0,
    allocations,
  };
}

export function formatAllocationCopyMemo(alloc, { title = "", wide = false } = {}) {
  if (!alloc || !Array.isArray(alloc.allocations) || alloc.allocations.length === 0) return "";
  const modeLbl = alloc.mode === "equal" ? "均等買い" : "払戻均等";
  const synTxt = alloc.syntheticOdds != null ? ` / 合成${alloc.syntheticOdds.toFixed(2)}倍` : "";
  const lines = [];
  if (title) {
    lines.push(`${title}（${modeLbl} 計${alloc.totalStake.toLocaleString("ja-JP")}円 / ${alloc.selectedCount}点${synTxt}）`);
  }
  for (const a of alloc.allocations) {
    const oddsTxt = wide && a.oddsMax > a.odds
      ? `${a.odds.toFixed(1)}〜${a.oddsMax.toFixed(1)}倍`
      : `${a.odds.toFixed(1)}倍`;
    lines.push(`${a.code}  ${a.stake.toLocaleString("ja-JP")}円（${oddsTxt} → 払戻${wide ? "下限" : "約"}${a.payout.toLocaleString("ja-JP")}円）`);
  }
  return lines.join("\n");
}

export function jraOddsScheduleInfo(activeRace, indexRow, detailMeta, nowMs = Date.now()) {
  if (!activeRace?.race || activeRace.isPreset) {
    return {
      state: "manual",
      badge: "手入力",
      message: "過去プリセット表示中です。下の3連単欄に実オッズを手入力すると期待値フォーメーションを算出します。",
      nextPollMs: null,
    };
  }
  const race = activeRace.race;
  const startClock = detailMeta?.startTime || indexRow?.start_time || race.time || "";
  const dlClock = detailMeta?.deadline || indexRow?.deadline || effectiveDeadlineClock(activeRace.date, startClock, race.deadline);

  if (detailMeta) {
    const fetchedClock = formatJstClock(detailMeta.fetchedAt);
    const bits = [];
    if (fetchedClock) bits.push(`${fetchedClock} JST取得`);
    if (detailMeta.oddsUpdated) bits.push(`公式 ${detailMeta.oddsUpdated}現在`);
    if (dlClock) bits.push(`締切予定 ${dlClock}${startClock && startClock !== dlClock ? `（${startClock}発走）` : ""}`);
    bits.push(`${detailMeta.validCount.toLocaleString()}/${detailMeta.totalCount.toLocaleString()}通り`);
    if (detailMeta.lateScratched?.length) {
      bits.push(`直前取消 ${detailMeta.lateScratched.join("・")}番除外済`);
    }
    return {
      state: "captured",
      badge: fetchedClock ? `取得済 ${fetchedClock}（締切4分前）` : "取得済（締切4分前）",
      message: bits.join(" · "),
      nextPollMs: null,
    };
  }

  const todayJst = jstDateStr(nowMs);
  // The index lists this race, so a missing detail file is a failed download and not a missing record.
  const unread = indexRow?.file ? "締切4分前オッズの記録はありますが、まだ読み込めていません。「オッズ更新」で再取得できます。" : null;
  if (race.result) {
    return {
      state: "closed",
      badge: "発売締切済",
      message: unread ?? "このレースは発売締切済・確定済です（締切4分前オッズ記録なし）。",
      nextPollMs: null,
    };
  }
  if (activeRace.date !== todayJst || !CLOCK_RE.test(dlClock)) {
    const upcomingDay = activeRace.date > todayJst;
    return {
      state: upcomingDay ? "upcoming" : "closed",
      badge: upcomingDay ? "開催日4分前に自動取得" : "発売締切済",
      message: upcomingDay
        ? `${activeRace.date} の発売締切約4分前に公式3連単オッズを自動取得します。`
        : unread ?? "このレースの締切4分前オッズ記録はありません（手入力オッズで期待値フォーメーションを算出できます）。",
      nextPollMs: null,
    };
  }

  const dlMs = Date.parse(`${activeRace.date}T${dlClock}:00+09:00`);
  const leadSec = (dlMs - nowMs) / 1000;
  const targetClock = formatJstClock(dlMs - 240 * 1000);
  // The racecard on display still shows the former time.
  const label = indexRow && !indexRow.file ? "変更後の締切予定" : "締切予定";

  if (leadSec > 235) {
    // The collector commit lands on jra-odds a few seconds after T-4m.
    const nextPollMs = Math.max(5000, Math.min(dlMs - 235 * 1000 - nowMs, 3600 * 1000));
    return {
      state: "upcoming",
      badge: "締切4分前に自動取得",
      message: `${label} ${dlClock}${startClock && startClock !== dlClock ? `（${startClock}発走）` : ""} の約4分前（${targetClock}頃）に自動取得します。`,
      nextPollMs,
    };
  }
  if (leadSec >= -90) {
    return {
      state: "imminent",
      badge: "4分前オッズ取得中",
      message: `${label} ${dlClock} の約4分前（${targetClock}頃）オッズを取得・反映待ちです。自動で再確認します。`,
      // Each check costs one of the 60 GitHub API calls an hour. Slow down once the usual arrival has passed.
      nextPollMs: leadSec >= 180 ? 20000 : 45000,
    };
  }
  return {
    state: "closed",
    badge: "発売締切済",
    message: unread ?? "このレースは発売締切済です（締切4分前オッズ記録なし。手入力オッズで算出できます）。",
    nextPollMs: null,
  };
}
