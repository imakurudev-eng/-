import { mergeResults, previousResults } from "./live-results.mjs?v=1";
import { publicRevision } from "./public-version.mjs?v=1";
import { quotedTickets } from "./ticket-index.mjs?v=20261219-3";
import {
  allocateStake,
  buildExactFormations,
  computeWideProbs,
  decodeRaceAutoOdds,
  fetchJraOddsIndex,
  fetchJraRaceOdds,
  formatAllocationCopyMemo,
  formatFormationCopyMemo,
  isOlderFeed,
  jraOddsScheduleInfo,
  rankTopEvTrifectas,
  rankWideEv,
} from "./live-odds.mjs?v=20261229-1";
import {
  cardWeights, effectiveWeight, refreshMessage, jstDate, keepConfirmedWeights, officialCount, raceStart, updateWeights,
} from "./live-weights.mjs?v=20261227-2";
import { blendWin, marketForecast, marketOdds } from "./market-blend.mjs?v=20261227-2";
import { nextPlaceLook, placeBets, placeTotal } from "./place-bets.mjs?v=20261229-1";
import {
  COND_CODE,
  GRADE_ORD,
  NEUTRAL_SNAP,
  SEX_CODE,
  SURF_CODE,
  distBand,
  logPrizeVal,
  predictRace,
  predictSingle,
} from "./race-model.mjs?v=20261221-1";

const JYO_NAMES = {
  "01": "札幌", "02": "函館", "03": "福島", "04": "新潟", "05": "東京",
  "06": "中山", "07": "中京", "08": "京都", "09": "阪神", "10": "小倉",
};
const WAKU_LABELS = ["", "1白", "2黒", "3赤", "4青", "5黄", "6緑", "7橙", "8桃"];
const DIST_BAND_NAMES = ["短距離(〜1400m)", "マイル(1500〜1800m)", "中距離(1900〜2200m)", "長距離(2300m〜)"];
const STYLE_NAMES = ["逃げ", "先行", "差し", "追込"];

let DATA = null;
let MODEL = null;
let EVALUATION = null;
let EVAL_HISTORY = null;
let TODAY = null;
let TODAY_RUNS = null;
let todayLoaded = false;
let pendingToday;

function horseRuns(rid, h) {
  return (rid && TODAY_RUNS?.races?.[rid]?.[String(h.u)]) ?? h.runs ?? null;
}

function requestToday() {
  pendingToday ??= Promise.all([
    fetchJsonPayload("today_races"),
    fetchJsonPayload("today_runs"),
  ]).then(([today, todayRuns]) => ({ today, todayRuns }));
  return pendingToday;
}

function ensureToday() {
  if (todayLoaded) return;
  requestToday().then(({ today, todayRuns }) => {
    pendingToday = null;
    if (todayLoaded) return; // A manual refresh may have completed first.
    TODAY = today;
    TODAY_RUNS = todayRuns;
    todayLoaded = true;
    initTodayRaceSelector();
    renderPlaceBoard();
    if (appState.view === "race") flushView("race");
  });
}

let lastJraSim = null;
const viewDirty = { predict: true, race: true, courses: true, analytics: true };

function debounce(fn, wait = 120) {
  let timer = null;
  const debounced = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => { timer = null; fn(...args); }, wait);
  };
  debounced.flush = (...args) => {
    if (timer !== null) { clearTimeout(timer); timer = null; fn(...args); }
  };
  debounced.cancel = () => {
    if (timer !== null) { clearTimeout(timer); timer = null; }
  };
  debounced.isPending = () => timer !== null;
  return debounced;
}
const debouncedRaceSim = debounce(() => renderRaceSimulation(), 120);
const debouncedEvFormation = debounce(() => {
  if (lastJraSim) renderJraEvFormationCard(lastJraSim);
}, 140);

const courseById = new Map();
const jockeyById = new Map();
const sireByName = new Map();
let jockeySearch = [];

const JRA_OVERRIDE_PREFIX = "turfrate:overrides:";
const JRA_TICKET_LIMITS = [5, 10, 15, 30];

const appState = {
  view: "predict",
  jockeyId: null,
  jyo: "05",
  surface: "芝",
  dist: 1600,
  waku: 1,
  sireName: "",
  cond: "良",
  style: "std",
  form: "std",
  fieldSize: 16,
  jockeyTab: "surf",

  // View 2 Racecard state
  raceDate: null,
  raceJyo: null,
  raceIdx: 0,
  activeRace: null,
  activePresetKey: null,
  urlRaceTarget: null,
  simCond: "良",
  manualCond: false,
  weightOverrides: new Map(), // umaban -> { hw, hwd }
  oddsOverrides: new Map(),   // umaban -> odds
  ticketOdds: new Map(),      // ticketKey -> odds
  forecast: "market",         // "market": mixed with the odds so far, "model": TURFRATE v3 without odds
  raceSort: "prob",
  trifectaHead: "all",
  ticketLimit: 15,
  ticketEvFilter: "all",
  secondaryTicket: "quinella",
  secondaryAxis: "all",
  showWeightGrid: false,
  evLimit: 60,
  evOrder: "prob",            // "prob": likeliest tickets first, "ev": highest EV first
  evOnlyPlus: false,
  evViewMode: "formation",
  allocBudget: 3000,
  allocMode: "dutch",
  allocCount: "10",
};

function jraOverrideKey(ar = appState.activeRace) {
  if (!ar?.race?.rid || ar.isPreset) return null;
  return `${JRA_OVERRIDE_PREFIX}${ar.date}-${ar.race.rid}`;
}

function saveJraOverrides(ar = appState.activeRace) {
  const key = jraOverrideKey(ar);
  if (!key) return;
  const weights = [...appState.weightOverrides.entries()];
  const odds = [...appState.oddsOverrides.entries()];
  const tickets = [...appState.ticketOdds.entries()];
  const hasAny = weights.length || odds.length || tickets.length || appState.manualCond;
  try {
    if (!hasAny) {
      sessionStorage.removeItem(key);
      return;
    }
    sessionStorage.setItem(key, JSON.stringify({
      hids: ar.race.horses.map(h => [h.u, h.hid || h.name]),
      cond: appState.manualCond ? appState.simCond : null,
      weights,
      odds,
      tickets,
    }));
  } catch { /* Storage may be disabled or full. */ }
}

function loadJraOverrides(ar) {
  const key = jraOverrideKey(ar);
  if (!key) return;
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return;
    const saved = JSON.parse(raw);
    const cur = new Map(ar.race.horses.map(h => [h.u, h.hid || h.name]));
    const savedMap = new Map(Array.isArray(saved.hids) ? saved.hids : []);
    const validU = u => cur.has(u) && (!savedMap.size || savedMap.get(u) === cur.get(u));
    if (saved.cond && COND_CODE[saved.cond] !== undefined) {
      appState.simCond = saved.cond;
      appState.manualCond = saved.cond !== (ar.race.cond || "良");
    }
    for (const [u, ov] of (saved.weights || [])) {
      const n = Number(u);
      if (validU(n) && ov && typeof ov === "object") appState.weightOverrides.set(n, ov);
    }
    for (const [u, v] of (saved.odds || [])) {
      const n = Number(u);
      if (validU(n) && Number.isFinite(v) && v >= 1) appState.oddsOverrides.set(n, v);
    }
    for (const [k, v] of (saved.tickets || [])) {
      if (typeof k !== "string" || !k.includes(":") || !Number.isFinite(v) || v < 1) continue;
      const parts = k.split(":")[1].split(/[-→]/).map(Number);
      if (parts.every(validU)) appState.ticketOdds.set(k, v);
    }
  } catch { /* Ignore unreadable storage. */ }
}

function clearJraOverrides(ar = appState.activeRace) {
  const key = jraOverrideKey(ar);
  if (!key) return;
  try { sessionStorage.removeItem(key); } catch { /* Ignore. */ }
}

function bindRowActivation(row, handler) {
  row.tabIndex = 0;
  row.setAttribute("role", "button");
  row.onclick = handler;
  row.onkeydown = e => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      handler();
    }
  };
}

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function srcPill(kind, label, title = "") {
  return `<span class="src-pill is-${kind}"${title ? ` title="${esc(title)}"` : ""}>${esc(label)}</span>`;
}

function normSearch(s) {
  return String(s || "").toLowerCase().replace(/[\s　・.．]/g, "");
}

function showToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("is-show");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove("is-show"), 2300);
}

function getCourseBiases(jyo, surfCode, dist) {
  const c = courseById.get(jyo);
  const key = `${surfCode}_${distBand(dist)}`;
  return c?.biases?.[key] || [0, 0, 0, 0, 0];
}

function formatOdds(prob) {
  if (!Number.isFinite(prob) || prob <= 0.0001) return "999+";
  const o = 1 / prob;
  if (o >= 1000) return `${Math.round(o).toLocaleString()}`;
  if (o >= 100) return o.toFixed(0);
  return o.toFixed(1);
}

/* ---------- View 1: Single-Condition Instant Predictor ---------- */
function buildSingleTarget() {
  const j = jockeyById.get(appState.jockeyId) || DATA.jockeys[0];
  const surfCode = SURF_CODE[appState.surface] ?? 0;
  const condCode = COND_CODE[appState.cond] ?? 0;
  const dist = Number(appState.dist) || 1600;
  const biases = getCourseBiases(appState.jyo, surfCode, dist);
  const gradeOrd = appState.form === "debut" ? 0 : 3;
  const curLogPrize = logPrizeVal(null, gradeOrd);
  const raceCtx = [surfCode, dist, condCode, gradeOrd, ...biases, curLogPrize, 0.0];

  // Build horse & form snapshot reflecting user's style / form / sire selections (v3 lengths: h[27], tr[13], j[7], t[5])
  const styleMap = {
    std: [0.50, 0.22, 0.0],
    nige: [0.08, 0.85, -0.05],
    senko: [0.28, 0.50, 0.0],
    sashi: [0.62, 0.12, 0.12],
    oikomi: [0.88, 0.03, 0.22],
  };
  const [runStyle, frontRate, stretchG] = styleMap[appState.style] || styleMap.std;

  let hVec = [
    6, 0, 0, 0, 0, 0, -0.55, -0.55, 0, 0, runStyle, frontRate, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0, stretchG, 0, 0, 0,
  ];
  let trVec = [28, 3, dist, 0, 1, j.snap[0], 0, 0, 0, 0, curLogPrize, curLogPrize, 0];
  if (appState.form === "hot") {
    hVec = [
      8, 0.45, 0.55, 0.26, 0.38, 0.22, -0.10, -0.25, 0.45, 0.55, runStyle, frontRate, 0.25, 0.20, 0.15, 0,
      0.45, 0.15, 0.12, 0.55, 0.90, 0.65, 0.35, stretchG, 0.05, 0, 0.15,
    ];
    trVec = [28, 3, dist, 0, 1, j.snap[0], 1, 0.65, 0.80, -0.05, curLogPrize, curLogPrize + 0.35, 0.15];
  } else if (appState.form === "cold") {
    hVec = [
      10, -0.20, -0.18, -0.15, -0.25, -0.12, -0.95, -0.82, -0.20, -0.25, runStyle, frontRate, -0.10, -0.10, 0, 0,
      -0.25, 0.0, -0.10, -0.25, 0.10, -0.35, -0.15, stretchG, 0, 0, -0.05,
    ];
    trVec = [42, 3, dist, 0, 0, 0, 0, 0.10, 0.25, 0.45, curLogPrize, null, 0];
  } else if (appState.form === "debut") {
    hVec = [
      0, 0, 0, 0, 0, 0, -0.55, -0.55, 0, 0, runStyle, frontRate, 0, 0, 0, 0,
      0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    ];
    trVec = [null, 0, dist, 0, 0, 0, 0, 0, 0, 0, null, null, 0];
  }

  const jVec = [
    j.snap[0],
    j.snap[1],
    j.snap[2],
    j.snap_jyo?.[appState.jyo] ?? 0,
    j.snap_surf?.[surfCode] ?? 0,
    j.snap[3] ?? 0,
    j.snap_dist?.[distBand(dist)] ?? 0,
  ];

  let sVec = [0, 0, 0, 0, 0, 0, 0];
  const sire = appState.sireName ? sireByName.get(appState.sireName) : null;
  if (sire) {
    const ss = sire.snap_surf?.[String(surfCode)] || [0, 0];
    sVec = [ss[0], ss[1], sire.snap_dist?.[distBand(dist)] ?? 0, 0, sire.snap_heavy ?? 0, sire.snap_debut ?? 0, 0];
  }

  const targetEntry = [1, appState.waku, 0, 4, 56.0, 0, 0, 0, null, null];
  const targetSnap = { h: hVec, tr: trVec, j: jVec, t: [0, 0, 0, 0, 0], s: sVec };
  return { j, sire, raceCtx, targetEntry, targetSnap };
}

function renderWakuButtons() {
  const c = courseById.get(appState.jyo);
  const rates = appState.surface === "ダート" ? c?.dirt_waku_w : c?.turf_waku_w;
  const grid = document.getElementById("waku-grid");
  grid.innerHTML = Array.from({ length: 8 }, (_, idx) => {
    const w = idx + 1;
    const rate = rates?.[idx];
    const active = appState.waku === w;
    return `
      <button type="button" class="waku-btn w${w} ${active ? "is-active" : ""}" data-waku="${w}" aria-pressed="${active}">
        <span class="waku-btn-num">${WAKU_LABELS[w]}</span>
        <span class="waku-btn-rate num">${rate != null ? rate.toFixed(1) + "%" : "—"}</span>
      </button>`;
  }).join("");
  grid.querySelectorAll("[data-waku]").forEach(btn => {
    btn.onclick = () => {
      appState.waku = Number(btn.dataset.waku);
      renderWakuButtons();
      renderSinglePrediction();
    };
  });
  const hint = document.getElementById("waku-hint");
  if (hint && rates?.[appState.waku - 1] != null) {
    hint.textContent = `${c.name}${appState.surface} ${appState.waku}枠実測 ${rates[appState.waku - 1].toFixed(1)}%`;
  }
}

function renderSinglePrediction() {
  if (!DATA) return;
  const c = courseById.get(appState.jyo) || DATA.courses[4];
  const { j, sire, raceCtx, targetEntry, targetSnap } = buildSingleTarget();
  document.getElementById("course-quick-meta").textContent = `${c.dir}回り · 万馬券率 ${c.manshu.toFixed(1)}%`;
  document.querySelectorAll("[data-qj]").forEach(b => {
    const act = b.dataset.qj === appState.jockeyId;
    b.classList.toggle("is-active", act);
    b.setAttribute("aria-pressed", String(act));
  });
  document.querySelectorAll("[data-qc]").forEach(b => {
    const act = b.dataset.qc === appState.jyo;
    b.classList.toggle("is-active", act);
    b.setAttribute("aria-pressed", String(act));
  });

  // Update Hero header
  const pill = document.getElementById("res-waku-pill");
  pill.className = `waku-pill waku-pill-lg w${appState.waku}`;
  pill.textContent = `${appState.waku}枠`;
  document.getElementById("res-title").textContent =
    `${j.name} × ${c.name} ${appState.surface}${appState.dist}m × ${WAKU_LABELS[appState.waku]}`;

  const badges = [
    `<span class="surf-pill ${appState.surface === "芝" ? "surf-turf" : "surf-dirt"}">${esc(appState.surface)}${appState.dist}m</span>`,
    `<span class="badge-soft">馬場：${esc(appState.cond)}</span>`,
    `<span class="badge-soft num">${appState.fieldSize}頭立て</span>`,
  ];
  if (sire) badges.push(`<span class="badge-soft">父：${esc(sire.name)}</span>`);
  document.getElementById("res-badges").innerHTML = badges.join("");

  let pred;
  if (MODEL) {
    pred = predictSingle(MODEL, raceCtx, targetEntry, targetSnap, appState.fieldSize, false);
  } else {
    const base = 1 / appState.fieldSize;
    pred = {
      win: base, top2: 2 * base, top3: 3 * base,
      baseWin: base, baseTop2: 2 * base, baseTop3: 3 * base,
      factors: [], mode: "pre", engine: "loading", nTrees: 0,
    };
  }

  const winPct = pred.win * 100;
  const t2Pct = pred.top2 * 100;
  const t3Pct = pred.top3 * 100;
  const baseWinPct = pred.baseWin * 100;
  const ratio = pred.win / pred.baseWin;

  // Ring Gauge (scale 0..40% visually full for JRA horse racing where 25%+ is elite!)
  const circ = 314.16;
  const fillFrac = Math.min(1, winPct / 35);
  const arc = document.getElementById("win-ring-arc");
  arc.style.strokeDashoffset = (circ * (1 - fillFrac)).toFixed(2);
  arc.style.stroke = ratio >= 1.5 ? "var(--up)" : (ratio >= 0.9 ? "var(--teal)" : "var(--down)");

  document.getElementById("res-win-val").textContent = winPct.toFixed(1);
  document.getElementById("res-top2-val").textContent = `${t2Pct.toFixed(1)}%`;
  document.getElementById("res-top3-val").textContent = `${t3Pct.toFixed(1)}%`;

  const d2 = t2Pct - pred.baseTop2 * 100;
  const d3 = t3Pct - pred.baseTop3 * 100;
  document.getElementById("res-top2-diff").innerHTML =
    `<span class="${d2 >= 0 ? "is-up" : "is-down"}">${d2 >= 0 ? "+" : ""}${d2.toFixed(1)}pt</span> vs 平均`;
  document.getElementById("res-top3-diff").innerHTML =
    `<span class="${d3 >= 0 ? "is-up" : "is-down"}">${d3 >= 0 ? "+" : ""}${d3.toFixed(1)}pt</span> vs 平均`;

  document.getElementById("res-meta-line").innerHTML =
    `理論単勝オッズ <strong>${formatOdds(pred.win)}倍</strong> ｜ 平均比 <strong>${ratio.toFixed(2)}倍</strong>` +
    (pred.nTrees ? ` ｜ 残差GBDT ${pred.nTrees}木` : "");

  // Verdict message
  let verdict = "";
  if (ratio >= 2.0) {
    verdict = `<strong>本命軸クラス（平均の${ratio.toFixed(2)}倍）</strong>：${j.name}騎手と${c.name}${appState.surface}${appState.dist}m・${WAKU_LABELS[appState.waku]}の相性が非常に良好。単勝${formatOdds(pred.win)}倍以上なら期待値プラス圏。`;
  } else if (ratio >= 1.25) {
    verdict = `<strong>有力候補（平均の${ratio.toFixed(2)}倍）</strong>：標準以上の勝率・複勝率（${t3Pct.toFixed(1)}%）を見込める組み合わせ。連軸・ヒモ押さえともに信頼度高め。`;
  } else if (ratio >= 0.85) {
    verdict = `<strong>標準〜展開次第（平均の${ratio.toFixed(2)}倍）</strong>：枠順やペース展開で着順が上下しやすい条件。馬場適性やオッズ妙味（${formatOdds(pred.win)}倍超）を見極めて狙いたい。`;
  } else {
    verdict = `<strong>苦戦傾向（平均の${ratio.toFixed(2)}倍）</strong>：条件面のマイナス寄与が大きめ。人気薄の高配当狙い以外では慎重な評価が妥当。`;
  }
  document.getElementById("res-verdict").innerHTML = verdict;
  document.getElementById("res-base-hint").textContent = `基準 ${baseWinPct.toFixed(1)}% (${appState.fieldSize}頭均等)`;

  // Diverging Factor Breakdown
  const maxAbs = Math.max(0.25, ...pred.factors.map(f => Math.abs(f.val)));
  document.getElementById("factor-list").innerHTML = pred.factors.map(f => {
    const width = Math.min(48, (Math.abs(f.val) / maxAbs) * 48);
    const pos = f.val >= 0;
    const flat = Math.abs(f.val) < 0.0005;
    return `
      <div class="factor-row">
        <span class="factor-name">${esc(f.label)}</span>
        <div class="div-bar-track">
          <span class="div-bar-axis"></span>
          ${flat ? "" : `<span class="div-bar-fill ${pos ? "is-pos" : "is-neg"}" style="left:${(pos ? 50 : 50 - width).toFixed(1)}%;width:${width.toFixed(1)}%"></span>`}
        </div>
        <span class="factor-val num ${flat ? "is-flat" : pos ? "is-up" : "is-down"}">${flat ? "0.000" : (pos ? "+" : "") + f.val.toFixed(3)}</span>
      </div>`;
  }).join("");

  renderJockeyDetailCard(j);
  renderCourseDetailCard(c);
  syncUrl();
}

function rateRowHtml({ label = "", pill = "", win, sub, bar, selected = false }) {
  return `
    <div class="c-row ${pill ? "" : "is-text"} ${selected ? "is-selected" : ""}">
      ${pill}
      <div>
        <div class="c-row-top num">
          <span>${label ? esc(label) + " " : ""}<strong>${win}</strong></span>
          <span class="c-row-sub">${sub}</span>
        </div>
        <div class="bar-bg"><div class="bar-fg" style="width:${Math.min(100, bar).toFixed(1)}%"></div></div>
      </div>
    </div>`;
}

function renderJockeyDetailCard(j) {
  document.getElementById("jockey-detail-title").textContent = `${j.name} 騎手の公式実績`;
  document.getElementById("jockey-detail-sub").textContent =
    `通算 ${j.n.toLocaleString()}騎乗 ${j.w}勝（勝率 ${j.wp.toFixed(1)}% / 複勝率 ${j.t3p.toFixed(1)}%） · 直近90日 ${j.r90w.toFixed(1)}%`;

  const el = document.getElementById("jockey-detail-list");
  if (appState.jockeyTab === "surf") {
    const rows = [
      { lbl: "芝レース", wp: j.tw, t3: j.tt3, n: j.tn },
      { lbl: "ダート", wp: j.dw, t3: j.dt3, n: j.dn },
      { lbl: "短距離 〜1400m", wp: j.dist_w[0], t3: j.dist_t3[0], n: null },
      { lbl: "マイル 〜1800m", wp: j.dist_w[1], t3: j.dist_t3[1], n: null },
      { lbl: "中距離 〜2200m", wp: j.dist_w[2], t3: j.dist_t3[2], n: null },
      { lbl: "長距離 2300m〜", wp: j.dist_w[3], t3: j.dist_t3[3], n: null },
    ];
    el.innerHTML = rows.map(r => rateRowHtml({
      label: r.lbl, win: `${r.wp.toFixed(1)}%`, bar: r.wp * 3.5,
      sub: `複勝率 ${r.t3.toFixed(0)}%${r.n != null ? ` ・ ${r.n}回` : ""}`,
    })).join("");
  } else {
    el.innerHTML = Object.entries(JYO_NAMES).map(([jyo, name]) => {
      const st = j.jyo?.[jyo];
      const wp = st ? st[0] : 0;
      const t3 = st ? st[1] : 0;
      const n = st ? st[2] : 0;
      return rateRowHtml({
        label: name, win: n ? wp.toFixed(1) + "%" : "—", bar: wp * 3.5, selected: jyo === appState.jyo,
        sub: n ? `複勝率 ${t3.toFixed(0)}% ・ ${n}回` : "騎乗少",
      });
    }).join("");
  }
  document.getElementById("jockey-extra-info").textContent =
    `重賞(G1〜G3)実績：${j.gr_n}騎乗 勝率 ${j.gr_w.toFixed(1)}% / 複勝率 ${j.gr_t3.toFixed(1)}%`;
}

function renderCourseDetailCard(c) {
  document.getElementById("course-detail-title").textContent = `${c.name}競馬場の枠順・脚質特性`;
  document.getElementById("course-detail-sub").textContent = `${c.area}・${c.dir}回り ｜ ${c.note}`;
  document.getElementById("course-manshu-badge").textContent = `万馬券率 ${c.manshu.toFixed(1)}%`;

  const wRates = appState.surface === "ダート" ? c.dirt_waku_w : c.turf_waku_w;
  document.getElementById("course-waku-list").innerHTML = wRates.map((wp, idx) => {
    const w = idx + 1;
    return rateRowHtml({
      pill: `<span class="waku-pill w${w}" aria-label="${w}枠">${w}</span>`, win: `${wp.toFixed(1)}%`,
      sub: `複勝率 ${c.waku_t3[idx].toFixed(1)}%`, bar: wp * 6.5, selected: w === appState.waku,
    });
  }).join("");

  document.getElementById("course-style-grid").innerHTML = STYLE_NAMES.map((st, i) => `
    <div class="season-cell">
      <div class="season-cell-label">${st}勝率比</div>
      <div class="season-cell-val">${c.style_share[i].toFixed(1)}%</div>
    </div>`).join("");

  document.getElementById("course-extra-info").textContent =
    `集計 ${c.n_races.toLocaleString()}R（芝${c.turf_n}R / ダ${c.dirt_n}R） · 1番人気勝率 ${c.fav1_w.toFixed(1)}% · 平均3連単 ${c.avg3t.toLocaleString()}円（中央値 ${c.med3t.toLocaleString()}円）`;
}

/* ---------- View 2: Full 18-Horse Racecard Simulator ---------- */
function syncRaceButtonsActive() {
  document.querySelectorAll("#today-race-buttons .race-num-btn").forEach(b => {
    const act = !appState.activePresetKey && Number(b.dataset.ridx) === appState.raceIdx;
    b.classList.toggle("is-active", act);
    b.setAttribute("aria-pressed", String(act));
  });
  document.querySelectorAll("#preset-buttons .preset-g1-btn").forEach(b => {
    const act = Boolean(appState.activePresetKey && b.dataset.presetKey === appState.activePresetKey);
    b.classList.toggle("is-active", act);
    b.setAttribute("aria-pressed", String(act));
  });
  document.querySelectorAll("#jra-board-rows .jra-board-row").forEach(b => {
    const act = !appState.activePresetKey && b.dataset.rid === appState.activeRace?.race?.rid;
    b.classList.toggle("is-current", act);
  });
}

function buildJraRaceInputs(race, date, jyo, isPreset = false, overrides = null) {
  const surfCode = SURF_CODE[race.surf] ?? 0;
  const condStr = overrides?.cond ?? (race.cond || "良");
  const condCode = COND_CODE[condStr] ?? 0;
  const gradeOrd = GRADE_ORD[race.grade] ?? 2;
  const historical = isPreset || (DATA?.meta?.to && date <= DATA.meta.to);
  const biases = race.biases ?? (historical ? [0, 0, 0, 0, 0] : getCourseBiases(jyo, surfCode, race.dist));
  const curLogPrize = logPrizeVal(race.prize, gradeOrd);
  const isHcap = /ハンデ/.test(race.wtc || "") ? 1.0 : 0.0;
  const raceCtx = [surfCode, race.dist, condCode, gradeOrd, ...biases, curLogPrize, isHcap];
  const weightOverrides = overrides?.weightOverrides;
  const entries = race.horses.map(h => {
    const ov = weightOverrides?.get(h.u);
    const { hw, hwd } = effectiveWeight(h, ov);
    return [
      h.u,
      h.w || 1,
      SEX_CODE[h.sex] ?? 0,
      h.age || 4,
      h.wt ?? 56.0,
      h.alw || 0,
      h.blk || 0,
      h.st === "栗東" ? 1 : 0,
      hw ?? null,
      hwd ?? null,
    ];
  });
  const snaps = race.horses.map(h => h.snap || NEUTRAL_SNAP);
  return { raceCtx, entries, snaps, biases };
}

let jraBoardCache = { key: null, rows: [] };

function clearJraBoardCache() {
  jraBoardCache = { key: null, rows: [] };
}

function renderJraCompareBoard() {
  const details = document.getElementById("compare");
  const rowsEl = document.getElementById("jra-board-rows");
  const statusEl = document.getElementById("jra-board-status");
  const dateEl = document.getElementById("jra-board-date");
  if (!details || !rowsEl || !statusEl) return;
  const day = appState.raceDate || TODAY?.default_date || TODAY?.dates?.[TODAY.dates.length - 1] || "";
  if (dateEl) dateEl.textContent = day;
  if (!details.open) {
    rowsEl.replaceChildren();
    return;
  }
  if (!TODAY || !day || !TODAY.days?.[day] || !MODEL) {
    statusEl.textContent = todayLoaded ? "表示できる開催日の出馬表がありません。" : "JRA公式出馬表を読み込み中…";
    rowsEl.replaceChildren();
    return;
  }
  const dayMap = TODAY.days[day];
  const jyos = Object.keys(dayMap).sort();
  const cacheKey = `${day}|${appState.forecast}|${TODAY.updated_at || ""}|${jyos.map(j => dayMap[j].map(r => `${r.rid}:${officialCount(r)}:${r.odds_at || ""}:${r.result ? 1 : 0}:${r.time}`).join(",")).join(";")}`;
  if (jraBoardCache.key !== cacheKey) {
    const computed = [];
    for (const jyo of jyos) {
      for (const [idx, race] of (dayMap[jyo] || []).entries()) {
        if (!Array.isArray(race.horses) || race.horses.length < 2) continue;
        let winArr = null;
        if (appState.forecast === "market") {
          const scores = race.horses.map(h => h.mk);
          if (scores.length >= 3 && scores.every(Number.isFinite)) {
            const odds = marketOdds(race, day);
            winArr = blendWin(scores, odds?.shares, odds?.minutes);
          }
        }
        let hwCount = officialCount(race);
        if (!winArr) {
          const { raceCtx, entries, snaps } = buildJraRaceInputs(race, day, jyo, false);
          const pred = predictRace(MODEL, raceCtx, entries, snaps, true, { includeTickets: false });
          winArr = pred.win;
          hwCount = pred.hwCount ?? hwCount;
        }
        let first = 0, second = 1;
        if (winArr[1] > winArr[0]) { first = 1; second = 0; }
        for (let i = 2; i < winArr.length; i++) {
          if (winArr[i] > winArr[first]) { second = first; first = i; }
          else if (winArr[i] > winArr[second]) { second = i; }
        }
        const top1P = winArr[first];
        const gapPt = (top1P - winArr[second]) * 100;
        const upsetPct = Math.round(Math.max(1, Math.min(99, (1 - top1P) * 100)));
        const h1 = race.horses[first];
        const startMs = raceStart(day, race);
        computed.push({
          rid: race.rid,
          jyo,
          idx,
          rno: race.rno,
          title: race.title || "",
          grade: race.grade || "",
          gradeOrd: GRADE_ORD[race.grade] ?? 2,
          time: race.time || "",
          startMs: Number.isFinite(startMs) ? startMs : Infinity,
          surf: race.surf || "",
          dist: race.dist || 0,
          n: race.horses.length,
          top1U: h1.u,
          top1W: h1.w || 1,
          top1Name: h1.name || "",
          top1P,
          gapPt,
          upsetPct,
          hwCount,
          hwTotal: race.horses.length,
          finished: Boolean(race.result),
        });
      }
    }
    jraBoardCache = { key: cacheKey, rows: computed };
  }

  const now = Date.now();
  const sort = document.getElementById("jra-board-sort")?.value || "win";
  const onlyOpen = document.getElementById("jra-board-open")?.checked ?? true;
  const onlyWeights = document.getElementById("jra-board-weights")?.checked ?? false;
  const onlyGraded = document.getElementById("jra-board-graded")?.checked ?? false;

  let list = jraBoardCache.rows.filter(r => {
    if (onlyOpen && (r.finished || r.startMs <= now)) return false;
    if (onlyWeights && r.hwCount < r.hwTotal) return false;
    if (onlyGraded && !(r.gradeOrd >= 5 || r.rno === 11)) return false;
    return true;
  });

  if (sort === "gap") list.sort((a, b) => (b.gapPt - a.gapPt) || (b.top1P - a.top1P));
  else if (sort === "time") list.sort((a, b) => (a.startMs - b.startMs) || a.jyo.localeCompare(b.jyo) || (a.rno - b.rno));
  else if (sort === "upset") list.sort((a, b) => (b.upsetPct - a.upsetPct) || (a.gapPt - b.gapPt));
  else if (sort === "grade") list.sort((a, b) => (b.gradeOrd - a.gradeOrd) || (b.rno === 11 ? 1 : 0) - (a.rno === 11 ? 1 : 0) || (b.top1P - a.top1P));
  else list.sort((a, b) => (b.top1P - a.top1P) || (b.gapPt - a.gapPt));

  const total = jraBoardCache.rows.length;
  statusEl.textContent = `${day} 全${total}R中 ${list.length}Rを表示${onlyOpen && list.length === 0 && total > 0 ? "（発走前レースがありません。「発走前のみ」を外すと全レースを確認できます）" : ""}`;
  if (!list.length) {
    rowsEl.innerHTML = "";
    return;
  }

  const curRid = !appState.activePresetKey ? appState.activeRace?.race?.rid : null;
  rowsEl.innerHTML = `<div class="jra-board-list">${list.map(r => {
    const grTag = ["G1", "G2", "G3", "L", "OP"].includes(r.grade) ? `<span class="grade-pill gr-${esc(r.grade)}" style="padding:0 5px;font-size:10px;">${esc(r.grade)}</span>` : "";
    const wtTag = r.hwCount === r.hwTotal ? srcPill("official", "体重揃", "全頭馬体重反映") : "";
    const stateTag = r.finished ? "確定" : (r.startMs <= now ? "結果待ち" : (r.time ? `${r.time}発走` : ""));
    return `
      <button type="button" class="jra-board-row${r.rid === curRid ? " is-current" : ""}" data-board-jyo="${esc(r.jyo)}" data-board-idx="${r.idx}" data-rid="${esc(r.rid)}">
        <div class="jra-board-place">
          <div class="jra-board-place-top">
            <strong>${esc(JYO_NAMES[r.jyo] || r.jyo)} ${r.rno}R</strong>
            ${grTag}${wtTag}
          </div>
          <span class="jra-board-sub">${esc(stateTag)} · ${esc(r.surf)}${r.dist}m · ${esc(r.title)}</span>
        </div>
        <div class="jra-board-fav">
          <span class="waku-pill w${r.top1W}">${r.top1U}</span>
          <div class="jra-board-fav-text">
            <span class="jra-board-fav-name">◎ ${esc(r.top1Name)}</span>
            <span class="jra-board-sub">2番手差 +${r.gapPt.toFixed(1)}pt · 波乱度 ${r.upsetPct}%</span>
          </div>
        </div>
        <div class="jra-board-metrics">
          <span class="jra-board-win">${(r.top1P * 100).toFixed(1)}%</span>
          <span class="jra-board-meta">${r.n}頭</span>
        </div>
      </button>`;
  }).join("")}</div>`;

  rowsEl.querySelectorAll(".jra-board-row").forEach(btn => {
    btn.onclick = () => openBoardRace(day, btn.dataset.boardJyo, Number(btn.dataset.boardIdx));
  });
}

function openBoardRace(day, jyo, idx) {
  const race = TODAY?.days?.[day]?.[jyo]?.[idx];
  if (!race) return;
  appState.activePresetKey = null;
  appState.raceJyo = jyo;
  appState.raceIdx = idx;
  const otherDay = appState.raceDate !== day;
  if (otherDay) {
    appState.raceDate = day;
    document.getElementById("today-date").value = day;
  }
  if (otherDay || document.getElementById("today-venue")?.value !== jyo) populateTodayVenues(false);
  renderTodayRaceButtons(false);
  loadRaceIntoSimulator(race, day, jyo, false);
  if (otherDay) renderJraCompareBoard();
  document.getElementById("today-race-summary")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

// 割安な複勝: place bets picked by the official win and place odds 4 minutes before the close (place-bets.mjs).
let placeRecord = null;
let placePollTimer = null;
let placeRowsHtml = "";

function clearPlacePoll() {
  clearTimeout(placePollTimer);
  placePollTimer = null;
}

function placeBetState(bet, now) {
  if (bet.state === "hit") return ["is-up", `的中 ${bet.payout.toLocaleString("ja-JP")}円`];
  if (bet.state === "miss") return ["is-down", "はずれ"];
  if (bet.state === "refund") return ["", "取消・返還"];
  return bet.closesAt > now ? ["is-open", `受付中 〜${bet.deadline}`] : ["", "結果待ち"];
}

function renderPlaceBoard() {
  const details = document.getElementById("place-board");
  const dateEl = document.getElementById("place-board-date");
  const statusEl = document.getElementById("place-board-status");
  const totalsEl = document.getElementById("place-board-totals");
  const rowsEl = document.getElementById("place-board-rows");
  if (!details || !rowsEl) return;
  const day = jraOddsIndex?.date;
  const venues = TODAY?.days?.[day];
  // The names and results of an older day have left the racecards.
  const board = placeBets(venues ? jraOddsIndex : null, venues);
  const now = Date.now();
  const bets = board.bets.map(b => ({ ...b, closesAt: Date.parse(`${day}T${b.deadline}:00+09:00`) }));
  const waiting = b => b.state === "open" && b.closesAt > now;
  // Bets that can still be made come first, then the latest race.
  bets.sort((a, b) => waiting(b) - waiting(a) || (waiting(a) ? a.closesAt - b.closesAt : b.closesAt - a.closesAt));
  const open = bets.filter(waiting).length;
  dateEl.textContent = !board.races ? "" : open ? `受付中 ${open}点` : `${day.slice(5).replace("-", "/")} ${bets.length}点`;
  if (!details.open) {
    rowsEl.replaceChildren();
    placeRowsHtml = "";
    clearPlacePoll();
    return;
  }

  const today = jstDate();
  const wait = nextPlaceLook(jraOddsIndex, TODAY?.days?.[today], today, now);
  const spoken = date => `${Number(date.slice(5, 7))}月${Number(date.slice(8))}日`;
  const bits = [];
  if (!jraOddsIndex) bits.push("締切4分前オッズの記録を読み込めていません。");
  else if (board.races) {
    bits.push(`${spoken(day)}は${board.races}レースで${bets.length}点${day === today ? "です" : "でした"}。`);
    if (board.unread) bits.push(`単勝・複勝のオッズがそろわない${board.unread}レースは除いています。`);
  } else if (venues) bits.push(`${spoken(day)}は単勝・複勝のオッズを保存していません。`);
  if (wait !== null) bits.push(`${day === today ? "" : "今日の分は、"}締切の約4分前に1レースずつ増えます（次の確認は${jstClock(now + wait)}ごろ）。`);
  else if (day !== today || !board.races) bits.push("次の開催日に、締切の約4分前から1レースずつ表示します。");
  // This runs every minute. A screen reader reads the line again whenever it is replaced.
  if (statusEl.textContent !== bits.join("")) statusEl.textContent = bits.join("");

  const rate = t => `${t.bets}点・的中${t.hits}点・回収率 <strong>${(t.paid / t.bets).toFixed(1)}%</strong>`;
  const total = placeTotal(placeRecord, board);
  totalsEl.innerHTML = [
    board.settled.bets ? `<span class="meta-chip">この日の結果 ${rate(board.settled)}</span>` : "",
    total.bets > board.settled.bets ? `<span class="meta-chip">${total.from.slice(0, 4)}年${spoken(total.from)}からの${total.days}日 ${rate(total)}</span>` : "",
  ].join("");

  const html = bets.map(b => {
    const idx = venues[b.venue]?.findIndex(r => r.rid === b.rid) ?? -1;
    const [tone, state] = placeBetState(b, now);
    return `
      <button type="button" class="jra-board-row" data-place-jyo="${esc(b.venue)}" data-place-idx="${idx}"${idx < 0 ? " disabled" : ""}>
        <div class="jra-board-place">
          <div class="jra-board-place-top">
            <strong>${esc(JYO_NAMES[b.venue] || b.venue)} ${b.number}R</strong>
            <span class="place-state ${tone}">${state}</span>
          </div>
          <span class="jra-board-sub">${esc(b.start)}発走</span>
        </div>
        <div class="jra-board-fav">
          <span class="waku-pill w${b.horse?.w || 1}">${b.u}</span>
          <div class="jra-board-fav-text">
            <span class="jra-board-fav-name">${esc(b.horse?.name || "")}</span>
            <span class="jra-board-sub">複勝 ${b.low.toFixed(1)}〜${b.high.toFixed(1)}倍 · 単勝 ${b.win.toFixed(1)}倍</span>
          </div>
        </div>
        <div class="jra-board-metrics">
          <span class="jra-board-win">期待値 ${b.value.toFixed(2)}</span>
          <span class="jra-board-meta">${b.places}着内 ${(b.chance * 100).toFixed(1)}%</span>
        </div>
      </button>`;
  }).join("");
  if (html !== placeRowsHtml) {
    placeRowsHtml = html;
    rowsEl.innerHTML = html ? `<div class="jra-board-list">${html}</div>` : "";
    rowsEl.querySelectorAll("[data-place-idx]").forEach(btn => {
      btn.onclick = () => openBoardRace(day, btn.dataset.placeJyo, Number(btn.dataset.placeIdx));
    });
  }

  if (placePollTimer || wait === null || document.hidden || appState.view !== "race") return;
  placePollTimer = setTimeout(async () => {
    placePollTimer = null;
    await fetchJraOddsIndexCached(true).catch(() => null);
    renderPlaceBoard();
  }, wait);
}

// Also on opening the board and on return to the page. The check of the race on display shares its request.
async function refreshPlaceBoard() {
  renderPlaceBoard();
  if (!document.getElementById("place-board")?.open) return;
  const [record] = await Promise.all([
    placeRecord ?? fetchJsonPayload("place_record"),
    fetchJraOddsIndexCached().catch(() => null),
  ]);
  placeRecord = record;
  renderPlaceBoard();
}

function initTodayRaceSelector() {
  const dateSel = document.getElementById("today-date");
  const venueSel = document.getElementById("today-venue");
  const presetsWrap = document.getElementById("preset-buttons");

  // Populate G1 Presets from jra_data.json
  if (DATA.presets && DATA.presets.length) {
    presetsWrap.innerHTML = DATA.presets.slice(0, 3).map(p =>
      `<button type="button" class="chip-btn preset-g1-btn" data-preset-key="${esc(p.key)}" aria-pressed="false">${esc(p.label)}</button>`
    ).join("");
    presetsWrap.querySelectorAll("[data-preset-key]").forEach(btn => {
      btn.onclick = () => {
        const found = DATA.presets.find(p => p.key === btn.dataset.presetKey);
        if (!found) return;
        appState.activePresetKey = found.key;
        syncRaceButtonsActive();
        loadRaceIntoSimulator(found.race, found.race.date, found.race.jyo, true);
        showToast(`過去G1/重賞プリセット「${found.race.title}」を読み込みました`);
      };
    });
  }

  // Attach these before the early return. A later refresh fills the same selectors.
  dateSel.onchange = () => {
    appState.raceDate = dateSel.value;
    appState.activePresetKey = null;
    populateTodayVenues(true);
    renderJraCompareBoard();
  };
  venueSel.onchange = () => {
    appState.raceJyo = venueSel.value;
    appState.activePresetKey = null;
    renderTodayRaceButtons(true);
  };

  if (!TODAY || !TODAY.dates?.length) {
    document.getElementById("today-race-status").textContent = todayLoaded
      ? "直近の公式出馬表が未取得です。上のG1プリセットからシミュレーションできます。"
      : "JRA公式出馬表を読み込み中…";
    if (todayLoaded && DATA.presets?.[0]) {
      const p = DATA.presets[0];
      appState.activePresetKey = p.key;
      syncRaceButtonsActive();
      loadRaceIntoSimulator(p.race, p.race.date, p.race.jyo, true);
    }
    return;
  }

  dateSel.innerHTML = dateOptionsHtml();
  const target = appState.urlRaceTarget;
  appState.urlRaceTarget = null;
  if (target?.date && TODAY.dates.includes(target.date)) {
    appState.raceDate = target.date;
  } else {
    appState.raceDate = TODAY.dates.includes(jstDate()) ? jstDate() : (TODAY.default_date || TODAY.dates[TODAY.dates.length - 1]);
  }
  dateSel.value = appState.raceDate;

  const dayMap = TODAY.days[appState.raceDate] || {};
  if (target?.jyo && dayMap[target.jyo]) {
    appState.raceJyo = target.jyo;
    populateTodayVenues(false);
    const races = dayMap[target.jyo] || [];
    const targetIdx = target.rno != null ? races.findIndex(r => r.rno === target.rno) : -1;
    appState.raceIdx = targetIdx >= 0 ? targetIdx : Math.max(0, races.findIndex(r => r.rno === 11));
    renderTodayRaceButtons(false);
    if (races[appState.raceIdx]) {
      loadRaceIntoSimulator(races[appState.raceIdx], appState.raceDate, appState.raceJyo, false);
    }
  } else {
    populateTodayVenues(true);
  }
  renderJraCompareBoard();
}

/** "1/36R" for a day whose other post positions are not drawn yet. */
function dateOptionsHtml() {
  return TODAY.dates.slice().reverse().map(d => {
    const count = Object.values(TODAY.days[d] || {}).reduce((sum, races) => sum + races.length, 0);
    const waiting = TODAY.waiting?.[d];
    return `<option value="${esc(d)}">${esc(d)}（${count}${waiting ? "/" + (count + waiting) : ""}R）</option>`;
  }).join("");
}

function populateTodayVenues(autoSelect) {
  const venueSel = document.getElementById("today-venue");
  const dayMap = TODAY?.days?.[appState.raceDate] || {};
  const jyos = Object.keys(dayMap).sort();
  if (!jyos.length) {
    venueSel.innerHTML = `<option value="">開催なし</option>`;
    return;
  }
  venueSel.innerHTML = jyos.map(jyo => {
    const races = dayMap[jyo];
    const main = races.find(r => r.rno === 11);
    const tag = main && ["G1", "G2", "G3"].includes(main.grade) ? ` ★${main.grade} ${esc(main.title.slice(0, 10))}` : "";
    return `<option value="${esc(jyo)}">${esc(JYO_NAMES[jyo] || jyo)}（${races.length}R${tag}）</option>`;
  }).join("");

  // Prefer venue hosting a G1/G2 main race on initial load!
  if (!jyos.includes(appState.raceJyo)) {
    const g1Jyo = jyos.find(jyo => dayMap[jyo].some(r => r.grade === "G1"));
    const g2Jyo = jyos.find(jyo => dayMap[jyo].some(r => r.grade === "G2" || r.grade === "G3"));
    appState.raceJyo = g1Jyo || g2Jyo || jyos[0];
  }
  venueSel.value = appState.raceJyo;
  renderTodayRaceButtons(autoSelect);
}

function renderTodayRaceButtons(autoSelect) {
  const dayMap = TODAY?.days?.[appState.raceDate] || {};
  const races = dayMap[appState.raceJyo] || [];
  const wrap = document.getElementById("today-race-buttons");

  if (!races.length) {
    wrap.innerHTML = "";
    return;
  }

  // Default to 11R main race (e.g. Champions Cup GI!) when switching venue/date
  if (autoSelect) {
    const r11 = races.findIndex(r => r.rno === 11);
    appState.raceIdx = r11 >= 0 ? r11 : 0;
  }

  const now = Date.now();
  wrap.innerHTML = races.map((r, idx) => {
    const isAct = !appState.activePresetKey && idx === appState.raceIdx;
    const grBadge = ["G1", "G2", "G3"].includes(r.grade) ? `<span class="grade-pill gr-${r.grade}" style="padding:0 4px;font-size:10px;">${r.grade}</span>` : "";
    const finished = Boolean(r.result);
    const allWeights = !finished && r.horses?.length > 0 && officialCount(r) === r.horses.length;
    const dot = allWeights ? `<span class="rnum-dot" title="全頭馬体重反映済" aria-hidden="true"></span>` : "";
    const sub = finished ? "確定" : raceStart(appState.raceDate, r) <= now ? "結果待ち" : (r.time || "");
    const cls = `race-num-btn${isAct ? " is-active" : ""}${finished ? " is-finished" : ""}`;
    return `<button type="button" class="${cls}" data-ridx="${idx}" aria-pressed="${isAct}"><span class="rnum-top">${r.rno}R${grBadge}${dot}</span>${sub ? `<span class="rnum-sub num">${esc(sub)}</span>` : ""}</button>`;
  }).join("");

  wrap.querySelectorAll("[data-ridx]").forEach(btn => {
    btn.onclick = () => {
      appState.activePresetKey = null;
      appState.raceIdx = Number(btn.dataset.ridx);
      syncRaceButtonsActive();
      loadRaceIntoSimulator(races[appState.raceIdx], appState.raceDate, appState.raceJyo, false, { preserveOverrides: true });
    };
  });

  if (autoSelect) {
    loadRaceIntoSimulator(races[appState.raceIdx], appState.raceDate, appState.raceJyo, false, { preserveOverrides: true });
  }
}

// Raw GitHub serves a small, independent static file between full Pages deployments.
const weightURL = "https://raw.githubusercontent.com/imakurudev-eng/-/jra-weights/weights.json";
let lastResultCheck = 0;
let lastResultFeed = null;
let resultRequest = null;
let resultUnavailable = false;

async function loadResults() {
  const revision = await publicRevision("jra-results");
  if (revision && lastResultFeed?.revision === revision) return lastResultFeed;
  const base = "https://raw.githubusercontent.com/imakurudev-eng/-/";
  let feed = revision ? await fetchJson(base + revision + "/results.json") : null;
  const verified = !!feed;
  if (!feed) feed = await fetchJson(base + "jra-results/results.json", { cache: "no-store" });
  if (feed?.date !== jstDate() || !feed.races) return null;
  lastResultFeed = { ...feed, revision: verified ? revision : null };
  return lastResultFeed;
}

function applyResults(feed) {
  resultUnavailable = !feed?.revision;
  const changed = mergeResults(TODAY, feed, jstDate());
  if (changed) {
    clearJraBoardCache();
    renderPlaceBoard();
  }
  const ar = appState.activeRace;
  if (ar?.date === jstDate() && !ar.isPreset && appState.view === "race") {
    renderTodayRaceButtons(false);
    const next = currentRacecard(ar);
    if (changed && next?.result && !document.activeElement?.matches("#view-race input")) {
      loadRaceIntoSimulator(next, ar.date, ar.jyo, false, { preserveOverrides: true });
    } else if (changed) {
      viewDirty.race = true;
    }
    if (changed) renderJraCompareBoard();
    showWeightStatus();
  }
}

async function checkResults(force = false) {
  if (refreshing || document.hidden || appState.view !== "race" || appState.raceDate !== jstDate() ||
      (!force && Date.now() - lastResultCheck < 110000)) return;
  const day = jstDate();
  if (!Object.values(TODAY?.days?.[day] || {}).some(cards => cards.some(r => raceStart(day, r) <= Date.now()))) return;
  const request = resultRequest = loadResults();
  lastResultCheck = Date.now();
  const feed = await request;
  if (request === resultRequest && !refreshing && day === jstDate()) applyResults(feed);
}

// T-3m official 3連単 odds (independent jra-odds branch, strictly post-prediction EV display).
const JRA_ODDS_CACHE_LIMIT = 6;
let jraOddsIndex = null;
let jraOddsRevision = null;
let jraOddsLastIndexCheck = 0;
let jraOddsIndexInFlight = null;
const jraOddsDetailCache = new Map(); // rid -> { revision, detail } (LRU capped)
const jraOddsDetailInFlight = new Map();
let jraOddsPollTimer = null;
let lastEvFormationState = null;

function clearJraOddsPoll() {
  if (jraOddsPollTimer) {
    clearTimeout(jraOddsPollTimer);
    jraOddsPollTimer = null;
  }
}

function cacheJraOddsDetail(rid, revision, detail) {
  if (jraOddsDetailCache.has(rid)) jraOddsDetailCache.delete(rid);
  jraOddsDetailCache.set(rid, { revision: revision || null, detail });
  while (jraOddsDetailCache.size > JRA_ODDS_CACHE_LIMIT) {
    const oldest = jraOddsDetailCache.keys().next().value;
    jraOddsDetailCache.delete(oldest);
  }
}

function activeJraOddsIndexRow(ar = appState.activeRace) {
  if (!ar || ar.isPreset || !jraOddsIndex || jraOddsIndex.date !== ar.date) return null;
  const { rid } = ar.race;
  // Until its odds are taken, a race whose start moved is listed with the new start and deadline only.
  return jraOddsIndex.races?.[rid] || jraOddsIndex.shifted_deadlines?.[rid] || null;
}

function activeJraAutoOdds(ar = appState.activeRace) {
  if (!ar || ar.isPreset) return null;
  const cached = jraOddsDetailCache.get(ar.race.rid);
  if (!cached?.detail) return null;
  return decodeRaceAutoOdds(cached.detail, ar);
}

function scheduleJraOddsPoll(detailMeta) {
  clearJraOddsPoll();
  const ar = appState.activeRace;
  if (appState.view !== "race" || document.hidden || !ar || ar.isPreset || detailMeta) return;
  const info = jraOddsScheduleInfo(ar, activeJraOddsIndexRow(ar), null);
  if (info.nextPollMs == null) return;
  jraOddsPollTimer = setTimeout(() => {
    jraOddsPollTimer = null;
    if (!document.hidden && appState.view === "race") {
      refreshJraOdds({ force: true, silent: true });
    }
  }, info.nextPollMs);
}

async function fetchJraOddsIndexCached(force = false) {
  const now = Date.now();
  if (!force && jraOddsIndex && now - jraOddsLastIndexCheck < 15000) {
    return { feed: jraOddsIndex, revision: jraOddsRevision };
  }
  if (jraOddsIndexInFlight) return jraOddsIndexInFlight;
  jraOddsIndexInFlight = fetchJraOddsIndex().then(({ feed, revision }) => {
    jraOddsLastIndexCheck = Date.now();
    if (feed && !isOlderFeed(jraOddsIndex, feed)) {
      if (jraOddsIndex && jraOddsIndex.date !== feed.date) {
        jraOddsDetailCache.clear();
      }
      jraOddsIndex = feed;
      jraOddsRevision = revision || null;
      clearPlacePoll(); // The race it waited for may have come.
      renderPlaceBoard();
    }
    return { feed: jraOddsIndex, revision: jraOddsRevision };
  }).finally(() => {
    jraOddsIndexInFlight = null;
  });
  return jraOddsIndexInFlight;
}

async function refreshJraOdds({ force = false, silent = true } = {}) {
  const ar = appState.activeRace;
  if (!ar || ar.isPreset) return null;
  const btn = document.getElementById("jra-refresh-odds-btn");
  if (btn && !silent) {
    btn.disabled = true;
    btn.classList.add("is-loading");
  }
  const targetRid = ar.race.rid;
  const targetDate = ar.date;
  const shownDetail = jraOddsDetailCache.get(targetRid)?.detail;
  try {
    const { feed, revision } = await fetchJraOddsIndexCached(force);
    const indexRow = feed && feed.date === targetDate ? feed.races?.[targetRid] : null;
    if (indexRow?.file) {
      const cached = jraOddsDetailCache.get(targetRid);
      const needsDetail = !cached
        || cached.detail?.date !== targetDate
        || cached.detail?.fetched_at !== indexRow.fetched_at
        || (force && (!revision || cached.revision !== revision));
      if (needsDetail) {
        let flight = jraOddsDetailInFlight.get(targetRid);
        if (!flight) {
          flight = fetchJraRaceOdds(indexRow.file, revision).finally(() => {
            jraOddsDetailInFlight.delete(targetRid);
          });
          jraOddsDetailInFlight.set(targetRid, flight);
        }
        const detail = await flight;
        if (detail) cacheJraOddsDetail(targetRid, revision, detail);
      }
    }
    if (lastJraSim && appState.view === "race" && appState.activeRace?.race?.rid === targetRid) {
      renderJraEvFormationCard(lastJraSim);
      // Rebuilding the grid would remove the field being typed in. focusout flushes new odds.
      const typingTri = Boolean(document.activeElement?.matches("#race-trifecta-grid input"));
      const typingSec = Boolean(document.activeElement?.matches("#race-secondary-grid input"));
      const wantSec = appState.secondaryTicket === "wide" && !typingSec;
      if (!typingTri || wantSec) {
        renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: !typingTri, secondary: wantSec });
      }
      if ((typingTri || (appState.secondaryTicket === "wide" && typingSec)) && jraOddsDetailCache.get(targetRid)?.detail !== shownDetail) {
        viewDirty.race = true;
      }
    }
    if (!silent) {
      const auto = activeJraAutoOdds();
      if (auto) {
        showToast(`締切4分前オッズ（${auto.meta.validCount.toLocaleString()}/${auto.meta.totalCount.toLocaleString()}通り）を反映しました`);
      } else {
        const info = jraOddsScheduleInfo(appState.activeRace, activeJraOddsIndexRow(), null);
        showToast(
          info.state === "upcoming"
            ? "締切4分前の自動取得待ちです"
            : info.state === "imminent"
              ? "締切4分前オッズを取得・反映中です。まもなく表示されます"
              : activeJraOddsIndexRow()?.file
                ? "締切4分前オッズを読み込めませんでした。時間をおいて再取得してください"
                : "このレースの締切4分前オッズは未配信です",
        );
      }
    }
    return feed;
  } finally {
    if (btn && !silent) {
      btn.disabled = false;
      btn.classList.remove("is-loading");
    }
  }
}

function formatDecimalOdds(v) {
  if (!Number.isFinite(v)) return "—";
  if (v >= 10000) return `${Math.round(v).toLocaleString()}`;
  if (v >= 1000) return v.toLocaleString("ja-JP", { maximumFractionDigits: 1 });
  return v.toFixed(1);
}

function formatTriProb(p) {
  const pct = p * 100;
  return pct >= 0.01 ? `${pct.toFixed(2)}%` : `${pct.toFixed(3)}%`;
}

// Return in percent of the first 20, 40 and 60 tickets, equal stakes, on the final odds of 4,527 races from 2025-08-30
// to 2026-12-20. "plus" is the list with EV >= 1.0 only. See docs/turfrate-market.md.
const TRIFECTA_ORDERS = {
  prob: { name: "的中確率", all: { 20: 69, 40: 73, 60: 71 }, plus: { 20: 76, 40: 76, 60: 75 } },
  ev: { name: "期待値", all: { 20: 40, 40: 59, 60: 56 }, plus: { 20: 40, 40: 59, 60: 57 } },
};

function renderEvBlockDetailHtml(block, wakuByU) {
  const pillFor = u => `<span class="waku-pill ev-form-pill w${wakuByU.get(u) || 1}">${u}</span>`;
  return `<div class="ev-detail-grid">${block.tickets.map(item => {
    const plus = item.ev >= 1.0;
    const src = item.source === "manual"
      ? srcPill("manual", "手", "手入力オッズ")
      : srcPill("api", "4分前", "締切4分前公式オッズ");
    return `
      <div class="ev-ticket-row ${plus ? "is-plus" : ""}">
        <div class="ev-ticket-left">
          <div class="ev-ticket-code-line">
            ${pillFor(item.u1)}${pillFor(item.u2)}${pillFor(item.u3)}
            <strong class="mono">${esc(item.code)}</strong>
            ${src}
          </div>
          <div class="ev-ticket-sub">確率 ${formatTriProb(item.prob)}（${item.probRank}位） · 理論 ${formatDecimalOdds(item.fairOdds)}倍</div>
        </div>
        <div class="ev-ticket-right">
          <span class="ev-ticket-ev ${plus ? "is-plus" : ""}">EV ${item.ev.toFixed(2)}</span>
          <span class="ev-ticket-odds">${formatDecimalOdds(item.odds)}倍</span>
        </div>
      </div>`;
  }).join("")}</div>`;
}

function renderJraEvFormationCard(sim = lastJraSim) {
  const card = document.getElementById("race-ev-formation-card");
  const bodyEl = document.getElementById("jra-ev-body");
  const statusEl = document.getElementById("jra-ev-odds-status");
  const badgeEl = document.getElementById("jra-ev-odds-badge");
  const headingEl = document.getElementById("ev-formation-heading");
  const summaryBarEl = document.getElementById("jra-ev-summary-bar");
  const copyBtn = document.getElementById("jra-ev-copy-btn");
  if (!card || !bodyEl) return;

  const ar = appState.activeRace;
  if (!sim?.race || !sim?.pred?.trifecta?.length || !ar) {
    card.hidden = true;
    lastEvFormationState = null;
    renderJraAllocationPanel(null);
    clearJraOddsPoll();
    return;
  }

  const auto = activeJraAutoOdds(ar);
  const autoMap = auto?.map ?? null;
  const autoMeta = auto?.meta ?? null;
  const indexRow = activeJraOddsIndexRow(ar);
  const info = jraOddsScheduleInfo(ar, indexRow, autoMeta);
  const limit = appState.evLimit || 60;
  const wide = appState.evViewMode === "wide";
  const order = appState.evOrder;
  const orderName = wide ? "期待値" : TRIFECTA_ORDERS[order].name;
  const ranked = (wide ? rankWideEv : rankTopEvTrifectas)(sim.race.horses, sim.pred.trifecta, {
    autoOdds: autoMap,
    wideOdds: auto?.wide?.map,
    manualOdds: appState.ticketOdds,
    scratched: autoMeta?.lateScratched || [],
    limit,
    onlyPlusEv: appState.evOnlyPlus,
    order,
  });
  const official = Boolean(wide && auto?.wide);
  const blocks = wide ? [] : buildExactFormations(ranked.items, { order });
  const wakuByU = new Map(sim.race.horses.map(h => [h.u, h.w || 1]));
  // An automatic check redraws the same race. Keep the blocks the user has opened.
  const opened = new Set(lastEvFormationState?.race === sim.race
    ? [...bodyEl.querySelectorAll("details[open] .ev-form-notation")].map(el => el.textContent) : []);
  lastEvFormationState = { blocks, ranked, wide, official, orderName, race: sim.race, jyo: sim.jyo, date: ar.date, wakuByU };

  if (headingEl) {
    headingEl.textContent = wide ? `ワイド 期待値ランキング（${official ? "公式" : "推定"}オッズ）` : `3連単 ${orderName}の上位${limit}点`;
  }
  const orderEl = document.getElementById("jra-ev-order");
  if (orderEl) orderEl.hidden = wide;
  if (badgeEl) {
    badgeEl.textContent = ranked.hasAuto && ranked.hasManual
      ? "4分前＋手入力"
      : ranked.hasAuto
        ? info.badge
        : ranked.hasManual
          ? "手入力オッズ"
          : info.badge;
    badgeEl.className = `badge-soft ${autoMeta ? "baba-chip-soft" : (info.state === "imminent" ? "is-warn" : "")}`;
  }
  if (statusEl) {
    const bits = [info.message];
    if (ranked.totalWithOdds > 0) {
      bits.push(`EV≥1.00: ${ranked.plusCount.toLocaleString()} / ${ranked.totalWithOdds.toLocaleString()}通り`);
    }
    statusEl.textContent = bits.join(" ｜ ");
  }

  if (copyBtn) copyBtn.disabled = ranked.items.length === 0;

  if (summaryBarEl) {
    if (ranked.items.length > 0) {
      const sum = key => ranked.items.reduce((total, it) => total + it[key], 0);
      const topEv = Math.max(...ranked.items.map(it => it.ev));
      const chips = [
        wide
          ? `ワイド <strong>${ranked.items.length}点</strong>（的中確率2%以上）`
          : `抽出 <strong>${ranked.items.length}点</strong> → 厳密 <strong>${blocks.length}組</strong>（余剰0点）`,
        `最高EV <strong>${topEv.toFixed(2)}</strong> / 平均EV <strong>${(sum("ev") / ranked.items.length).toFixed(2)}</strong>`,
      ];
      // The past returns were measured with this forecast (win odds included) and the official odds.
      const measured = sim.pred.market?.odds && !ranked.hasManual;
      if (wide) {
        chips.push(official
          ? `公式オッズ${auto.wide.oddsUpdated ? ` ${esc(auto.wide.oddsUpdated)}現在` : ""}。EVは低いほうの倍率で計算`
          : "オッズは3連単からの推定。実際とは3割ほどずれることがあります",
        measured && official
          ? "過去の回収率 <strong>上位3点で約85%</strong>（10点で約81%、EV≥1.0の全部で約83%）"
          : "過去2,536レースでは、AIが人気より高く見た組を買っても回収率は約70%でした");
      } else {
        chips.push(`合計的中率 <strong>${(sum("prob") * 100).toFixed(2)}%</strong>`);
        const past = TRIFECTA_ORDERS[order];
        const other = TRIFECTA_ORDERS[order === "ev" ? "prob" : "ev"];
        const kind = appState.evOnlyPlus ? "plus" : "all";
        if (measured) chips.push(`過去の回収率 <strong>約${past[kind][limit]}%</strong>（${other.name}順は約${other[kind][limit]}%）`);
      }
      summaryBarEl.innerHTML = chips.map(chip => `<span class="meta-chip">${chip}</span>`).join("");
      summaryBarEl.hidden = false;
    } else {
      summaryBarEl.hidden = true;
      summaryBarEl.innerHTML = "";
    }
  }

  if (ranked.items.length === 0) {
    const emptyMsg = ranked.totalWithOdds > 0 && appState.evOnlyPlus
      ? `オッズ取得済みの ${ranked.totalWithOdds.toLocaleString()}通りの中に EV ≥ 1.0 の買い目がありません（「EV ≥ 1.0のみ」を解除すると上位${limit}通りを確認できます）。`
      : wide && autoMeta
        ? (official
          ? "的中確率2%以上の公式ワイド対象組がありません。"
          : "3連単オッズがそろっていないため、ワイドの推定を出せません。")
        : info.message;
    bodyEl.innerHTML = `<div class="ev-form-empty">${esc(emptyMsg)}</div>`;
  } else if (wide || appState.evViewMode === "list") {
    const pillFor = u => `<span class="waku-pill ev-form-pill w${wakuByU.get(u) || 1}">${u}</span>`;
    bodyEl.innerHTML = `<div class="ev-rank-grid">${ranked.items.map((item, idx) => {
      const plus = item.ev >= 1.0;
      const src = wide
        ? official
          ? srcPill("api", "4分前", "締切4分前の公式ワイドオッズ")
          : srcPill("manual", "推定", "締切4分前の3連単オッズから推定したワイドオッズ")
        : item.source === "manual"
          ? srcPill("manual", "手", "手入力オッズ")
          : srcPill("api", "4分前", "締切4分前公式オッズ");
      return `
        <div class="ev-rank-card ${plus ? "is-plus" : ""}">
          <span class="ev-rank-num">${idx + 1}</span>
          <div class="ev-rank-main">
            <div class="ev-rank-pills">
              ${pillFor(item.u1)}${pillFor(item.u2)}${wide ? "" : pillFor(item.u3)}
              <strong class="mono" style="font-size:12.5px;margin-left:2px;">${esc(item.code)}</strong>
              ${src}
            </div>
            <div class="ev-ticket-sub">確率 ${formatTriProb(item.prob)}（${item.probRank}位） · 理論 ${formatDecimalOdds(item.fairOdds)}倍</div>
          </div>
          <div class="ev-ticket-right">
            <span class="ev-ticket-ev ${plus ? "is-plus" : ""}">EV ${item.ev.toFixed(2)}</span>
            <span class="ev-ticket-odds">${wide && !official ? "約" : ""}${formatDecimalOdds(item.odds)}${item.oddsMax > item.odds ? `〜${formatDecimalOdds(item.oddsMax)}` : ""}倍</span>
          </div>
        </div>`;
    }).join("")}</div>`;
  } else {
    const pillsFor = arr => arr.map(u => `<span class="waku-pill ev-form-pill w${wakuByU.get(u) || 1}">${u}</span>`).join("");
    bodyEl.innerHTML = `<div class="ev-form-list">${blocks.map((blk, idx) => {
      const plus = blk.maxEv >= 1.0;
      const oddsBand = blk.minOdds === blk.maxOdds
        ? `${formatDecimalOdds(blk.minOdds)}倍`
        : `${formatDecimalOdds(blk.minOdds)}〜${formatDecimalOdds(blk.maxOdds)}倍`;
      return `
        <details class="ev-form-block ${plus ? "is-plus" : ""}" data-ev-block-idx="${idx}">
          <summary class="ev-form-summary">
            <div class="ev-form-top">
              <div class="ev-form-legs">
                <span class="ev-leg-group"><span class="ev-leg-lbl">1着</span>${pillsFor(blk.first)}</span>
                <span class="ev-leg-dash" aria-hidden="true">—</span>
                <span class="ev-leg-group"><span class="ev-leg-lbl">2着</span>${pillsFor(blk.second)}</span>
                <span class="ev-leg-dash" aria-hidden="true">—</span>
                <span class="ev-leg-group"><span class="ev-leg-lbl">3着</span>${pillsFor(blk.third)}</span>
              </div>
              <span class="ev-form-pts-wrap">
                <span class="ev-pts-badge">${blk.count}点</span>
                <span class="ev-chevron" aria-hidden="true">▾</span>
              </span>
            </div>
            <div class="ev-form-code-row">
              <span class="ev-form-notation mono">${esc(blk.display)}</span>
            </div>
            <div class="ev-form-metrics">
              <span>最大EV <strong class="ev-metric-strong">${blk.maxEv.toFixed(2)}</strong> / 平均EV <strong>${blk.avgEv.toFixed(2)}</strong></span>
              <span>合計確率 <strong>${formatTriProb(blk.totalProb)}</strong></span>
              <span>オッズ帯 ${oddsBand}</span>
            </div>
          </summary>
          <div class="ev-form-detail" data-ev-detail-slot></div>
        </details>`;
    }).join("")}</div>`;
    if (opened.size) bodyEl.querySelectorAll("details").forEach((d, i) => { d.open = opened.has(blocks[i].display); });
  }

  renderJraAllocationPanel(lastEvFormationState);
  card.hidden = false;
  scheduleJraOddsPoll(autoMeta);
}

let lastAllocResult = null;

function renderJraAllocationPanel(st = lastEvFormationState) {
  const panel = document.getElementById("jra-alloc-panel");
  const metaEl = document.getElementById("jra-alloc-summary-meta");
  const statsEl = document.getElementById("jra-alloc-stats");
  const rowsEl = document.getElementById("jra-alloc-rows");
  const copyBtn = document.getElementById("jra-alloc-copy-btn");
  if (!panel || !statsEl || !rowsEl) return;

  const items = st?.ranked?.items || [];
  if (!items.length) {
    panel.hidden = true;
    panel.open = false;
    statsEl.replaceChildren();
    rowsEl.replaceChildren();
    lastAllocResult = null;
    if (copyBtn) copyBtn.disabled = true;
    return;
  }

  panel.hidden = false;
  const maxN = appState.allocCount === "all" ? items.length : Math.min(items.length, Number(appState.allocCount) || 10);
  const sliced = items.slice(0, maxN);
  const alloc = allocateStake(sliced, appState.allocBudget, {
    mode: appState.allocMode,
    unit: 100,
    exclusive: !st.wide,
  });
  lastAllocResult = { alloc, st };

  if (metaEl) {
    const syn = alloc.syntheticOdds != null ? `合成 ${alloc.syntheticOdds.toFixed(2)}倍` : "";
    metaEl.textContent = alloc.selectedCount
      ? `${st.orderName}の上位${alloc.selectedCount}点 · 予算${alloc.budget.toLocaleString("ja-JP")}円${syn ? " · " + syn : ""}`
      : "予算100円以上で試算";
  }

  if (!panel.open) {
    statsEl.replaceChildren();
    rowsEl.replaceChildren();
    if (copyBtn) copyBtn.disabled = true;
    return;
  }

  if (copyBtn) copyBtn.disabled = alloc.allocations.length === 0;
  if (!alloc.allocations.length) {
    statsEl.innerHTML = "";
    rowsEl.innerHTML = `<div class="ev-form-empty">予算を100円以上に設定すると配分を試算します。</div>`;
    return;
  }

  const payRange = alloc.minPayout === alloc.maxPayout
    ? `${alloc.minPayout.toLocaleString("ja-JP")}円`
    : `${alloc.minPayout.toLocaleString("ja-JP")}〜${alloc.maxPayout.toLocaleString("ja-JP")}円`;
  const chips = [
    `<span class="meta-chip">投資計 <strong>${alloc.totalStake.toLocaleString("ja-JP")}円</strong>（${alloc.selectedCount}点${alloc.skippedCount ? ` / 予算都合で${alloc.skippedCount}点除外` : ""}）</span>`,
    alloc.syntheticOdds != null ? `<span class="meta-chip">合成オッズ <strong>${alloc.syntheticOdds.toFixed(2)}倍</strong></span>` : "",
    `<span class="meta-chip">${st.wide ? "払戻下限目安" : "的中時払戻"} <strong>${payRange}</strong></span>`,
    alloc.hitProb != null ? `<span class="meta-chip">合計確率 <strong>${(alloc.hitProb * 100).toFixed(2)}%</strong></span>` : "",
    `<span class="meta-chip">計算EV <strong>${alloc.expectedRoi.toFixed(2)}</strong></span>`,
  ].filter(Boolean);
  if (alloc.unallocated > 0) {
    chips.push(`<span class="meta-chip">端数残 ${alloc.unallocated.toLocaleString("ja-JP")}円</span>`);
  }
  statsEl.innerHTML = chips.join("");

  rowsEl.innerHTML = alloc.allocations.map(a => {
    const oddsTxt = st.wide && a.oddsMax > a.odds
      ? `${formatDecimalOdds(a.odds)}〜${formatDecimalOdds(a.oddsMax)}倍`
      : `${formatDecimalOdds(a.odds)}倍`;
    return `
      <div class="alloc-row">
        <div class="alloc-row-left">
          <strong class="mono">${esc(a.code)}</strong>
          <span class="ev-ticket-sub">${oddsTxt} · EV ${a.ev.toFixed(2)}</span>
        </div>
        <div class="alloc-row-right">
          <span class="alloc-stake">${a.stake.toLocaleString("ja-JP")}円</span>
          <span class="alloc-pay">${st.wide ? "下限" : "払戻"}${a.payout.toLocaleString("ja-JP")}円</span>
        </div>
      </div>`;
  }).join("");
}

let lastFeedRevisionCheck = 0;

async function loadWeightFeed(manual = false) {
  const now = Date.now();
  // On manual refresh always check the current publication. Keep passive checks inexpensive.
  if (manual || now - lastFeedRevisionCheck >= 5 * 60000) {
    lastFeedRevisionCheck = now;
    const revision = await publicRevision("jra-weights");
    if (revision) {
      const feed = await fetchJson(weightURL.replace("/jra-weights/", "/" + revision + "/"));
      if (feed?.date === jstDate() && feed.races && typeof feed.races === "object" && !Array.isArray(feed.races)) {
        return { feed, confirmed: true };
      }
    }
  }
  const feed = await fetchJson(weightURL + "?t=" + (manual ? now : Math.floor(now / 60000)), { cache: "no-store" });
  return { feed, confirmed: false };
}

let refreshing = false;
let checkingWeights = false;
let lastManualCheck = "";
const jstClock = ms => new Date(ms).toLocaleTimeString("ja-JP", {
  timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit",
});

function showRaceTimes(ar) {
  const {race, jyo, date, isPreset} = ar;
  const name = (JYO_NAMES[jyo] || jyo) + race.rno + "R";
  const status = document.getElementById("today-race-status");
  if (isPreset) {
    status.textContent = "過去重賞プリセット表示中（" + date + " " + name + "）";
    return;
  }
  const stamp = Date.parse(race.fetched_at);
  const info = [name + "（" + race.horses.length + "頭）", "出馬表 " + (TODAY?.updated_at || "—")];
  if (Number.isFinite(stamp)) {
    const day = jstDate(stamp);
    const prefix = day === jstDate() ? "" : day.slice(5).replace("-", "/") + " ";
    info.push("馬体重 " + officialCount(race) + "/" + race.horses.length + "頭・" + prefix + jstClock(stamp) + " 取得");
  }
  if (date === jstDate() && !race.result && raceStart(date, race) > Date.now() &&
      Date.now() - Date.parse(TODAY?.updated_at?.replace(" JST", "+09:00").replace(" ", "T")) >= 90 * 60000) {
    info.push("出馬表の更新待ち・馬体重は別配信");
  }
  if (TODAY?.waiting?.[date]) info.push("この日の残り" + TODAY.waiting[date] + "Rは枠順の確定後に追加");
  if (TODAY?.index_source === "cached_links") info.push("登録済みの公式リンクから再取得");
  if (Date.now() >= raceStart(date, race)) {
    if (race.result) info.push("結果確定 " + jstClock(Date.parse(race.resultAt || race.fetched_at)) + " 取得");
    else info.push(resultUnavailable ? "結果待ち・配信未確認" : "JRA公式結果待ち");
  }
  if (lastManualCheck) info.push(lastManualCheck);
  status.textContent = info.join(" ｜ ");
}
let lastWeightCheck = 0;
let lastCardCheck = 0;
let weightFetchFailed = false;

function currentRacecard(ar) {
  return TODAY?.days?.[ar.date]?.[ar.jyo]?.find(r => r.rid === ar.race.rid);
}

function showWeightStatus() {
  const ar = appState.activeRace;
  const panel = document.getElementById("weight-status");
  if (ar) showRaceTimes(ar);
  panel.hidden = !ar || ar.isPreset;
  if (panel.hidden) return;
  const { race, date } = ar;
  const total = race.horses.length;
  const count = officialCount(race);
  const complete = count === total;
  const remaining = raceStart(date, race) - Date.now();
  const ended = race.result || remaining <= 0;
  const manual = appState.weightOverrides.size;
  const parts = [];
  if (Number.isFinite(Date.parse(race.fetched_at))) {
    const time = new Date(race.fetched_at).toLocaleTimeString("ja-JP", {
      timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit",
    });
    const day = jstDate(Date.parse(race.fetched_at));
    const dayLabel = day === date ? "" : day.slice(5).replace("-", "/") + " ";
    parts.push("公式取得 " + dayLabel + time + " JST");
  }
  if (manual) parts.push("手入力 " + manual + "頭を優先");
  if (ended) parts.push("発走後の参考表示");
  else if (date !== jstDate()) parts.push("開催日に自動更新");
  else if (!Number.isFinite(remaining)) parts.push("発走時刻を確認中");
  else if (Date.parse(currentRacecard(ar)?.fetched_at) > (Date.parse(race.fetched_at) || 0)) {
    parts.push("入力を終えると更新を反映");
  } else if (remaining > 75 * 60000 && !complete) parts.push("発走75分前から自動確認");
  else if (weightFetchFailed) parts.push("通信エラー・自動で再試行");
  else if (!complete && (!race.fetched_at || Date.now() - Date.parse(race.fetched_at) > 10 * 60000)) {
    parts.push("当日データの更新待ち");
  } else parts.push("自動更新中");
  panel.classList.toggle("is-complete", complete);
  document.getElementById("weight-progress").textContent = "JRA公式馬体重　" + count + " / " + total + "頭";
  document.getElementById("weight-detail").textContent = parts.join("　·　");
  document.getElementById("weight-restore").hidden = !manual;
}

function applyLatestWeights() {
  const ar = appState.activeRace;
  if (!ar || ar.isPreset || appState.view !== "race" || document.hidden) return;
  // Wait for edits to finish before rebuilding any input or ticket table.
  if (document.activeElement?.matches("#view-race input")) return;
  const next = currentRacecard(ar);
  if (!next || next === ar.race) return;
  const changed = next.time !== ar.race.time || next.horses.length !== ar.race.horses.length ||
    next.horses.some((h, i) => h.hw !== ar.race.horses[i].hw || h.hwd !== ar.race.horses[i].hwd);
  if (!changed) {
    if (next.odds_at !== ar.race.odds_at) {
      // Only the win odds are new, so the race header and the open controls can stay.
      ar.race = next;
      clearJraBoardCache();
      renderRaceSimulation();
      renderJraCompareBoard();
      showToast("単勝オッズを更新しました");
    } else if (next.fetched_at !== ar.race.fetched_at) {
      ar.race.fetched_at = next.fetched_at;
      showWeightStatus();
    }
    return;
  }
  clearJraBoardCache();
  renderTodayRaceButtons(false);
  loadRaceIntoSimulator(next, ar.date, ar.jyo, false, { preserveOverrides: true });
  renderJraCompareBoard();
  if (next.horses.length !== ar.race.horses.length) showToast("取消・除外を反映し、再計算しました");
  else if (next.time !== ar.race.time) showToast("発走時刻を " + next.time + " に更新しました");
  else showToast("JRA公式の馬体重を更新しました");
}

async function checkWeights(force = false) {
  const ar = appState.activeRace;
  if (refreshing || document.hidden || appState.view !== "race" || !ar || ar.isPreset || ar.date !== jstDate()) return;
  showWeightStatus();
  const now = Date.now();
  if (checkingWeights || (!force && now - lastWeightCheck < 55000)) return;
  // A revised start may arrive a few minutes after the originally displayed time.
  if (ar.race.result || !(now < raceStart(ar.date, ar.race) + 15 * 60000)) return;
  checkingWeights = true;
  lastWeightCheck = now;
  try {
    const { feed } = await loadWeightFeed(force);
    weightFetchFailed = !feed?.races;
    updateWeights(TODAY, feed);
    applyLatestWeights();
    // If the fast file is delayed, also check the ordinary Pages racecards.
    const latest = currentRacecard(ar);
    const age = latest?.fetched_at ? now - Date.parse(latest.fetched_at) : Infinity;
    if (age > 10 * 60000 && now - lastCardCheck >= 5 * 60000 &&
        raceStart(ar.date, ar.race) - now <= 90 * 60000) {
      lastCardCheck = now;
      const today = await fetchJsonPayload("today_races", true);
      updateWeights(TODAY, cardWeights(today, ar.date));
      applyLatestWeights();
    }
  } finally {
    checkingWeights = false;
    showWeightStatus();
  }
}

/** JRA announces the weather and the going together, the evening before. Without them the going is only assumed. */
function goingHtml({ race, date, isPreset }) {
  const going = esc(appState.simCond || "良");
  const weather = race.wth ? " / " + esc(race.wth) : "";
  if (appState.manualCond) return `馬場：${going}${weather} ${srcPill("manual", "手", "手入力の馬場状態")}`;
  if (weather || isPreset) return `馬場：${going}${weather} ${srcPill("official", "公式", "JRA公式馬場状態")}`;
  return `馬場：${raceStart(date, race) > Date.now() ? "発表前" : "未取得"}（${going}で計算）`;
}

function loadRaceIntoSimulator(race, raceDate, jyo, isPreset, { preserveOverrides = false } = {}) {
  const prev = appState.activeRace;
  const sameRace = preserveOverrides && prev &&
    prev.date === raceDate && prev.jyo === jyo &&
    prev.race?.rid === race.rid && prev.race?.rno === race.rno && Boolean(prev.isPreset) === Boolean(isPreset);

  appState.activeRace = { race, date: raceDate, jyo, isPreset };
  if (sameRace) {
    if (!appState.manualCond) appState.simCond = race.cond || "良";
    const previousHorses = new Map(prev.race.horses.map(h => [h.u, h.hid || h.name]));
    const unchanged = new Set(race.horses.filter(h => previousHorses.get(h.u) === (h.hid || h.name)).map(h => h.u));
    for (const overrides of [appState.weightOverrides, appState.oddsOverrides]) {
      for (const u of overrides.keys()) if (!unchanged.has(u)) overrides.delete(u);
    }
    for (const key of appState.ticketOdds.keys()) {
      const horses = key.split(":")[1].split(/[-→]/).map(Number);
      if (horses.some(u => !unchanged.has(u))) appState.ticketOdds.delete(key);
    }
  } else {
    appState.simCond = race.cond || "良";
    appState.manualCond = false;
    appState.weightOverrides.clear();
    appState.oddsOverrides.clear();
    appState.ticketOdds.clear();
    loadJraOverrides(appState.activeRace);
    appState.trifectaHead = "all";
    appState.secondaryAxis = "all";
    appState.ticketEvFilter = "all";
    const allocPanel = document.getElementById("jra-alloc-panel");
    if (allocPanel) allocPanel.open = false;
    document.querySelectorAll("[data-jra-ev-filter]").forEach(b => {
      const act = b.dataset.jraEvFilter === "all";
      b.classList.toggle("is-active", act);
      b.setAttribute("aria-pressed", String(act));
    });
  }

  document.getElementById("sim-cond-select").value = appState.simCond;
  document.getElementById("quick-override-panel").hidden = false;

  // Populate trifecta head filter & secondary axis filter
  const headSel = document.getElementById("trifecta-head-filter");
  headSel.innerHTML = `<option value="all">全馬頭（TOP${appState.ticketLimit}）</option>` +
    race.horses.map(h => `<option value="${h.u}">1着 ${h.u}番 ${esc(h.name)}</option>`).join("");
  if (sameRace && [...headSel.options].some(o => o.value === String(appState.trifectaHead))) {
    headSel.value = String(appState.trifectaHead);
  } else {
    appState.trifectaHead = "all";
  }

  const axisSel = document.getElementById("secondary-axis-filter");
  if (axisSel) {
    axisSel.innerHTML = `<option value="all">全馬（TOP12）</option>` +
      race.horses.map(h => `<option value="${h.u}">軸 ${h.u}番 ${esc(h.name)}</option>`).join("");
    if (sameRace && [...axisSel.options].some(o => o.value === String(appState.secondaryAxis))) {
      axisSel.value = String(appState.secondaryAxis);
    } else {
      appState.secondaryAxis = "all";
    }
  }

  // Race summary bar (with Official JRA Live Cushion Value, Turf/Dirt Moisture %, Rail Course & Rain Note!)
  const jyoName = JYO_NAMES[jyo] || jyo;
  const surfCls = race.surf === "芝" ? "surf-turf" : (race.surf === "ダート" ? "surf-dirt" : "surf-obs");
  const baba = !isPreset ? TODAY?.baba?.[jyo] : null;
  const babaChips = [];
  if (baba?.course && race.surf === "芝") {
    babaChips.push(`<span class="badge-soft">${esc(baba.course)}</span>`);
  }
  if (baba?.cushion != null) {
    const diffStr = baba.cushion_diff != null
      ? ` (${baba.cushion_diff >= 0 ? "+" : ""}${baba.cushion_diff.toFixed(1)})`
      : "";
    const hardLbl = baba.cushion >= 10.0 ? "硬め" : (baba.cushion < 8.5 ? "軟らかめ" : "標準");
    const hardCls = baba.cushion >= 10.0 ? "baba-chip-hard" : (baba.cushion < 8.5 ? "baba-chip-soft" : "tide-chip");
    babaChips.push(`<span class="badge-soft ${hardCls}" title="${esc(baba.cushion_time || "JRA公式クッション値")}">クッション値 ${baba.cushion.toFixed(1)}${diffStr}・${hardLbl} ${srcPill("official", "公式", baba.cushion_time || "JRA公式発表")}</span>`);
  }
  if (race.surf === "ダート" && baba?.moist_d_g != null) {
    const m4 = baba.moist_d_4c != null ? ` / 4角${baba.moist_d_4c.toFixed(1)}%` : "";
    babaChips.push(`<span class="badge-soft tide-chip" title="${esc(baba.moist_time || "JRA公式含水率")}">ダ含水率 G${baba.moist_d_g.toFixed(1)}%${m4} ${srcPill("official", "公式", baba.moist_time || "JRA公式発表")}</span>`);
  } else if (baba?.moist_t_g != null || baba?.moisture != null) {
    const mg = baba.moist_t_g ?? baba.moisture;
    const m4 = baba.moist_t_4c != null ? ` / 4角${baba.moist_t_4c.toFixed(1)}%` : "";
    babaChips.push(`<span class="badge-soft tide-chip" title="${esc(baba.moist_time || "JRA公式含水率")}">芝含水率 G${mg.toFixed(1)}%${m4} ${srcPill("official", "公式", baba.moist_time || "JRA公式発表")}</span>`);
  }
  if (baba?.note) {
    babaChips.push(`<span class="badge-soft baba-chip-soft">${esc(baba.note.replace("測定時刻までの", ""))}</span>`);
  }

  const scratchedChip = race.scratched?.length
    ? `<span class="badge-soft is-danger" title="JRA公式出馬表の取消・除外馬（現行予測対象外）">取消・除外：${race.scratched.map(s => `${s.u ? s.u + "番" : ""}${esc(s.name)}(${esc(s.reason || s.status || "取消")})`).join("・")}</span>`
    : "";

  const extLinks = [];
  if (!isPreset) {
    extLinks.push(`<button type="button" id="jra-copy-race-url-btn" class="race-share-btn">レースURLコピー</button>`);
  }
  if (race.dcn) {
    extLinks.push(`<a class="ext-link-pill" target="_blank" rel="noopener noreferrer" href="https://www.jra.go.jp/JRADB/accessD.html?CNAME=${encodeURIComponent(race.dcn)}">JRA公式 出馬表 ↗</a>`);
  }
  if (race.result?.result_cname) {
    extLinks.push(`<a class="ext-link-pill" target="_blank" rel="noopener noreferrer" href="https://www.jra.go.jp/JRADB/accessS.html?CNAME=${encodeURIComponent(race.result.result_cname)}">JRA公式 結果 ↗</a>`);
  }
  extLinks.push(`<a class="ext-link-pill" target="_blank" rel="noopener noreferrer" href="https://www.jra.go.jp/keiba/baba/">JRA公式 馬場情報 ↗</a>`);

  const venueRaces = !isPreset ? (TODAY?.days?.[raceDate]?.[jyo] || []) : [];
  const curIdx = !isPreset ? venueRaces.findIndex(r => r.rno === race.rno) : -1;
  const prevIdx = curIdx > 0 ? curIdx - 1 : -1;
  const nextIdx = curIdx >= 0 && curIdx < venueRaces.length - 1 ? curIdx + 1 : -1;
  const stepHtml = venueRaces.length > 1 ? `
    <span class="race-step-group" role="group" aria-label="前後レース移動">
      <button type="button" class="race-step-btn" id="jra-prev-race-btn" ${prevIdx >= 0 ? "" : "disabled"} aria-label="前のレース">◀ 前R</button>
      <button type="button" class="race-step-btn" id="jra-next-race-btn" ${nextIdx >= 0 ? "" : "disabled"} aria-label="次のレース">次R ▶</button>
    </span>` : "";

  const sumEl = document.getElementById("today-race-summary");
  sumEl.hidden = false;
  sumEl.innerHTML = `
    <div class="race-summary-top">
      <div class="race-summary-title">
        <span>${esc(raceDate)} ${esc(jyoName)} ${race.rno}R</span>
        <span class="grade-pill gr-${esc(race.grade)}">${esc(race.grade)}</span>
        <span>${esc(race.title)}</span>
        ${stepHtml}
      </div>
      <div class="official-links">${extLinks.join("")}</div>
    </div>
    <div class="race-summary-meta num">
      <span class="surf-pill ${surfCls}">${esc(race.surf)}${race.dir ? "・" + esc(race.dir) : ""} ${race.dist}m</span>
      <span class="badge-soft" id="jra-cond-summary">${goingHtml(appState.activeRace)}</span>
      <span class="badge-soft">${race.horses.length}頭立て${race.time ? " · " + esc(race.time) + "発走" : ""}</span>
      ${race.prize ? `<span class="badge-soft">1着賞金 ${race.prize.toLocaleString()}万円</span>` : ""}
      ${race.wtc && /ハンデ/.test(race.wtc) ? `<span class="badge-soft baba-chip-hard">ハンデ戦</span>` : ""}
      ${scratchedChip}
      <span id="jra-upset-pill"></span>
      ${babaChips.join("")}
    </div>`;

  const stepTo = targetIdx => {
    if (targetIdx < 0 || !venueRaces[targetIdx]) return;
    appState.activePresetKey = null;
    appState.raceIdx = targetIdx;
    syncRaceButtonsActive();
    loadRaceIntoSimulator(venueRaces[targetIdx], raceDate, jyo, false);
  };
  const prevBtn = sumEl.querySelector("#jra-prev-race-btn");
  if (prevBtn) prevBtn.onclick = () => stepTo(prevIdx);
  const nextBtn = sumEl.querySelector("#jra-next-race-btn");
  if (nextBtn) nextBtn.onclick = () => stepTo(nextIdx);
  const shareBtn = sumEl.querySelector("#jra-copy-race-url-btn");
  if (shareBtn) {
    shareBtn.onclick = async () => {
      const url = new URL(window.location.href);
      url.searchParams.set("view", "race");
      url.searchParams.set("date", raceDate);
      url.searchParams.set("v", jyo);
      url.searchParams.set("r", String(race.rno));
      url.hash = "#race";
      window.history.replaceState(null, "", url.toString());
      try {
        await navigator.clipboard.writeText(url.toString());
        showToast(`${jyoName}${race.rno}R のURLをコピーしました`);
      } catch {
        showToast("レースURLをアドレスバーに反映しました");
      }
    };
  }

  syncRaceButtonsActive();
  showWeightStatus();
  clearJraOddsPoll();
  debouncedRaceSim.cancel();
  debouncedEvFormation.cancel();
  lastJraSim = null;
  if (appState.view !== "race") {
    viewDirty.race = true;
    return;
  }
  renderQuickWeightGrid();
  renderRaceSimulation();
  checkWeights();
  checkResults();
  if (!isPreset) refreshJraOdds({ force: false, silent: true });
}

function renderQuickWeightGrid() {
  const grid = document.getElementById("quick-weight-grid");
  const toggleBtn = document.getElementById("toggle-weights-btn");
  if (toggleBtn) {
    toggleBtn.setAttribute("aria-expanded", String(appState.showWeightGrid));
    toggleBtn.classList.toggle("is-active", appState.showWeightGrid);
    toggleBtn.textContent = appState.showWeightGrid ? "馬体重入力を閉じる" : "馬体重を手入力";
  }
  const ar = appState.activeRace;
  if (!ar) return;
  grid.hidden = !appState.showWeightGrid;
  if (!appState.showWeightGrid) return;

  grid.innerHTML = ar.race.horses.map(h => {
    const ov = appState.weightOverrides.get(h.u);
    const hasManual = ov && (ov.hw !== undefined || ov.hwd !== undefined);
    const { hw, hwd } = effectiveWeight(h, ov);
    const wtPill = hasManual
      ? srcPill("manual", "手", "手入力馬体重")
      : (h.hw != null ? srcPill("official", "公式", "JRA公式発表馬体重") : srcPill("missing", "未", "馬体重未発表"));
    return `
      <div class="qw-item">
        <div class="qw-top">
          <span class="waku-pill w${h.w}">${h.u}</span>
          <span class="qw-name">${esc(h.name)}</span>
          ${wtPill}
        </div>
        <div class="qw-inputs">
          <input type="number" inputmode="numeric" min="340" max="640" step="1" placeholder="馬体重" data-qw-hw="${h.u}" value="${hw ?? ""}" aria-label="${h.u}番 馬体重" />
          <input type="number" inputmode="numeric" min="-150" max="150" step="1" placeholder="増減" data-qw-hwd="${h.u}" value="${hwd ?? ""}" aria-label="${h.u}番 増減" />
        </div>
      </div>`;
  }).join("");
}

const JRA_VENUE_SET = new Set(["札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉"]);

function horseStyleMeta(snap) {
  if (!snap || !snap.h || snap.h[0] <= 0) return null;
  const rs = Number(snap.h[10] ?? 0.5);
  const fr = Number(snap.h[11] ?? 0.22);
  if (fr >= 0.52 || rs <= 0.16) return { lbl: "逃げ", cls: "st-nige" };
  if (rs <= 0.38 || fr >= 0.36) return { lbl: "先行", cls: "st-senko" };
  if (rs <= 0.68) return { lbl: "差し", cls: "st-sashi" };
  return { lbl: "追込", cls: "st-oikomi" };
}

function updateJraModeBadge(pred, hwCount, hwTotal) {
  showWeightStatus();
  const modeBadge = document.getElementById("race-model-mode");
  if (!modeBadge) return;
  if (pred.market) {
    const { odds } = pred.market;
    modeBadge.textContent = odds
      ? `オッズ込み（${odds.final ? "確定した単勝" : jstClock(odds.at) + "の単勝"}）`
      : "オッズ発表前（過去の人気から計算）";
    return;
  }
  const ver = MODEL?.version ?? 3;
  const gbLbl = pred.nTrees
    ? (pred.engine === "hybrid_ens3" ? `3シード残差GBDT ${pred.nTrees}木` : `残差GBDT ${pred.nTrees}木`)
    : "PL3 CondLogit";
  if (pred.mode === "live") {
    modeBadge.textContent = `v${ver} 直前モード（全${hwTotal}頭馬体重反映 · ${gbLbl}）`;
  } else if (hwCount > 0) {
    modeBadge.textContent = `v${ver} 出走表モード（馬体重 ${hwCount}/${hwTotal}頭・全頭揃いで直前切替 · ${gbLbl}）`;
  } else {
    modeBadge.textContent = `v${ver} 出走表モード（${gbLbl}）`;
  }
}

/** What the shown win chances are made of, in one sentence. */
function forecastNote(market, ar) {
  if (!market) return "オッズを使わないAI（TURFRATE v3）の勝率です。「予想実績」の成績はこの予想のものです。";
  const learned = "過去のレースの人気の付き方を学んだAI";
  const { odds } = market;
  if (!odds) return `単勝オッズの発表前なので、${learned}だけで計算しています。`;
  if (odds.final) return `確定した単勝オッズと${learned}を合わせた、発走後の再計算です。発走前の表示とは違います。`;
  const day = jstDate(odds.at);
  const when = (day === ar.date ? "" : day.slice(5).replace("-", "/") + " ") + jstClock(odds.at);
  const lead = odds.minutes >= 90 ? `発走の約${Math.round(odds.minutes / 60)}時間前`
    : odds.minutes >= 1 ? `発走の${Math.round(odds.minutes)}分前` : "発走の直前";
  return `${when}（${lead}）の単勝オッズと、${learned}を合わせた勝率です。`;
}

// 2,536 races from 2026-04-01 to 12-20, each predicted from earlier days only. See docs/turfrate-market.md.
const FORECAST_TEST = [
  ["1位の馬が勝つ", 27.7, 29.3], ["馬連 5点", 36.9, 40.8], ["ワイド 5点", 60.3, 62.7],
  ["3連複 10点", 33.9, 36.4], ["3連単 15点", 15.7, 18.0],
];

function forecastTestHtml() {
  return `<details class="forecast-test">
    <summary>的中率の検証</summary>
    <p class="section-sub">2026年4月〜12月20日の2,536レースを、その日より前のデータだけで予想し直した的中率です（オッズは不使用）。</p>
    <table class="num"><thead><tr><th>買い方（確率の高い順）</th><th>AIだけ</th><th>新しい計算</th></tr></thead>
    <tbody>${FORECAST_TEST.map(([name, before, after]) =>
      `<tr><td>${name}</td><td>${before.toFixed(1)}%</td><td><strong>${after.toFixed(1)}%</strong></td></tr>`).join("")}</tbody></table>
    <p class="section-sub">「オッズ込み」は、これに発走前のオッズを混ぜます。発走が近いほどオッズを重く見ます。当たりやすさの検証で、回収率が上がることを示すものではありません。</p>
  </details>`;
}

function formatHorseWeightHtml(h, hw, hwd, hasManualWt) {
  const wtTxt = hw != null ? `${hw}kg${hwd != null ? `(${hwd >= 0 ? "+" : ""}${hwd})` : ""}` : "未発表";
  const wtPill = hasManualWt
    ? srcPill("manual", "手", "手入力馬体重")
    : (h.hw != null ? srcPill("official", "公式", "JRA公式発表馬体重") : srcPill("missing", "未", "馬体重未発表"));
  return `体重：${esc(wtTxt)} ${wtPill}`;
}

function formatHorseEvHtml(ev) {
  if (ev == null) return `<span style="color:var(--ink-3);">—</span>`;
  const mult = ev / 100;
  const evCls = mult >= 1.1 ? "ev-pos" : (mult >= 0.85 ? "ev-mid" : "ev-neg");
  return `<span class="ev-badge ${evCls}" title="回収見込 ${ev.toFixed(0)}%">${mult.toFixed(2)}</span>`;
}

function sortedJraRows(rows) {
  const displayRows = rows.slice();
  if (appState.raceSort === "prob") displayRows.sort((a, b) => b.winP - a.winP);
  else if (appState.raceSort === "uma") displayRows.sort((a, b) => a.h.u - b.h.u);
  else if (appState.raceSort === "ev") displayRows.sort((a, b) => (b.ev ?? -1) - (a.ev ?? -1));
  return displayRows;
}

function reorderRunnerTable(sim) {
  if (!sim) return;
  const tbody = document.querySelector("#race-table-wrap tbody");
  if (!tbody) {
    renderRunnerTable(sim);
    return;
  }
  const byUma = new Map();
  for (const tr of tbody.children) {
    if (tr.dataset?.uma !== undefined) byUma.set(Number(tr.dataset.uma), tr);
  }
  if (byUma.size !== sim.rows.length) {
    renderRunnerTable(sim);
    return;
  }
  const frag = document.createDocumentFragment();
  for (const r of sortedJraRows(sim.rows)) {
    const tr = byUma.get(r.h.u);
    if (tr) frag.appendChild(tr);
  }
  tbody.appendChild(frag);
}

function renderRunnerTable(sim) {
  const { race, rows, eliteEloCut, maxWin, isMarketMode } = sim;
  const displayRows = sortedJraRows(rows);
  const markHtml = r => {
    if (r === 1) return `<span class="ai-mark mk-1" title="本命">◎</span>`;
    if (r === 2) return `<span class="ai-mark mk-2" title="対抗">○</span>`;
    if (r === 3) return `<span class="ai-mark mk-3" title="単穴">▲</span>`;
    if (r <= 5) return `<span class="ai-mark mk-4" title="連下">${r === 4 ? "△" : "☆"}</span>`;
    return `<span class="mono" style="color:var(--ink-3);font-size:11.5px;">${r}</span>`;
  };

  document.getElementById("race-table-wrap").innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>印</th>
          <th>馬番</th>
          <th>馬名 / 脚質・Elo / 騎手・血統・近走(地方/海外含)</th>
          <th class="r">${isMarketMode ? "1着率（オッズ込み）" : "AI 1着率"}</th>
          <th class="r">連対率</th>
          <th class="r">複勝率</th>
          <th class="r">理論単勝</th>
          <th class="r">単勝オッズ</th>
          <th class="r">期待値(EV)</th>
        </tr>
      </thead>
      <tbody>
        ${displayRows.map(r => {
          const { h } = r;
          const oddsPill = r.hasManualOdds
            ? srcPill("manual", "手", "手入力単勝オッズ")
            : (h.odds != null ? srcPill("official", "公式", "JRA公式単勝オッズ") : srcPill("missing", "未", "オッズ未発表"));
          const stMeta = horseStyleMeta(h.snap);
          const fChips = r.topFactors.map(f => {
            const up = f.val >= 0;
            const shortLbl = f.label.split("・")[0];
            return `<span class="factor-chip-mini ${up ? "is-up" : "is-down"}">${esc(shortLbl)}${up ? "+" : ""}${f.val.toFixed(2)}</span>`;
          }).join("");

          const hRuns = horseRuns(race?.rid, h);
          const runsHtml = (hRuns && hRuns.length)
            ? `<div class="horse-runs-row num">${hRuns.slice(0, 3).map((rn, idx) => {
                const finCls = rn.f === 1 ? "is-win" : (rn.f != null && rn.f <= 3 ? "is-podium" : "");
                const isNar = rn.v && !JRA_VENUE_SET.has(rn.v);
                const grTag = ["G1", "G2", "G3", "L"].includes(rn.gr) ? ` ${rn.gr}` : "";
                const l3Tag = rn.l3 != null ? ` 3F${rn.l3.toFixed(1)}` : "";
                const prefix = idx === 0 ? "前" : (idx === 1 ? "2" : "3");
                return `<span class="run-chip ${finCls}" title="${esc(rn.d)} ${esc(rn.v)} ${esc(rn.nm)} (${esc(rn.gr)}) ${rn.f ?? "-"}着/${rn.n}頭">${prefix}:${rn.f ?? "-"}着 <span class="${isNar ? "run-chip-nar" : ""}">${esc(rn.v)}</span>${rn.dist || ""}${esc(rn.sf || "")}${esc(grTag)}${l3Tag}</span>`;
              }).join("")}</div>`
            : "";

          const altSubHtml = r.altWinP != null
            ? `<span class="prob-alt-sub${isMarketMode && r.altWinP >= r.winP * 1.25 && r.altRank <= 5 ? " is-ai-higher" : ""}" title="${isMarketMode ? "AIだけ(v3)の参考順位・勝率" : "オッズ込みの参考順位・勝率"}">${r.altLabel} ${r.altRank}位 ${(r.altWinP * 100).toFixed(1)}%</span>`
            : "";

          return `
            <tr data-uma="${h.u}" class="${r.rank <= 3 ? "race-row-top" : ""}">
              <td>${markHtml(r.rank)}</td>
              <td><span class="waku-pill w${h.w || 1}">${h.u}</span></td>
              <td>
                <div class="horse-main-cell">
                  <div class="horse-name-row">
                    <strong>${esc(h.name)}</strong>
                    <span style="font-size:11.5px;color:var(--ink-2);">${esc(h.sex)}${h.age} · ${h.wt ?? "—"}kg</span>
                    ${stMeta ? `<span class="style-tag ${stMeta.cls}">${stMeta.lbl}</span>` : ""}
                    ${r.elo != null ? `<span class="elo-pill num ${r.elo >= eliteEloCut ? "is-elite" : ""}" title="対戦相手補正Elo指数">Elo ${r.elo}</span>` : ""}
                    ${h.rt != null ? `<span class="elo-pill num" title="JRA公式プレレーティング">R${h.rt}</span>` : ""}
                    ${h.blk ? `<span class="factor-chip-mini" title="ブリンカー着用">B</span>` : ""}
                    ${fChips}
                  </div>
                  <div class="horse-sub-row">
                    <span>騎手：<strong>${esc(h.j || "—")}</strong></span>
                    ${h.sire ? `<span>父：${esc(h.sire)}</span>` : ""}
                    <span>${esc(h.t)}${h.st ? "(" + esc(h.st) + ")" : ""}</span>
                    <span class="num" data-horse-wt="${h.u}">${formatHorseWeightHtml(h, r.hw, r.hwd, r.hasManualWt)}</span>
                    ${h.car ? `<span class="num">通算(${esc(h.car)})</span>` : ""}
                    ${h.pop ? `<span class="num">${h.pop}人気</span>` : ""}
                  </div>
                  ${runsHtml}
                </div>
              </td>
              <td class="r num">
                <div class="prob-bar-wrap">
                  <div class="prob-bar-track"><div class="prob-bar-fill" style="width:${(r.winP / maxWin * 100).toFixed(0)}%;"></div></div>
                  <strong>${(r.winP * 100).toFixed(1)}%</strong>
                </div>
                ${altSubHtml}
              </td>
              <td class="r num">${(r.t2P * 100).toFixed(1)}%</td>
              <td class="r num">${(r.t3P * 100).toFixed(1)}%</td>
              <td class="r num mono" style="color:var(--ink-2);">${formatOdds(r.winP)}</td>
              <td class="r num">
                <span class="odds-cell-wrap">
                  <input type="number" inputmode="decimal" step="0.1" min="1.0" class="odds-inline-input" data-horse-odds="${h.u}"
                    value="${r.liveOdds != null ? r.liveOdds : ""}" placeholder="オッズ" aria-label="${h.u}番 単勝オッズ" />
                  ${oddsPill}
                </span>
              </td>
              <td class="r num" data-horse-ev="${h.u}">
                ${formatHorseEvHtml(r.ev)}
              </td>
            </tr>`;
        }).join("")}
      </tbody>
    </table>`;
}

function handleHorseOddsEvent(inp, isCommit) {
  const sim = lastJraSim;
  if (!sim) return;
  const u = Number(inp.dataset.horseOdds);
  const v = inp.value === "" ? null : parseFloat(inp.value);
  if (v != null && Number.isFinite(v) && v >= 1) {
    appState.oddsOverrides.set(u, v);
  } else if (isCommit || inp.value === "") {
    appState.oddsOverrides.delete(u);
  } else {
    return;
  }
  saveJraOverrides();
  const r = sim.rows.find(x => x.h.u === u);
  if (!r) return;
  r.hasManualOdds = appState.oddsOverrides.has(u);
  r.liveOdds = r.hasManualOdds ? appState.oddsOverrides.get(u) : r.h.odds;
  r.ev = r.liveOdds != null && r.liveOdds > 0 ? r.winP * r.liveOdds * 100 : null;
  const evCell = document.querySelector(`[data-horse-ev="${u}"]`);
  if (evCell) evCell.innerHTML = formatHorseEvHtml(r.ev);
  const pill = inp.parentElement?.querySelector(".src-pill");
  if (pill) {
    pill.outerHTML = r.hasManualOdds
      ? srcPill("manual", "手", "手入力単勝オッズ")
      : (r.h.odds != null ? srcPill("official", "公式", "JRA公式単勝オッズ") : srcPill("missing", "未", "オッズ未発表"));
  }
  if (isCommit) {
    renderRaceTactics(sim.race, sim.jyo, sim.rows, sim.pred, sim.biases, sim.isPreset);
    if (appState.raceSort === "ev") reorderRunnerTable(sim);
  }
}

function handleQuickWeightEvent(inp, isCommit) {
  const ar = appState.activeRace;
  if (!ar) return;
  const u = Number(inp.dataset.qwHw || inp.dataset.qwHwd);
  if (!inp.validity.valid) return;
  const cur = appState.weightOverrides.get(u) || {};
  const val = inp.value === "" ? null : Number(inp.value);
  const key = inp.dataset.qwHw ? "hw" : "hwd";
  const prevVal = cur[key];
  const changed = val === null ? prevVal !== undefined : prevVal !== val;
  if (val === null) delete cur[key];
  else cur[key] = val;
  if (Object.keys(cur).length === 0) appState.weightOverrides.delete(u);
  else appState.weightOverrides.set(u, cur);
  saveJraOverrides();
  const h = ar.race.horses.find(x => x.u === u);
  const hasM = appState.weightOverrides.has(u);
  const pillSlot = inp.closest(".qw-item")?.querySelector(".src-pill");
  if (pillSlot) {
    pillSlot.outerHTML = hasM
      ? srcPill("manual", "手", "手入力馬体重")
      : (h?.hw != null ? srcPill("official", "公式", "JRA公式発表馬体重") : srcPill("missing", "未", "馬体重未発表"));
  }

  const ov = appState.weightOverrides.get(u);
  if (!h) return;
  const { hw, hwd } = effectiveWeight(h, ov);
  if (key === "hw") {
    inp.closest(".qw-item").querySelector("[data-qw-hwd]").value = hwd ?? "";
  }
  if (isCommit && inp.value === "") inp.value = (key === "hw" ? hw : hwd) ?? "";
  const sim = lastJraSim;
  if (sim && sim.race === ar.race && h) {
    const r = sim.rows.find(x => x.h.u === u);
    if (r) {
      r.hw = hw;
      r.hwd = hwd;
      r.hasManualWt = hasM;
    }
    const wtEl = document.querySelector(`[data-horse-wt="${u}"]`);
    if (wtEl) wtEl.innerHTML = formatHorseWeightHtml(h, hw, hwd, hasM);
    const n = ar.race.horses.length;
    let hwCount = 0;
    for (let i = 0; i < n; i++) {
      const hi = ar.race.horses[i];
      const ovi = appState.weightOverrides.get(hi.u);
      const hwi = ovi?.hw !== undefined ? ovi.hw : hi.hw;
      if (hwi != null && hwi >= 340 && hwi <= 640) hwCount++;
    }
    // Fast-path: predictRace uses PRE mode identically whenever hwCount < n.
    if (sim.pred.mode === "pre" && hwCount < n) {
      debouncedRaceSim.cancel();
      sim.hwCount = hwCount;
      updateJraModeBadge(sim.pred, hwCount, n);
      return;
    }
  }
  if (isCommit) {
    if (debouncedRaceSim.isPending() || changed) renderRaceSimulation();
  } else if (changed) {
    debouncedRaceSim();
  }
}

function renderRaceSimulation() {
  debouncedRaceSim.cancel();
  const ar = appState.activeRace;
  if (!ar || !MODEL) {
    document.getElementById("race-forecast-summary").hidden = true;
    return;
  }
  const { race, jyo } = ar;
  const { raceCtx, entries, snaps, biases } = buildJraRaceInputs(race, ar.date, jyo, ar.isPreset, {
    cond: appState.simCond,
    weightOverrides: appState.weightOverrides,
  });

  const model = predictRace(MODEL, raceCtx, entries, snaps, true);
  const market = ar.isPreset ? null : marketForecast(race, ar.date);
  const pred = market && appState.forecast === "market" ? { ...model, ...market, market } : model;
  const condSum = document.getElementById("jra-cond-summary");
  if (condSum) condSum.innerHTML = goingHtml(appState.activeRace);
  const hwCount = pred.hwCount ?? 0;
  const hwTotal = pred.hwTotal ?? race.horses.length;
  updateJraModeBadge(pred, hwCount, hwTotal);

  // Calibrated Upset Meter (波乱度メーター) from 1-max(P) & normalized entropy
  const nH = Math.max(2, pred.win.length);
  const maxWinP = Math.max(...pred.win);
  const ent = -pred.win.reduce((s, p) => s + (p > 1e-12 ? p * Math.log(p) : 0), 0) / Math.log(nH);
  const upsetPct = Math.round(Math.max(1, Math.min(99, (1 - maxWinP) * 100)));
  const upsetTone = maxWinP >= 0.30 ? "is-up" : (maxWinP >= 0.22 ? "is-teal" : (maxWinP >= 0.16 ? "is-warn" : "is-danger"));
  const upsetLbl = maxWinP >= 0.30 ? "堅め" : (maxWinP >= 0.22 ? "標準" : (maxWinP >= 0.16 ? "やや波乱" : "波乱注意"));
  const upsetEl = document.getElementById("jra-upset-pill");
  if (upsetEl) {
    upsetEl.className = `upset-pill ${upsetTone}`;
    upsetEl.title = `1位予測 ${(maxWinP * 100).toFixed(1)}% / 混戦度エントロピー ${(ent * 100).toFixed(0)}%（波乱度 = 100% − 1位勝率）`;
    upsetEl.textContent = `波乱度 ${upsetPct}%・${upsetLbl}`;
  }

  const rankedIdx = race.horses.map((_, i) => i).sort((a, b) => pred.win[b] - pred.win[a]);
  const rankOf = new Map();
  rankedIdx.forEach((idx, r) => rankOf.set(idx, r + 1));

  const isMarketMode = Boolean(pred.market);
  const altWinArr = market ? (isMarketMode ? model.win : market.win) : null;
  const altRankOf = new Map();
  if (altWinArr) {
    race.horses.map((_, i) => i)
      .sort((a, b) => altWinArr[b] - altWinArr[a])
      .forEach((idx, r) => altRankOf.set(idx, r + 1));
  }
  const altLabel = isMarketMode ? "AI" : "混";

  // Identify top-3 Elo cutoff for badge highlight
  const elosAll = race.horses.map(h => (h.snap?.h?.[0] > 0 && h.snap.h.length > 16) ? Math.round(1500 + h.snap.h[16] * 100) : null);
  const sortedElos = elosAll.filter(v => v != null).sort((a, b) => b - a);
  const eliteEloCut = sortedElos[Math.min(2, Math.max(0, sortedElos.length - 1))] ?? 9999;

  const rows = race.horses.map((h, i) => {
    const winP = pred.win[i];
    const t2P = pred.top2[i];
    const t3P = pred.top3[i];
    const altWinP = altWinArr ? altWinArr[i] : null;
    const altRank = altWinArr ? altRankOf.get(i) : null;
    const hasManualOdds = appState.oddsOverrides.has(h.u);
    const liveOdds = hasManualOdds ? appState.oddsOverrides.get(h.u) : h.odds;
    const ev = liveOdds != null && liveOdds > 0 ? winP * liveOdds * 100 : null;
    const sortedF = pred.factors[i].slice().sort((a, b) => Math.abs(b.val) - Math.abs(a.val));
    const ov = appState.weightOverrides.get(h.u);
    const hasManualWt = Boolean(ov && (ov.hw !== undefined || ov.hwd !== undefined));
    const { hw, hwd } = effectiveWeight(h, ov);
    const elo = elosAll[i];
    const peakSp = (h.snap?.h?.[0] > 0 && h.snap.h.length > 20) ? Number(h.snap.h[20]) : null;
    const bounceG = (h.snap?.tr && h.snap.tr.length > 9) ? Number(h.snap.tr[9]) : 0;
    return {
      h, i, rank: rankOf.get(i), winP, t2P, t3P, altWinP, altRank, altLabel,
      liveOdds, hasManualOdds, ev, topFactors: sortedF.slice(0, 2), hw, hwd, hasManualWt, elo, peakSp, bounceG,
    };
  });

  const maxWin = Math.max(0.05, ...rows.map(r => r.winP));
  lastJraSim = { race, jyo, isPreset: ar.isPreset, biases, pred, rows, eliteEloCut, maxWin, hwCount, hwTotal, isMarketMode };
  viewDirty.race = false;

  const summary = document.getElementById("race-forecast-summary");
  const [first, second] = rankedIdx;
  if (second !== undefined && pred.trifecta.length >= 15) {
    const mass = pred.trifecta.slice(0, 15).reduce((sum, [, , , p]) => sum + p, 0);
    const percent = p => (100 * p).toFixed(1) + "%";
    const manual = rows.some(r => r.hasManualWt) || appState.manualCond;
    const choice = (key, label) => `<button type="button" class="seg-btn ${appState.forecast === key ? "is-active" : ""}"
      data-forecast="${key}" aria-pressed="${appState.forecast === key}">${label}</button>`;
    // An update must not close the table that is being read or take the focus away.
    const testOpen = Boolean(summary.querySelector(".forecast-test[open]"));
    const focused = summary.contains(document.activeElement) ? document.activeElement : null;
    summary.innerHTML = `
      <div class="section-heading"><h2>予想の要点</h2>${market ? `
        <div class="seg-tabs" role="group" aria-label="予想の計算方法">${choice("market", "オッズ込み")}${choice("model", "AIだけ")}</div>` : ""}
      </div>
      <div class="meta-strip num">
        <span class="meta-chip">${race.horses[first].u}番 ${esc(race.horses[first].name)} <strong>${percent(pred.win[first])}</strong></span>
        <span class="meta-chip">2番手との差 <strong>${((pred.win[first] - pred.win[second]) * 100).toFixed(1)}pt</strong></span>
        <span class="meta-chip">標準 TOP15 <strong>${percent(mass)}</strong></span>
        <span class="meta-chip">15点すべて外れる確率 <strong>${percent(1 - mass)}</strong></span>
      </div>
      <p class="section-sub">馬体重 ${hwCount}/${hwTotal}頭${manual ? " ／ 手入力あり" : ""}${race.result ? " ／ 確定後の再計算" : ""}${race.scratched?.length ? " ／ 取消・除外あり" : ""}。確率上位15点、表示フィルター適用前。</p>
      ${market ? `<p class="section-sub">${forecastNote(pred.market, ar)}${pred.market && (appState.manualCond || rows.some(r => r.hasManualWt))
        ? "手入力した馬場・馬体重は「AIだけ」に反映します。" : ""}</p>${forecastTestHtml()}` : ""}`;
    if (testOpen) summary.querySelector(".forecast-test")?.setAttribute("open", "");
    if (focused) {
      summary.querySelector(focused.dataset.forecast ? `[data-forecast="${focused.dataset.forecast}"]` : ".forecast-test summary")
        ?.focus({ preventScroll: true });
    }
    summary.hidden = false;
  } else {
    summary.hidden = true;
  }

  renderJraEvFormationCard(lastJraSim);
  renderRaceTactics(race, jyo, rows, pred, biases, ar.isPreset);
  renderRaceResultReview(race, rows, pred);
  renderRunnerTable(lastJraSim);
  renderTicketGrids(race, pred);
}

// Compute causal same-day track bias from earlier finished races merged via live-results.
function computeLiveDayBias(race, jyo, date) {
  const venueRaces = TODAY?.days?.[date]?.[jyo];
  if (!Array.isArray(venueRaces)) return null;
  let n = 0, in_w = 0, out_w = 0, fr_w = 0, cl_w = 0;
  for (const r of venueRaces) {
    if (r.rno >= race.rno || r.surf !== race.surf || !r.result?.podium?.length) continue;
    const winners = r.result.podium.filter(p => p.fin === 1);
    if (!winners.length) continue;
    n++;
    for (const w of winners) {
      const h = (r.horses || []).find(x => x.u === w.u);
      if (!h) continue;
      if (h.w >= 1 && h.w <= 3) in_w++;
      else if (h.w >= 6 && h.w <= 8) out_w++;
      const style = horseStyleMeta(h.snap);
      if (style?.cls === "st-nige" || style?.cls === "st-senko") fr_w++;
      else if (style?.cls === "st-sashi" || style?.cls === "st-oikomi") cl_w++;
    }
  }
  return n > 0 ? { n, in_w, out_w, fr_w, cl_w, live: true } : null;
}

function renderRaceTactics(race, jyo, rows, pred, biases, isPreset) {
  const panel = document.getElementById("race-tactics-panel");
  const frontCount = rows.filter(r => (r.h.snap?.h?.[11] ?? 0.22) >= 0.42).length;
  const frontNames = rows
    .filter(r => (r.h.snap?.h?.[11] ?? 0.22) >= 0.42)
    .sort((a, b) => (b.h.snap?.h?.[11] ?? 0) - (a.h.snap?.h?.[11] ?? 0))
    .slice(0, 4)
    .map(r => `${r.h.u}番${r.h.name}`);

  let paceLabel = "平均ペース想定";
  let paceTone = "is-teal";
  if (frontCount <= 1) {
    paceLabel = "スロー・単騎逃げ警戒";
    paceTone = "is-warn";
  } else if (frontCount >= 4) {
    paceLabel = "ハイペース・差し決着警戒";
    paceTone = "is-danger";
  }

  const byRank = rows.slice().sort((a, b) => a.rank - b.rank);
  const top1 = byRank[0];
  const top2 = byRank[1];
  const top3 = byRank[2];
  const top4 = byRank[3];
  const valuePicks = rows.filter(r => r.ev != null && r.ev >= 112 && r.winP >= 0.04).sort((a, b) => b.ev - a.ev).slice(0, 3);
  const bouncePicks = rows.filter(r => r.bounceG >= 0.22 && r.h.snap?.h?.[0] > 0).sort((a, b) => b.bounceG - a.bounceG).slice(0, 2);
  const topElo = rows.filter(r => r.elo != null).sort((a, b) => b.elo - a.elo)[0];
  const topPeakSp = rows.filter(r => r.peakSp != null && r.peakSp > 0.2).sort((a, b) => b.peakSp - a.peakSp)[0];

  const alerts = [
    `<span class="alert-pill ${paceTone}">${paceLabel}（先行型 ${frontCount}頭）</span>`,
  ];
  if (top1.winP >= 0.26) {
    alerts.push(`<span class="alert-pill is-up">軸信頼度高：◎${top1.h.u}番 ${esc(top1.h.name)}（${(top1.winP * 100).toFixed(1)}%）</span>`);
  } else if (top1.winP <= 0.16) {
    alerts.push(`<span class="alert-pill is-warn">混戦・波乱警戒（1位勝率 ${(top1.winP * 100).toFixed(1)}%）</span>`);
  }
  if (biases[0] > 0.12) alerts.push(`<span class="alert-pill is-teal">内枠有利コース</span>`);
  else if (biases[2] > 0.12) alerts.push(`<span class="alert-pill is-teal">外枠有利コース</span>`);
  if (appState.simCond === "重" || appState.simCond === "不良") {
    alerts.push(`<span class="alert-pill is-danger">道悪（${esc(appState.simCond)}）：血統・パワー適性重視</span>`);
  }
  if (valuePicks.length) {
    alerts.push(`<span class="alert-pill is-up">単勝EV 1.12超：${valuePicks.map(v => `${v.h.u}番(EV ${(v.ev / 100).toFixed(2)})`).join("・")}</span>`);
  }

  // Same-day causal track bias text (prefer fresher live results from jra-results when available)
  const liveDb = !isPreset && appState.activeRace?.date ? computeLiveDayBias(race, jyo, appState.activeRace.date) : null;
  const db = (liveDb && liveDb.n >= (race.day_bias?.n || 0)) ? liveDb : race.day_bias;
  let dayBiasHtml = "";
  if (db && db.n > 0) {
    const wakuLean = db.in_w > db.out_w ? "内枠寄り" : (db.out_w > db.in_w ? "外枠寄り" : "枠フラット");
    const styleLean = db.fr_w > db.cl_w ? "先行有利" : (db.cl_w > db.fr_w ? "差し優勢" : "脚質互角");
    const liveTag = db.live ? ` ${srcPill("api", "速報", "確定結果配信からリアルタイム集計")}` : "";
    dayBiasHtml = `<div style="margin-top:4px;padding-top:4px;border-top:1px dashed var(--border);" class="num"><strong>当日${esc(race.surf)}傾向</strong>（先行${db.n}R済）${liveTag}：内1-3枠 ${db.in_w}勝 / 外6-8枠 ${db.out_w}勝（${wakuLean}）・逃げ先行 ${db.fr_w}勝 / 差し追込 ${db.cl_w}勝（${styleLean}）</div>`;
  } else {
    const baba = !isPreset ? TODAY?.baba?.[jyo] : null;
    if (baba?.cushion != null) {
      const cNote = baba.cushion >= 10.0
        ? "高速・時計が出やすい硬め馬場（スピード・先行力有利）"
        : (baba.cushion < 8.5 ? "タフ・力要る軟らかめ馬場（パワー・差し警戒）" : "標準クッション値（実力・展開通り）");
      dayBiasHtml = `<div style="margin-top:4px;padding-top:4px;border-top:1px dashed var(--border);"><strong>馬場傾向</strong>：クッション値 ${baba.cushion.toFixed(1)} → ${cNote}</div>`;
    }
  }

  // Compute Recommended Ticket Portfolio (Quinella prob of ◎-○▲△ & Trio prob)
  const qSum = [top2, top3, top4].filter(Boolean).reduce((acc, r) => {
    const found = pred.quinella.find(([a, b]) => (a === top1.i && b === r.i) || (b === top1.i && a === r.i));
    return acc + (found ? found[2] : 0);
  }, 0);
  const top5IdxSet = new Set(byRank.slice(0, 5).map(r => r.i));
  const trioBoxProb = pred.trio.filter(([a, b, c]) => top5IdxSet.has(a) && top5IdxSet.has(b) && top5IdxSet.has(c))
    .reduce((s, x) => s + x[3], 0);
  const partnerList = [top2, top3, top4].filter(Boolean).map(r => `${r.h.u}番`).join("・");
  const top5Umas = byRank.slice(0, 5).map(r => r.h.u).join("-");

  const c = courseById.get(jyo);
  panel.innerHTML = `
    <div class="section-heading" style="margin-bottom:0;">
      <h2>展開・当日馬場バイアス ＆ AI推奨買い目ポートフォリオ</h2>
      <span class="section-sub">${c ? esc(c.name) + "競馬場 · " + esc(c.note) : ""}</span>
    </div>
    <div class="tactics-alerts">${alerts.join("")}</div>
    <div class="tactics-grid-3">
      <div class="tactics-box">
        <div class="tactics-box-title">先行勢力 ＆ 当日馬場バイアス</div>
        <div>${frontNames.length ? esc(frontNames.join(" / ")) : "明確な逃げ馬不在（スロー濃厚・先行抜け出し注意）"}</div>
        ${dayBiasHtml}
      </div>
      <div class="tactics-box">
        <div class="tactics-box-title">AI推奨買い目・期待値ポートフォリオ</div>
        <div class="portfolio-list num">
          <div class="portfolio-row">
            <span class="portfolio-tag">馬連本線</span>
            <span>◎${top1.h.u} − ${partnerList}（3点 / 理論的中 <strong>${(qSum * 100).toFixed(1)}%</strong>）</span>
          </div>
          <div class="portfolio-row">
            <span class="portfolio-tag is-sub">3連複BOX</span>
            <span>上位5頭 ${top5Umas}（10点 / 理論的中 <strong>${(trioBoxProb * 100).toFixed(1)}%</strong>）</span>
          </div>
          <div class="portfolio-row">
            <span class="portfolio-tag is-ev">単勝+EV</span>
            <span>${valuePicks.length
              ? valuePicks.map(v => `<strong>${v.h.u}番${esc(v.h.name.slice(0, 6))}</strong>(EV ${(v.ev / 100).toFixed(2)})`).join(" / ")
              : "オッズ均衡（各馬オッズ入力で自動抽出）"}</span>
          </div>
        </div>
      </div>
      <div class="tactics-box">
        <div class="tactics-box-title">Elo・スピード首位 ＆ 巻き返し警戒馬</div>
        <div class="portfolio-list num">
          ${topElo ? `<div><strong>Elo指数1位</strong>：${topElo.h.u}番 ${esc(topElo.h.name)}（Elo ${topElo.elo}）</div>` : ""}
          ${topPeakSp ? `<div><strong>最高スピード</strong>：${topPeakSp.h.u}番 ${esc(topPeakSp.h.name)}（指数 +${topPeakSp.peakSp.toFixed(2)}）</div>` : ""}
          <div><strong>前走人気裏切り巻き返し</strong>：${bouncePicks.length
            ? bouncePicks.map(b => `<strong>${b.h.u}番${esc(b.h.name)}</strong>`).join(" / ")
            : "該当なし（実力通り決着傾向）"}</div>
        </div>
      </div>
    </div>`;
  panel.hidden = false;
}

function renderRaceResultReview(race, rows, pred) {
  const card = document.getElementById("race-result-review");
  if (!race.result || !race.result.podium?.length) {
    card.hidden = true;
    return;
  }
  const { podium, payouts } = race.result;
  const uToRow = new Map(rows.map(r => [r.h.u, r]));
  const winners = podium.filter(p => p.fin === 1);
  const winList = winners.length ? winners : [podium[0]];
  const isDeadHeat = podium.length > 3 || winList.length > 1 || new Set(podium.map(p => p.fin)).size < podium.length;
  const wRows = winList.map(w => ({ w, row: uToRow.get(w.u) }));
  const bestRank = Math.min(...wRows.map(x => x.row?.rank ?? 999));

  // Support multiple official 3連単 combinations on dead heats
  const triKeys = [];
  if (payouts?.["3連単"]?.length) {
    for (const p of payouts["3連単"]) {
      const nums = String(p.c || "").match(/\d+/g)?.map(Number);
      if (nums && nums.length === 3) triKeys.push(nums);
    }
  }
  if (!triKeys.length && !isDeadHeat && podium.length === 3) {
    triKeys.push([podium[0].u, podium[1].u, podium[2].u]);
  }
  const triChecks = triKeys.map(([u1, u2, u3]) => {
    const rank = pred.trifecta.findIndex(([a, b, c]) =>
      race.horses[a].u === u1 && race.horses[b].u === u2 && race.horses[c].u === u3
    ) + 1;
    return `<strong>${u1}-${u2}-${u3}</strong>：<strong>${rank > 0 ? rank + "位" : "圏外"}</strong>`;
  });

  const payChips = ["単勝", "馬連", "馬単", "3連複", "3連単"]
    .filter(k => payouts?.[k]?.length)
    .flatMap(k => payouts[k].map(p =>
      `<span class="badge-soft num">${k} ${esc(p.c)} <strong>${p.p.toLocaleString()}円</strong>${p.pop ? ` (${p.pop}人気)` : ""}</span>`
    )).join("");

  const hitBadge = bestRank === 1
    ? `<span class="alert-pill is-up">再計算で1位</span>`
    : (bestRank <= 3
      ? `<span class="alert-pill is-teal">再計算で上位3頭（${bestRank}位）</span>`
      : `<span class="alert-pill is-warn">再計算で${bestRank < 999 ? bestRank + "位" : "順位不明"}</span>`);
  const dhBadge = isDeadHeat ? `<span class="badge-soft is-warn">同着あり</span>` : "";

  card.innerHTML = `
    <div class="section-heading">
      <h2>確定結果 ＆ 現在の条件での再計算</h2>
      <div class="combo-toolbar">${dhBadge}${hitBadge}</div>
    </div>
    <div class="result-podium num">
      ${podium.map(p => `
        <span class="podium-item">
          <strong>${p.fin}着</strong>
          <span class="waku-pill w${p.w || 1}">${p.u}</span>
          <strong>${esc(p.name)}</strong>
          <span style="color:var(--ink-2);font-size:12px;">(${esc(p.j || "—")}${p.pop ? ` · ${p.pop}人気` : ""})</span>
        </span>`).join("")}
    </div>
    ${!payouts?.["3連単"]?.length ? '<p class="section-sub">3連単の公式払戻は確認待ちです。</p>' : ""}
    <div class="result-payouts">${payChips}</div>
    <div class="result-model-check num">
      ${wRows.map(({ w, row }) => `<div>1着馬 <strong>${w.u}番 ${esc(w.name)}</strong> の再計算順位：<strong>${row?.rank ?? "—"}位</strong>（予測勝率 ${row ? (row.winP * 100).toFixed(1) : "—"}% / 複勝率 ${row ? (row.t3P * 100).toFixed(1) : "—"}%）</div>`).join("")}
      <div>3連単AI順位（全${pred.trifecta.length.toLocaleString()}通り中）：${triChecks.join(" / ")}</div>
    </div>`;
  card.hidden = false;
}

function filterSurvivingRows(horses, source, lateScratched) {
  if (!lateScratched?.length) return { rows: source, scale: 1, renormalized: false };
  const scrSet = new Set(lateScratched);
  if (!horses.some(h => scrSet.has(h.u))) return { rows: source, scale: 1, renormalized: false };
  const rows = [];
  let mass = 0;
  for (let i = 0; i < source.length; i++) {
    const r = source[i];
    const k = r.length - 1;
    let skip = false;
    for (let j = 0; j < k; j++) {
      if (scrSet.has(horses[r[j]]?.u)) { skip = true; break; }
    }
    if (skip) continue;
    mass += r[k];
    rows.push(r);
  }
  const renormalized = mass > 0 && Math.abs(mass - 1) > 1e-12;
  return { rows, scale: renormalized ? (1 / mass) : 1, renormalized };
}

let lastSecondaryState = null;

function updateJraEvFilterBadges(sim = lastJraSim) {
  const ticketOdds = appState.ticketOdds;
  const clearBtn = document.getElementById("jra-clear-ev-btn");
  if (clearBtn) clearBtn.hidden = ticketOdds.size === 0;
  const auto = activeJraAutoOdds();
  const auto3tMap = auto?.map ?? null;
  const lateScratched = auto?.meta?.lateScratched || [];
  let entered = 0;
  let plus = 0;
  if (sim?.race && sim?.pred) {
    if (auto3tMap) {
      if (lastEvFormationState?.race === sim.race && !lastEvFormationState.wide && !debouncedEvFormation.isPending()) {
        entered = lastEvFormationState.ranked.totalWithOdds;
        plus = lastEvFormationState.ranked.plusCount;
      } else {
        const ranked = rankTopEvTrifectas(sim.race.horses, sim.pred.trifecta, {
          autoOdds: auto3tMap,
          manualOdds: ticketOdds,
          scratched: lateScratched,
          limit: 0,
        });
        entered = ranked.totalWithOdds;
        plus = ranked.plusCount;
      }
    } else if (ticketOdds.size > 0) {
      const quoted = quotedTickets(sim.race.horses, sim.pred, ticketOdds, sim.pred.trifecta);
      entered = quoted.length;
      plus = quoted.filter(x => x.ev >= 1.0).length;
    }
  }
  const enteredBtn = document.querySelector('[data-jra-ev-filter="entered"]');
  if (enteredBtn) {
    enteredBtn.textContent = auto3tMap
      ? (entered > 0 ? `オッズあり (${entered.toLocaleString()})` : "オッズあり")
      : (entered > 0 ? `入力済 (${entered})` : "入力済");
  }
  const plusBtn = document.querySelector('[data-jra-ev-filter="plus"]');
  if (plusBtn) plusBtn.textContent = plus > 0 ? `EV≥1.0 (${plus.toLocaleString()})` : "EV≥1.0";
}

function renderTicketGrids(race, pred, { trifecta = true, secondary = true } = {}) {
  const horses = race.horses;
  const head = appState.trifectaHead;
  const headNum = head === "all" ? null : Number(head);
  const evFilter = appState.ticketEvFilter;
  const ticketOdds = appState.ticketOdds;
  const auto = activeJraAutoOdds();
  const auto3tMap = auto?.map ?? null;
  const autoWideMap = auto?.wide?.map ?? null;
  const lateScratched = auto?.meta?.lateScratched || [];
  const limit = JRA_TICKET_LIMITS.includes(appState.ticketLimit) ? appState.ticketLimit : 15;

  const renderTicketItem = ({ code, prob, key }) => {
    const manualOdds = ticketOdds.get(key);
    const autoOdds = manualOdds == null
      ? (key.startsWith("3t:") ? auto3tMap?.get(code) : (key.startsWith("w:") ? autoWideMap?.get(code)?.[0] : null))
      : null;
    const effOdds = manualOdds != null ? manualOdds : autoOdds;
    const evMult = effOdds != null ? prob * effOdds : null;
    const evCls = evMult == null ? "" : (evMult >= 1.0 ? "is-up" : "is-down");
    const pill = manualOdds != null
      ? srcPill("manual", "手", "手入力オッズ")
      : (autoOdds != null ? srcPill("api", "4分前", key.startsWith("w:") ? "締切4分前の公式ワイド下限オッズ" : "締切4分前公式オッズ") : "");
    const placeholder = autoOdds != null ? autoOdds.toFixed(1) : "実オッズ";
    return `
      <div class="combo-item has-ev">
        <span class="combo-code mono">${esc(code)}</span>
        <span class="num">
          <span class="combo-prob">${(prob * 100).toFixed(2)}%</span>
          <span class="combo-odds">理論 ${formatOdds(prob)}倍</span>
        </span>
        <label class="ev-control ${evMult != null && evMult >= 1.0 ? "has-value" : ""}">
          <input type="number" inputmode="decimal" step="0.1" min="1" class="odds-inline-input"
            data-ticket-key="${esc(key)}" data-ticket-prob="${prob}" value="${manualOdds ?? ""}"
            placeholder="${esc(placeholder)}" aria-label="${esc(code)} の実オッズ" />
          <span class="ev-src-slot">${pill}</span>
          <output class="num ${evCls}">${evMult != null ? `EV ${evMult.toFixed(2)}` : ""}</output>
        </label>
      </div>`;
  };

  if (trifecta) {
    const titleEl = document.getElementById("jra-trifecta-title");
    if (titleEl) {
      titleEl.textContent = evFilter === "plus"
        ? `3連単 EV≥1.0（最大${limit}点）`
        : evFilter === "entered"
          ? `3連単 ${auto3tMap ? "オッズあり" : "入力済"}（最大${limit}点）`
          : `3連単 理論確率 TOP${limit}`;
    }
    const allHeadOpt = document.querySelector('#trifecta-head-filter option[value="all"]');
    if (allHeadOpt) allHeadOpt.textContent = `全馬頭（TOP${limit}）`;

    const surv = filterSurvivingRows(horses, pred.trifecta, lateScratched);
    const covEl = document.getElementById("jra-ticket-coverage");
    let tris = [];
    if (evFilter === "all") {
      const matched = headNum === null ? surv.rows : surv.rows.filter(([a]) => horses[a].u === headNum);
      tris = matched.slice(0, limit).map(([a, b, c, p]) => {
        const code = `${horses[a].u}-${horses[b].u}-${horses[c].u}`;
        return { code, prob: p * surv.scale, key: `3t:${code}` };
      });
      if (covEl) {
        if (matched.length >= 5) {
          const optsEl = covEl.querySelector(".coverage-options");
          const capEl = covEl.querySelector(".coverage-caption");
          const maxN = Math.min(matched.length, JRA_TICKET_LIMITS[JRA_TICKET_LIMITS.length - 1]);
          let cum = 0;
          const massAt = new Map();
          for (let i = 0; i < maxN; i++) {
            cum += matched[i][3] * surv.scale;
            const k = i + 1;
            if (JRA_TICKET_LIMITS.includes(k)) massAt.set(k, cum);
          }
          const shownCount = tris.length;
          const shownMass = tris.reduce((s, x) => s + x.prob, 0);
          optsEl.innerHTML = JRA_TICKET_LIMITS.filter(n => n <= matched.length || n === 5).map(n => {
            const m = massAt.get(Math.min(n, matched.length)) ?? shownMass;
            const active = n === limit;
            return `<button type="button" class="chip-btn${active ? " is-active" : ""}" data-tlim="${n}" aria-pressed="${active}">${n}点 · ${(m * 100).toFixed(1)}%</button>`;
          }).join("");
          capEl.textContent = `上位${shownCount}点の合計的中率 ${(shownMass * 100).toFixed(1)}%（すべて外れる確率 ${(Math.max(0, 1 - shownMass) * 100).toFixed(1)}%${surv.renormalized ? "・取消再正規化済" : ""}）`;
          covEl.hidden = false;
        } else {
          covEl.hidden = true;
        }
      }
    } else {
      if (covEl) covEl.hidden = true;
      const ranked = rankTopEvTrifectas(horses, pred.trifecta, {
        autoOdds: auto3tMap,
        manualOdds: ticketOdds,
        scratched: lateScratched,
        limit: pred.trifecta.length,
        onlyPlusEv: evFilter === "plus",
      }).items.filter(x => headNum === null || x.u1 === headNum);
      if (evFilter === "entered") {
        ranked.sort((a, b) => a.probRank - b.probRank);
      }
      tris = ranked.slice(0, limit).map(x => ({ code: x.code, prob: x.prob, key: `3t:${x.code}` }));
    }

    const emptyMsg = evFilter === "plus"
      ? "EV≥1.0 の買い目がありません"
      : (auto3tMap ? "条件に一致する買い目がありません" : "実オッズ入力済みの買い目がありません（実オッズ欄に入力で抽出）");
    document.getElementById("race-trifecta-grid").innerHTML = tris.length
      ? tris.map(renderTicketItem).join("")
      : `<div class="section-sub" style="margin:0;grid-column:1/-1;">${emptyMsg}</div>`;
  }

  if (secondary) {
    // Secondary market (馬連/ワイド/馬単/3連複) stays independent from the 3連単 EV filter.
    const axisNum = appState.secondaryAxis === "all" ? null : Number(appState.secondaryAxis);
    let secList;
    if (appState.secondaryTicket === "quinella") {
      const surv = filterSurvivingRows(horses, pred.quinella, lateScratched);
      const matched = axisNum === null ? surv.rows : surv.rows.filter(([a, b]) => horses[a].u === axisNum || horses[b].u === axisNum);
      secList = matched.slice(0, 12).map(([a, b, p]) => {
        const ua = horses[a].u;
        const ub = horses[b].u;
        const code = ua < ub ? `${ua}-${ub}` : `${ub}-${ua}`;
        return { code, prob: p * surv.scale, key: `q:${code}` };
      });
    } else if (appState.secondaryTicket === "wide") {
      const wide = computeWideProbs(horses, pred.trifecta, { scratched: lateScratched });
      const matched = axisNum === null ? wide.rows : wide.rows.filter(([a, b]) => horses[a].u === axisNum || horses[b].u === axisNum);
      secList = matched.slice(0, 12).map(([a, b, p]) => {
        const ua = horses[a].u;
        const ub = horses[b].u;
        const code = ua < ub ? `${ua}-${ub}` : `${ub}-${ua}`;
        return { code, prob: p, key: `w:${code}` };
      });
    } else if (appState.secondaryTicket === "exacta") {
      const surv = filterSurvivingRows(horses, pred.exacta, lateScratched);
      const matched = axisNum === null ? surv.rows : surv.rows.filter(([a, b]) => horses[a].u === axisNum || horses[b].u === axisNum);
      secList = matched.slice(0, 12).map(([a, b, p]) => {
        const code = `${horses[a].u}→${horses[b].u}`;
        return { code, prob: p * surv.scale, key: `ex:${code}` };
      });
    } else {
      const surv = filterSurvivingRows(horses, pred.trio, lateScratched);
      const matched = axisNum === null ? surv.rows : surv.rows.filter(([a, b, c]) => horses[a].u === axisNum || horses[b].u === axisNum || horses[c].u === axisNum);
      secList = matched.slice(0, 12).map(([a, b, c, p]) => {
        let u1 = horses[a].u, u2 = horses[b].u, u3 = horses[c].u;
        if (u1 > u2) { const t = u1; u1 = u2; u2 = t; }
        if (u2 > u3) { const t = u2; u2 = u3; u3 = t; }
        if (u1 > u2) { const t = u1; u1 = u2; u2 = t; }
        const code = `${u1}-${u2}-${u3}`;
        return { code, prob: p * surv.scale, key: `3f:${code}` };
      });
    }
    const ar = appState.activeRace;
    lastSecondaryState = { kind: appState.secondaryTicket, axisNum, items: secList, race, jyo: ar?.jyo, date: ar?.date };
    const secCopyBtn = document.getElementById("jra-secondary-copy-btn");
    if (secCopyBtn) secCopyBtn.disabled = secList.length === 0;
    document.getElementById("race-secondary-grid").innerHTML = secList.length
      ? secList.map(renderTicketItem).join("")
      : `<div class="section-sub" style="margin:0;grid-column:1/-1;">該当する買い目がありません</div>`;
  }
  updateJraEvFilterBadges({ race, pred });
}

/* ---------- View 3: 10 JRA Racecourses Heatmap ---------- */
function renderCoursesHeatmap() {
  const metric = document.getElementById("hm-metric").value;
  const sort = document.getElementById("hm-sort").value;

  const list = DATA.courses.slice();
  if (sort === "fav_desc") list.sort((a, b) => b.fav1_w - a.fav1_w);
  else if (sort === "manshu_desc") list.sort((a, b) => b.manshu - a.manshu);
  else if (sort === "front_desc") list.sort((a, b) => (b.style_share[0] + b.style_share[1]) - (a.style_share[0] + a.style_share[1]));
  else list.sort((a, b) => a.jyo.localeCompare(b.jyo));

  const isStyle = metric === "style";
  const headers = isStyle ? STYLE_NAMES : ["1枠", "2枠", "3枠", "4枠", "5枠", "6枠", "7枠", "8枠"];
  const lo = isStyle ? 8 : (metric === "waku_t3" ? 16 : 4.5);
  const hi = isStyle ? 45 : (metric === "waku_t3" ? 28 : 11.5);

  const cellStyle = v => {
    const t = Math.max(0, Math.min(1, (v - lo) / Math.max(0.1, hi - lo)));
    return `background: hsla(156, 68%, 34%, ${(0.05 + t * 0.28).toFixed(2)});`;
  };

  const rows = list.map(c => {
    const vals = isStyle ? c.style_share : c[metric];
    const tds = vals.map(v => `<td class="r num" style="${cellStyle(v)}font-weight:700;">${v.toFixed(1)}%</td>`).join("");
    return `
      <tr class="clickable" data-hm-jyo="${c.jyo}">
        <td><strong class="mono" style="color:var(--ink-3);margin-right:6px;">${c.jyo}</strong><strong>${esc(c.name)}</strong></td>
        <td style="color:var(--ink-2);">${esc(c.area)}・${esc(c.dir)}</td>
        ${tds}
        <td class="r num">${c.fav1_w.toFixed(1)}%</td>
        <td class="r num">${c.manshu.toFixed(1)}%</td>
        <td class="r num">${c.avg3t.toLocaleString()}円</td>
      </tr>`;
  }).join("");

  document.getElementById("hm-table-wrap").innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>競馬場</th><th>地区・回り</th>
          ${headers.map(h => `<th class="r">${h}</th>`).join("")}
          <th class="r">1人気勝率</th><th class="r">万馬券率</th><th class="r">平均3連単</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;

  document.querySelectorAll("[data-hm-jyo]").forEach(tr => {
    bindRowActivation(tr, () => {
      appState.jyo = tr.dataset.hmJyo;
      document.getElementById("course-select").value = appState.jyo;
      renderWakuButtons();
      renderSinglePrediction();
      switchView("predict");
      showToast(`${JYO_NAMES[appState.jyo]}競馬場を勝率即時予測にセットしました`);
    });
  });
}

/* ---------- View 4: Rankings, Analytics, Zero-Leakage Validation & Auto-Loop ---------- */
function renderRankings() {
  const key = document.getElementById("rank-select").value;
  const list = DATA.rankings[key] || [];
  let head = "", body = "";

  if (key.startsWith("jockey_")) {
    const isTurf = key === "jockey_turf";
    const isDirt = key === "jockey_dirt";
    const isGr = key === "jockey_graded";
    head = `<tr><th>順位</th><th>騎手</th><th class="r">${isTurf ? "芝勝率" : isDirt ? "ダート勝率" : isGr ? "重賞勝率" : "勝率"}</th><th class="r">複勝率</th><th class="r">勝利数</th><th class="r">騎乗数</th><th class="r">直近90日</th></tr>`;
    body = list.map((x, i) => {
      const wp = isTurf ? x.tw : isDirt ? x.dw : isGr ? x.gr_w : x.wp;
      const t3 = isTurf ? x.tt3 : isDirt ? x.dt3 : isGr ? x.gr_t3 : x.t3p;
      const n = isTurf ? x.tn : isDirt ? x.dn : isGr ? x.gr_n : x.n;
      return `
        <tr class="clickable" data-rk-jid="${esc(x.id)}" data-rk-sf="${isDirt ? "ダート" : "芝"}">
          <td class="mono">${i + 1}</td>
          <td><strong>${esc(x.name)}</strong></td>
          <td class="r num"><strong style="color:var(--teal);">${wp.toFixed(1)}%</strong></td>
          <td class="r num">${t3.toFixed(1)}%</td>
          <td class="r num">${x.w}勝</td>
          <td class="r num">${n.toLocaleString()}</td>
          <td class="r num">${x.r90w.toFixed(1)}%</td>
        </tr>`;
    }).join("");
  } else if (key === "local_kings") {
    head = `<tr><th>順位</th><th>騎手</th><th>得意場</th><th class="r">当地勝率</th><th class="r">通算勝率</th><th class="r">超過幅</th><th class="r">複勝率</th><th class="r">騎乗数</th></tr>`;
    body = list.map((x, i) => `
      <tr class="clickable" data-rk-jid="${esc(x.id)}" data-rk-jyo="${esc(x.jyo)}">
        <td class="mono">${i + 1}</td>
        <td><strong>${esc(x.name)}</strong></td>
        <td><strong>${esc(x.course)}</strong></td>
        <td class="r num">${x.obs_wp.toFixed(1)}%</td>
        <td class="r num" style="color:var(--ink-3);">${x.base_wp.toFixed(1)}%</td>
        <td class="r num is-up"><strong>+${x.diff_pt.toFixed(1)}pt</strong></td>
        <td class="r num">${x.t3p.toFixed(1)}%</td>
        <td class="r num">${x.n}</td>
      </tr>`).join("");
  } else if (key.startsWith("sire_")) {
    const isDirt = key === "sire_dirt";
    head = `<tr><th>順位</th><th>種牡馬（父）</th><th class="r">${isDirt ? "ダート勝率" : "芝勝率"}</th><th class="r">複勝率</th><th class="r">道悪複勝</th><th class="r">新馬勝率</th><th class="r">産駒走数</th></tr>`;
    body = list.map((x, i) => `
      <tr class="clickable" data-rk-sire="${esc(x.name)}" data-rk-sf="${isDirt ? "ダート" : "芝"}">
        <td class="mono">${i + 1}</td>
        <td><strong>${esc(x.name)}</strong></td>
        <td class="r num"><strong style="color:var(--teal);">${(isDirt ? x.dw : x.tw).toFixed(1)}%</strong></td>
        <td class="r num">${(isDirt ? x.dt3 : x.tt3).toFixed(1)}%</td>
        <td class="r num">${x.ht3.toFixed(1)}%</td>
        <td class="r num">${x.dbw.toFixed(1)}%</td>
        <td class="r num">${(isDirt ? x.dn : x.tn).toLocaleString()}</td>
      </tr>`).join("");
  } else {
    head = `<tr><th>順位</th><th>調教師</th><th>所属</th><th class="r">勝利数</th><th class="r">勝率</th><th class="r">連対率</th><th class="r">複勝率</th><th class="r">出走数</th></tr>`;
    body = list.map((x, i) => `
      <tr>
        <td class="mono">${i + 1}</td>
        <td><strong>${esc(x.name)}</strong></td>
        <td>${esc(x.stable || "—")}</td>
        <td class="r num"><strong style="color:var(--teal);">${x.w}勝</strong></td>
        <td class="r num">${x.wp.toFixed(1)}%</td>
        <td class="r num">${x.t2p.toFixed(1)}%</td>
        <td class="r num">${x.t3p.toFixed(1)}%</td>
        <td class="r num">${x.n.toLocaleString()}</td>
      </tr>`).join("");
  }

  document.getElementById("rank-table-wrap").innerHTML = `<table class="data-table"><thead>${head}</thead><tbody>${body}</tbody></table>`;

  document.querySelectorAll("#rank-table-wrap [data-rk-jid]").forEach(tr => {
    bindRowActivation(tr, () => {
      const jid = tr.dataset.rkJid;
      if (jockeyById.has(jid)) selectMainJockey(jid);
      if (tr.dataset.rkJyo) {
        appState.jyo = tr.dataset.rkJyo;
        document.getElementById("course-select").value = appState.jyo;
      }
      if (tr.dataset.rkSf) {
        appState.surface = tr.dataset.rkSf;
        document.getElementById("surface-select").value = appState.surface;
      }
      renderWakuButtons();
      renderSinglePrediction();
      switchView("predict");
      showToast(`${jockeyById.get(jid)?.name || ""}騎手を勝率予測にセットしました`);
    });
  });

  document.querySelectorAll("#rank-table-wrap [data-rk-sire]").forEach(tr => {
    bindRowActivation(tr, () => {
      appState.sireName = tr.dataset.rkSire;
      document.getElementById("sire-select").value = appState.sireName;
      if (tr.dataset.rkSf) {
        appState.surface = tr.dataset.rkSf;
        document.getElementById("surface-select").value = appState.surface;
      }
      renderWakuButtons();
      renderSinglePrediction();
      switchView("predict");
      showToast(`種牡馬「${appState.sireName}」を勝率予測にセットしました`);
    });
  });
}

function renderStaticAnalytics() {
  const an = DATA.analytics;
  // Track condition shift bars
  document.getElementById("cond-bars-wrap").innerHTML = Object.entries(an.track_cond).map(([lbl, v]) => `
    <div class="wind-row">
      <div class="wind-head num">
        <span><strong>${esc(lbl)}</strong>（${v.n.toLocaleString()}R）</span>
        <span style="color:var(--teal);">逃げ先行 ${v.front_share.toFixed(1)}% / 平均3連単 ${v.avg3t.toLocaleString()}円</span>
      </div>
      <div class="wind-stack">
        <div style="width:${v.front_share}%;background:var(--navy);" title="逃げ先行 ${v.front_share}%"></div>
        <div style="width:${v.close_share}%;background:var(--teal);" title="差し追込 ${v.close_share}%"></div>
      </div>
      <div class="wind-legend num">
        <span>内枠(1-2枠)勝率: ${v.in_w.toFixed(1)}%</span>
        <span>外枠(7-8枠)勝率: ${v.out_w.toFixed(1)}%</span>
        <span>逃げ先行シェア: ${v.front_share.toFixed(1)}%</span>
      </div>
    </div>`).join("");

  // Turf vs Dirt 8-waku table
  const tw = an.waku_surface["芝"];
  const dw = an.waku_surface["ダート"];
  document.getElementById("waku-surf-wrap").innerHTML = `
    <table class="data-table">
      <thead><tr><th>枠</th><th class="r">芝 1着率</th><th class="r">芝 複勝率</th><th class="r">ダート 1着率</th><th class="r">ダート 複勝率</th><th class="r">ダート−芝</th></tr></thead>
      <tbody class="num">
        ${Array.from({ length: 8 }, (_, i) => {
          const diff = dw[i][0] - tw[i][0];
          return `
            <tr>
              <td><span class="waku-pill w${i + 1}">${WAKU_LABELS[i + 1]}</span></td>
              <td class="r"><strong>${tw[i][0].toFixed(1)}%</strong></td>
              <td class="r" style="color:var(--ink-2);">${tw[i][1].toFixed(1)}%</td>
              <td class="r"><strong>${dw[i][0].toFixed(1)}%</strong></td>
              <td class="r" style="color:var(--ink-2);">${dw[i][1].toFixed(1)}%</td>
              <td class="r ${diff >= 0 ? "is-up" : "is-down"}"><strong>${diff >= 0 ? "+" : ""}${diff.toFixed(1)}pt</strong></td>
            </tr>`;
        }).join("")}
      </tbody>
    </table>`;

  // Popularity matrix & top wakuren
  document.getElementById("pop-table-wrap").innerHTML = `
    <table class="data-table">
      <thead><tr><th>単勝人気</th><th class="r">1着率</th><th class="r">複勝率</th><th class="r">単勝回収率</th><th class="r">出走数</th></tr></thead>
      <tbody class="num">
        ${an.pop_matrix.slice(0, 8).map(r => `
          <tr>
            <td><strong>${esc(r.pop)}</strong></td>
            <td class="r"><strong>${r.wp.toFixed(1)}%</strong></td>
            <td class="r">${r.t3p.toFixed(1)}%</td>
            <td class="r">${r.roi.toFixed(1)}%</td>
            <td class="r" style="color:var(--ink-3);">${r.n.toLocaleString()}</td>
          </tr>`).join("")}
      </tbody>
    </table>`;

  document.getElementById("top-wakuren-wrap").innerHTML = (an.top_wakuren || []).slice(0, 8).map((c, idx) => `
    <div class="combo-item">
      <span class="combo-code mono">${idx + 1}. 枠${esc(c.combo)}</span>
      <span><span class="combo-prob">${c.pct.toFixed(2)}%</span><span class="combo-odds">平均${c.avg_pay.toLocaleString()}円</span></span>
    </div>`).join("");
}

function renderEvaluation() {
  if (!EVALUATION) return;
  const { test, train_races, test_races, models, ranking, market_fav_top1 } = EVALUATION;
  const ver = EVALUATION.model_version ?? MODEL?.version ?? 3;
  const h = document.getElementById("eval-heading");
  if (h) h.textContent = `${EVALUATION.history_frozen ? "履歴固定の未来検証" : "旧評価・期間内の履歴更新あり"}（オッズ不使用 / ${test_races.toLocaleString()}R）`;

  const engShort = e => (e === "hybrid_ens3" ? "＋3シード残差GBDT" : (e === "linear" ? "" : "＋残差GBDT"));
  const preTag = engShort(EVALUATION?.promotion?.pre_engine);
  const liveTag = engShort(EVALUATION?.promotion?.live_engine);
  const labels = [
    ["baseline_gate", "枠順・頭数・コースのみ"],
    ["jockey_trainer_sire", "＋騎手・調教師・血統"],
    ["horse_form_speed", "＋馬近走・着差・上がり・スピード"],
    ["v1_linear", "v1基準 CondLogit（73特徴量・1着学習）"],
    ["v2_linear", "v2基準 PL3 CondLogit（92特徴量・Elo/前走格）"],
    ["pre_linear", ver >= 3 ? "v3出走表 PL3 CondLogit（100特徴量・賞金格上限/回り/コンビ）" : "v2出走表 PL3 CondLogit（92特徴量）"],
    ["pre_deployed", ver >= 3 ? `v3出走表 採用モデル（${preTag || "PL3線形"}）` : "v2出走表 採用モデル（＋PL3残差GBDT）"],
    ["live_deployed", ver >= 3 ? `v3直前馬体重 採用モデル（${liveTag || "PL3線形"}）` : "v2直前馬体重 採用モデル（＋PL3残差GBDT）"],
  ];

  const pct = v => `${(100 * v).toFixed(2)}%`;
  const rows = labels
    .filter(([k]) => models[k])
    .map(([k, lbl]) => {
      const m = models[k];
      const isBest = k === "live_deployed";
      return `
        <tr ${isBest ? 'style="font-weight:800;color:var(--up);"' : ""}>
          <td>${esc(lbl)}</td>
          <td class="r">${m.race_ll.toFixed(4)}</td>
          <td class="r">${m.auc.toFixed(4)}</td>
          <td class="r">${pct(m.ece)}</td>
          <td class="r">${pct(m.top1_hit)}</td>
          <td class="r">${pct(m.top3_contains_winner)}</td>
        </tr>`;
    }).join("");

  document.getElementById("eval-table-wrap").innerHTML = `
    <table class="data-table">
      <thead><tr><th>モデル段階（すべて単勝オッズ不使用）</th><th class="r">Race LL ↓</th><th class="r">AUC ↑</th><th class="r">ECE ↓</th><th class="r">本命1着</th><th class="r">上位3頭内</th></tr></thead>
      <tbody class="num">${rows}</tbody>
    </table>`;

  const rkL = ranking?.live;
  const rkTxt = rkL
    ? ` ｜ 3連単(${ranking.active === "direct" ? "展開相関モデル" : "補正Harville"}) LL ${rkL.trifecta_ll.toFixed(3)}・TOP15的中 ${pct(rkL.top15_hit)}（予測 ${pct(rkL.top15_mass)}）・TOP30的中 ${pct(rkL.top30_hit)}`
    : "";
  document.getElementById("eval-footnote").textContent =
    `未来テスト期間 ${test[0]}〜${test[1]} · 学習 ${train_races.toLocaleString()}R / 検証 ${test_races.toLocaleString()}R · 参考：市場1番人気勝率 ${pct(market_fav_top1 || 0)}${rkTxt}`;
}

function renderAutoLoopDashboard() {
  const card = document.getElementById("eval-history-card");
  if (!card || !EVAL_HISTORY?.daily?.length) {
    if (card) card.hidden = true;
    return;
  }
  const hist = EVAL_HISTORY;
  const daily = hist.daily;
  const assets = hist.assets || {};
  const promo = hist.promotion || {};
  const comparison = promo.independent;
  const reason = promo.reason || "";
  const held = reason.startsWith("hold_");
  const status = promo.promoted !== false ? "自動昇格済" : held ? "保留" : "昇格見送り";
  const count = comparison?.min_races == null ? "" :
    ` · 締切前の比較対象 ${comparison.n_races}/${comparison.min_races}R` +
    (comparison.n_live == null ? "" : ` · 直前入力あり ${comparison.n_live}R`);
  const decision = reason.startsWith("hold_insufficient_independent_window") ? "独立評価に使える締切前データが不足" :
    reason.startsWith("hold_insufficient_live_inputs") ? "直前モードの検証件数が不足" :
    reason === "hold_incompatible_champion" ? "現行モデルと特徴量の仕様が異なるため比較保留" :
    reason === "hold_history_older_than_champion" ? "復元した成績履歴が現行モデルより古いため比較保留" : reason;
  const roll = hist.rolling || {};
  const engName = e => ({
    hybrid_ens3: "PL3+Softmax 3シード残差GBDT",
    hybrid_pl_d3: "PL3 CondLogit＋残差GBDT(d3)",
    hybrid_pl_d3_reg: "PL3 CondLogit＋強正則化GBDT",
    hybrid_d3: "Softmax 残差GBDT(d3)",
    hybrid_d3_reg: "CondLogit＋強正則化GBDT",
  }[e] || "PL3 CondLogit線形");
  const preTrees = MODEL?.pre?.trees?.length ?? 0;
  const liveTrees = MODEL?.live?.trees?.length ?? 0;

  // Build 4-raceday rolling curves for Top-1 Win & Top-3 Contains Winner
  const series = daily.map((row, idx) => {
    const win = daily.slice(Math.max(0, idx - 3), idx + 1);
    const mean = k => win.reduce((s, x) => s + (x[k] ?? 0), 0) / win.length;
    return {
      date: row.date,
      top1: mean("live_top1") * 100,
      top3: mean("live_top3") * 100,
    };
  });

  const W = 720, H = 190, PL = 42, PR = 14, PT = 14, PB = 26;
  const plotW = W - PL - PR;
  const plotH = H - PT - PB;
  const yMin = 10, yMax = 75;
  const sx = i => PL + (series.length <= 1 ? plotW / 2 : (i / (series.length - 1)) * plotW);
  const sy = v => PT + plotH * (1 - Math.max(0, Math.min(1, (v - yMin) / (yMax - yMin))));
  const pathOf = key => series.map((d, i) => `${i === 0 ? "M" : "L"}${sx(i).toFixed(1)},${sy(d[key]).toFixed(1)}`).join(" ");

  const gridLines = [15, 30, 45, 60, 75].map(v => `
    <line x1="${PL}" y1="${sy(v).toFixed(1)}" x2="${W - PR}" y2="${sy(v).toFixed(1)}" stroke="currentColor" stroke-opacity="0.12" stroke-dasharray="3 3" />
    <text x="${PL - 6}" y="${(sy(v) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="currentColor" opacity="0.65">${v}%</text>`).join("");

  const labelIdx = [...new Set([0, Math.floor(series.length / 2), series.length - 1])];
  const xLabels = labelIdx.map(i => `
    <text x="${sx(i).toFixed(1)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : (i === series.length - 1 ? "end" : "middle")}" font-size="10" fill="currentColor" opacity="0.65">${series[i].date.slice(5)}</text>`).join("");

  const recentRows = daily.slice(-10).reverse().map(d => `
    <tr>
      <td class="mono">${esc(d.date)}</td>
      <td class="r">${d.races}R</td>
      <td class="r"><strong>${(d.live_top1 * 100).toFixed(1)}%</strong> <span class="c-row-sub">(${(d.pre_top1 * 100).toFixed(1)}%)</span></td>
      <td class="r"><strong>${(d.live_top3 * 100).toFixed(1)}%</strong></td>
      <td class="r">${d.live_auc.toFixed(4)}</td>
      <td class="r">${d.live_3t_ll.toFixed(3)}</td>
    </tr>`).join("");

  card.innerHTML = `
    <div class="section-heading">
      <div>
        <h2>自動データ収集・開催日別精度推移 ＆ 自己改善モニター</h2>
        <div class="section-sub">毎日JRA公式データの更新を確認。学習データが変われば再学習し、検証基準を満たしたモデルを採用します。</div>
      </div>
      <span class="alert-pill ${promo.promoted !== false ? "is-up" : "is-warn"}">v${hist.model_version ?? 1} · ${status}</span>
    </div>
    ${promo.promoted === false ? `<p class="section-sub" role="status">${esc(decision + count)}</p>` : ""}
    <div class="autoloop-kpi-grid num">
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">蓄積JRA公式レース資産</span>
        <span class="autoloop-kpi-val">${(assets.races ?? 0).toLocaleString()}R</span>
        <span class="autoloop-kpi-sub">出走延べ ${(assets.entries ?? 0).toLocaleString()}頭 · 血統 ${(assets.pedigrees ?? 0).toLocaleString()}頭</span>
      </div>
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">直近${roll.days ?? 8}開催日 本命1着率</span>
        <span class="autoloop-kpi-val">${roll.live_top1 != null ? (roll.live_top1 * 100).toFixed(2) + "%" : "—"}</span>
        <span class="autoloop-kpi-sub">上位3頭内に勝ち馬 ${roll.live_top3 != null ? (roll.live_top3 * 100).toFixed(1) + "%" : "—"}</span>
      </div>
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">直近${roll.days ?? 8}開催日 AUC / 3連単LL</span>
        <span class="autoloop-kpi-val">${roll.live_auc != null ? roll.live_auc.toFixed(4) : "—"}</span>
        <span class="autoloop-kpi-sub">3連単 LogLoss ${roll.live_3t_ll != null ? roll.live_3t_ll.toFixed(3) : "—"}</span>
      </div>
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">自動採用エンジン（Challenger勝者）</span>
        <span class="autoloop-kpi-val" style="font-size:13.5px;">${esc(engName(promo.live_engine))}</span>
        <span class="autoloop-kpi-sub">出走表 ${preTrees}木 / 直前 ${liveTrees}木 · 騎手 ${(assets.jockeys ?? 0)}名</span>
      </div>
    </div>
    <div class="trend-chart-wrap">
      <div class="trend-legend num">
        <span><span class="trend-dot" style="background:var(--teal);"></span>AI上位3頭内に勝ち馬（移動平均）</span>
        <span><span class="trend-dot" style="background:var(--up);"></span>AI本命1着的中率（移動平均）</span>
        <span style="margin-left:auto;color:var(--ink-3);">集計 ${daily.length}開催日（〜${esc(hist.as_of || daily[daily.length - 1].date)}）</span>
      </div>
      <svg class="trend-svg num" viewBox="0 0 ${W} ${H}" role="img" aria-label="開催日別的中率推移グラフ">
        ${gridLines}
        ${xLabels}
        <path d="${pathOf("top3")}" fill="none" stroke="var(--teal)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />
        <path d="${pathOf("top1")}" fill="none" stroke="var(--up)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />
      </svg>
    </div>
    <div class="table-wrap" role="region" aria-label="開催日ごとの精度" tabindex="0">
      <table class="data-table">
        <thead><tr><th>開催日</th><th class="r">対象R</th><th class="r">本命1着（直前/出走表）</th><th class="r">上位3頭内1着</th><th class="r">1着AUC</th><th class="r">3連単LL</th></tr></thead>
        <tbody class="num">${recentRows}</tbody>
      </table>
    </div>`;
  card.hidden = false;
}

/* ---------- Autocomplete, Navigation, Theme & URL Sync ---------- */
const jockeyLabel = j => `${j.name}（${j.w}勝 / ${j.wp.toFixed(1)}%）`;

function selectMainJockey(jid) {
  const j = jockeyById.get(jid);
  if (!j) return;
  appState.jockeyId = j.id;
  document.getElementById("jockey-input").value = jockeyLabel(j);
  renderSinglePrediction();
}

function attachJockeyAutocomplete() {
  const inp = document.getElementById("jockey-input");
  const listEl = document.getElementById("jockey-ac-list");
  let hits = [];
  let current = 0;
  let closing = null;

  const close = () => {
    listEl.classList.remove("is-open");
    inp.setAttribute("aria-expanded", "false");
  };
  const pick = i => {
    if (!hits[i]) return;
    selectMainJockey(hits[i].id);
    close();
  };
  const mark = i => {
    current = Math.max(0, Math.min(hits.length - 1, i));
    listEl.querySelectorAll("[data-ac-jid]").forEach((item, k) => {
      item.classList.toggle("is-hi", k === current);
      if (k === current) item.scrollIntoView({ block: "nearest" });
    });
  };

  const showMatches = q => {
    const nq = normSearch(q);
    hits = nq
      ? jockeySearch.filter(x => x.hay.includes(nq)).slice(0, 12)
      : jockeySearch.slice(0, 12);
    current = 0;
    listEl.innerHTML = hits.map((h, k) => `
      <div class="ac-item ${k ? "" : "is-hi"}" role="option" data-ac-jid="${esc(h.id)}">
        <span class="ac-item-main ac-item-name">${esc(h.name)}</span>
        <span class="ac-item-meta num">${h.w}勝 · 勝率${h.wp.toFixed(1)}% · 複勝${h.t3p.toFixed(0)}%</span>
      </div>`).join("")
      || `<div class="ac-item" role="option" aria-disabled="true"><span class="ac-item-meta">該当する騎手が見つかりません</span></div>`;
    listEl.classList.add("is-open");
    inp.setAttribute("aria-expanded", "true");
    listEl.querySelectorAll("[data-ac-jid]").forEach((item, k) => {
      item.onmousedown = e => { e.preventDefault(); pick(k); };
    });
  };

  const debouncedShow = debounce(() => showMatches(inp.value), 80);
  inp.onfocus = () => { clearTimeout(closing); debouncedShow.cancel(); inp.select(); showMatches(""); };
  inp.oninput = debouncedShow;
  inp.onblur = () => {
    debouncedShow.cancel();
    closing = setTimeout(() => {
      close();
      inp.value = jockeyLabel(jockeyById.get(appState.jockeyId)); // Text left without a choice must not stand for the jockey in use.
    }, 150);
  };
  inp.onkeydown = e => {
    // Keys that convert Japanese input belong to the input method.
    if (e.isComposing || e.keyCode === 229 || !listEl.classList.contains("is-open")) return;
    if (e.key === "ArrowDown") mark(current + 1);
    else if (e.key === "ArrowUp") mark(current - 1);
    else if (e.key === "Enter") pick(current);
    else if (e.key === "Escape") close();
    else return;
    e.preventDefault();
  };
}

function flushView(viewName) {
  if (!DATA || !MODEL) return;
  if (viewName === "predict" && viewDirty.predict) {
    viewDirty.predict = false;
    renderWakuButtons();
    renderSinglePrediction();
  } else if (viewName === "race") {
    if (!todayLoaded) {
      ensureToday();
      const statusEl = document.getElementById("today-race-status");
      if (statusEl) statusEl.textContent = "JRA公式出馬表を読み込み中…";
      return;
    }
    if (viewDirty.race) {
      viewDirty.race = false;
      renderQuickWeightGrid();
      renderRaceSimulation();
    }
  } else if (viewName === "courses" && viewDirty.courses) {
    viewDirty.courses = false;
    renderCoursesHeatmap();
  } else if (viewName === "analytics" && viewDirty.analytics) {
    viewDirty.analytics = false;
    renderRankings();
    renderStaticAnalytics();
    renderEvaluation();
    renderAutoLoopDashboard();
  }
}

function initScrollTopButton() {
  const btn = document.getElementById("scroll-top-btn");
  if (!btn) return;
  let visible = false;
  const onScroll = () => {
    const show = window.scrollY > 600;
    if (show !== visible) {
      visible = show;
      btn.hidden = !show;
    }
  };
  window.addEventListener("scroll", onScroll, { passive: true });
  btn.onclick = () => window.scrollTo({ top: 0, behavior: "smooth" });
  onScroll();
}

function attachTablistKeys(container) {
  if (!container) return;
  container.addEventListener("keydown", e => {
    const tabs = [...container.querySelectorAll('[role="tab"]:not([disabled])')];
    const idx = tabs.indexOf(e.target);
    if (idx < 0 || tabs.length < 2) return;
    let next = -1;
    if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
    else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    if (next < 0) return;
    e.preventDefault();
    tabs[next].focus();
    tabs[next].click();
  });
}

function switchView(viewName) {
  if (viewName !== "race" && (location.hash === "#race" || location.hash === "#compare")) {
    history.replaceState(null, "", location.pathname + location.search);
  }
  appState.view = viewName;
  document.querySelectorAll(".view-panel").forEach(p => {
    p.classList.toggle("is-active", p.id === `view-${viewName}`);
  });
  document.querySelectorAll(".nav-btn").forEach(btn => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  flushView(viewName);
  if (viewName === "race") {
    applyLatestWeights();
    checkWeights();
    checkResults();
    refreshJraOdds({ force: false, silent: true });
    renderJraCompareBoard();
    refreshPlaceBoard();
  } else {
    clearJraOddsPoll();
    clearPlacePoll();
  }
  window.scrollTo({ top: 0, behavior: "instant" });
}

function openCompareBoard() {
  const details = document.getElementById("compare");
  if (details) details.open = true;
  if (appState.view !== "race") switchView("race");
  else renderJraCompareBoard();
}

function syncUrl() {
  const url = new URL(window.location.href);
  url.searchParams.delete("view");
  url.searchParams.delete("date");
  url.searchParams.delete("v");
  url.searchParams.delete("r");
  if (appState.jockeyId) url.searchParams.set("j", appState.jockeyId);
  url.searchParams.set("c", appState.jyo);
  url.searchParams.set("sf", appState.surface === "ダート" ? "d" : "t");
  url.searchParams.set("d", String(appState.dist));
  url.searchParams.set("w", String(appState.waku));
  if (appState.sireName) url.searchParams.set("sr", appState.sireName);
  else url.searchParams.delete("sr");
  if (appState.cond && appState.cond !== "良") url.searchParams.set("cd", appState.cond);
  else url.searchParams.delete("cd");
  if (appState.style && appState.style !== "std") url.searchParams.set("st", appState.style);
  else url.searchParams.delete("st");
  if (appState.form && appState.form !== "std") url.searchParams.set("fm", appState.form);
  else url.searchParams.delete("fm");
  if (appState.fieldSize && appState.fieldSize !== 16) url.searchParams.set("fs", String(appState.fieldSize));
  else url.searchParams.delete("fs");
  window.history.replaceState(null, "", url.toString());
}

function readInitialUrl() {
  const p = new URLSearchParams(window.location.search);
  const j = p.get("j");
  const c = p.get("c");
  const sf = p.get("sf");
  const d = Number(p.get("d"));
  const w = Number(p.get("w"));
  const sr = p.get("sr");
  const cd = p.get("cd");
  const st = p.get("st");
  const fm = p.get("fm");
  const fs = Number(p.get("fs"));
  if (j && jockeyById.has(j)) appState.jockeyId = j;
  if (c && courseById.has(c.padStart(2, "0"))) appState.jyo = c.padStart(2, "0");
  if (sf === "d") appState.surface = "ダート";
  if ([1200, 1400, 1600, 1800, 2000, 2200, 2400].includes(d)) appState.dist = d;
  if (w >= 1 && w <= 8) appState.waku = w;
  if (sr && sireByName.has(sr)) appState.sireName = sr;
  if (cd && COND_CODE[cd] !== undefined) appState.cond = cd;
  if (["std", "nige", "senko", "sashi", "oikomi"].includes(st)) appState.style = st;
  if (["std", "debut", "hot", "cold"].includes(fm)) appState.form = fm;
  else if (fm === "slump") appState.form = "cold";
  if ([8, 10, 12, 14, 16, 18].includes(fs)) appState.fieldSize = fs;

  const view = p.get("view");
  const dateParam = p.get("date");
  const vParam = p.get("v");
  const rParam = Number(p.get("r"));
  const validDate = dateParam && /^\d{4}-\d{2}-\d{2}$/.test(dateParam) ? dateParam : null;
  const validJyo = vParam && JYO_NAMES[vParam.padStart(2, "0")] ? vParam.padStart(2, "0") : null;
  const validRno = Number.isInteger(rParam) && rParam >= 1 && rParam <= 12 ? rParam : null;
  if (view === "race" || validJyo || validRno != null || validDate) {
    appState.urlRaceTarget = { date: validDate, jyo: validJyo, rno: validRno };
  }
}

function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem("turfrate_theme"); } catch { /* Storage may be disabled. */ }
  const dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(dark);
  document.getElementById("theme-toggle").onclick = () => {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    applyTheme(!isDark);
    try { localStorage.setItem("turfrate_theme", !isDark ? "dark" : "light"); } catch { /* Not saved. */ }
  };
}

function applyTheme(dark) {
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  document.getElementById("theme-icon").innerHTML = dark
    ? `<circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>`
    : `<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>`;
}

function refreshDataLabels() {
  const m = DATA.meta;
  document.getElementById("active-jockey-count").textContent = m.active_jockeys.toLocaleString("ja-JP");
  document.getElementById("history-race-count").textContent = m.races.toLocaleString("ja-JP") + "R";
  document.getElementById("history-range").textContent = `${m.from}〜${m.to}`;
  const ev = EVALUATION?.models?.live_deployed;
  document.getElementById("eval-summary").textContent = ev
    ? `未来検証 AUC ${ev.auc.toFixed(4)} / ECE ${(ev.ece * 100).toFixed(2)}%`
    : "ゼロリーク未来検証";
}

/* ---------- Live Data Fetch & Manual Refresh ---------- */
async function fetchJsonPayload(name, bustCache = false, nowTs = Date.now()) {
  const fresh = bustCache || name === "today_races" || name === "today_runs";
  const qs = fresh ? `?t=${nowTs}` : "";
  const opts = fresh ? { cache: "no-store" } : undefined;
  return fetchJson(`./data/${name}.json${qs}`, opts);
}

async function fetchJson(url, opts) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const r = await fetch(url, { ...opts, signal: controller.signal });
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  } finally {
    clearTimeout(timeout);
  }
}

async function fetchAllPayloads(bustCache = false, { includeToday = true } = {}) {
  const nowTs = Date.now();
  const todayPromise = includeToday ? fetchJsonPayload("today_races", bustCache, nowTs) : Promise.resolve(null);
  const runsPromise = includeToday ? fetchJsonPayload("today_runs", bustCache, nowTs) : Promise.resolve(null);
  const [data, model, report, hist, today, todayRuns] = await Promise.all([
    fetchJsonPayload("jra_data", bustCache, nowTs),
    fetchJsonPayload("model_params", bustCache, nowTs),
    fetchJsonPayload("model_eval", bustCache, nowTs),
    fetchJsonPayload("eval_history", bustCache, nowTs),
    todayPromise,
    runsPromise,
  ]);
  if (!data || !model || !report) throw new Error("予測データ一式を取得できませんでした");
  if (model.version !== report.model_version || model.as_of !== report.history?.[1] ||
      model.as_of !== data.meta?.model_as_of || model.model_id !== report.model_id ||
      model.model_id !== data.meta?.model_id) {
    throw new Error("配信更新中でした。数秒後に再実行してください");
  }
  if (bustCache && (!today || (TODAY && !today.dates?.length))) throw new Error("出馬表を取得できませんでした");
  return { data, model, report, hist, today, todayRuns };
}

function hydrateCatalogMaps(data) {
  courseById.clear();
  jockeyById.clear();
  sireByName.clear();
  jockeySearch = [];
  data.courses.forEach(c => courseById.set(c.jyo, c));
  data.jockeys.forEach(j => {
    jockeyById.set(j.id, j);
    jockeySearch.push({ ...j, hay: `${j.id}|${normSearch(j.name)}` });
  });
  (data.sires || []).forEach(s => sireByName.set(s.name, s));
}

async function refreshAllData() {
  if (refreshing) return;
  refreshing = true;
  const btns = [
    document.getElementById("header-refresh-btn"),
    document.getElementById("race-refresh-btn"),
  ].filter(Boolean);
  btns.forEach(b => { b.disabled = true; b.classList.add("is-loading"); });

  const prevUpdated = TODAY?.updated_at || "";
  try {
    // Always wait for the independent weight feed, even when automatic polling is busy,
    // or a previously selected race has ended. Never replace the model with a partial set.
    resultRequest = null;
    const [bundle, { feed, confirmed }, results] = await Promise.all([
      fetchAllPayloads(true).catch(error => ({ error })),
      loadWeightFeed(true),
      loadResults(),
      fetchJraOddsIndexCached(true).catch(() => null),
    ]);
    const feedOK = feed?.date === jstDate() && feed.races && typeof feed.races === "object" && !Array.isArray(feed.races);
    const prev = appState.activeRace;
    const oldRace = prev?.race;
    if (bundle.error) {
      if (results && TODAY) applyResults(results);
      if (feedOK && TODAY) {
        updateWeights(TODAY, feed);
        applyLatestWeights();
        showWeightStatus();
      }
      throw bundle.error;
    }
    const { data, model, report, hist, today, todayRuns } = bundle;
    if (prevUpdated && today?.updated_at < prevUpdated) throw new Error("配信が古いため現在の出馬表を保持");
    const checked = jstClock(Date.now());
    lastManualCheck = checked + " 配信確認";
    weightFetchFailed = !feedOK;
    if (feedOK) lastWeightCheck = Date.now();
    const wasLoaded = todayLoaded;
    const prevDate = appState.raceDate;
    const prevJyo = appState.raceJyo;
    const prevRno = appState.activeRace?.race?.rno;
    const prevPresetKey = appState.activePresetKey;
    DATA = data;
    MODEL = model;
    EVALUATION = report;
    EVAL_HISTORY = hist;
    if (feedOK) updateWeights(today, feed);
    keepConfirmedWeights(TODAY, today);
    mergeResults(today, previousResults(TODAY, jstDate()), jstDate());
    mergeResults(today, results, jstDate());
    resultUnavailable = !results?.revision;
    lastResultCheck = Date.now();
    TODAY = today;
    if (todayRuns) TODAY_RUNS = todayRuns;
    todayLoaded = true;
    clearJraBoardCache();
    renderPlaceBoard();
    hydrateCatalogMaps(DATA);

    refreshDataLabels();
    lastJraSim = null;
    viewDirty.predict = true;
    viewDirty.courses = true;
    viewDirty.analytics = true;
    viewDirty.race = true;

    // Restore selected racecard seamlessly after refreshing TODAY!
    if (!wasLoaded) {
      initTodayRaceSelector();
    } else if (TODAY?.dates?.length) {
      const dateSel = document.getElementById("today-date");
      dateSel.innerHTML = dateOptionsHtml();
      appState.raceDate = (prevDate && TODAY.dates.includes(prevDate))
        ? prevDate
        : (TODAY.default_date || TODAY.dates[TODAY.dates.length - 1]);
      dateSel.value = appState.raceDate;

      const dayMap = TODAY.days[appState.raceDate] || {};
      if (prevJyo && dayMap[prevJyo]) appState.raceJyo = prevJyo;
      populateTodayVenues(false);

      if (prevPresetKey) {
        const found = DATA.presets?.find(p => p.key === prevPresetKey);
        if (found) loadRaceIntoSimulator(found.race, found.race.date, found.race.jyo, true, { preserveOverrides: true });
      } else {
        const races = dayMap[appState.raceJyo] || [];
        const matchIdx = prevRno != null ? races.findIndex(r => r.rno === prevRno) : -1;
        appState.raceIdx = matchIdx >= 0 ? matchIdx : Math.min(appState.raceIdx, Math.max(0, races.length - 1));
        renderTodayRaceButtons(false);
        if (races[appState.raceIdx]) {
          loadRaceIntoSimulator(races[appState.raceIdx], appState.raceDate, appState.raceJyo, false, { preserveOverrides: true });
        }
      }
      renderJraCompareBoard();
    }
    flushView(appState.view);

    const keptNote = (appState.weightOverrides.size || appState.oddsOverrides.size || appState.ticketOdds.size || appState.manualCond)
      ? "・手入力保持"
      : "";
    const ar = appState.activeRace;
    const active = !ar?.isPreset && ar?.date === jstDate() ? ar.race : null;
    const message = active?.result && !oldRace?.result ? "JRA公式結果を反映" :
      refreshMessage(oldRace, active, TODAY?.updated_at !== prevUpdated, !!feedOK);
    if (active && !feedOK) lastManualCheck = checked + " 馬体重の配信未確認";
    if (active && feedOK && !confirmed) lastManualCheck = checked + " 予備配信・最新版未確認";
    showWeightStatus();
    const caution = active && feedOK && !confirmed ? "・最新版未確認" : "";
    showToast(checked + " 確認・" + message + caution + keptNote);
  } catch (err) {
    lastManualCheck = jstClock(Date.now()) + " 出馬表の更新失敗";
    showWeightStatus();
    showToast("出馬表更新に失敗しました（" + err.message + "）");
  } finally {
    refreshing = false;
    btns.forEach(b => { b.disabled = false; b.classList.remove("is-loading"); });
  }
}

/* ---------- Bootstrap ---------- */
async function init() {
  initTheme();
  initScrollTopButton();
  try {
    // Direct race/compare links start the card download in parallel.
    const initQs = new URLSearchParams(window.location.search);
    const wantRaceEarly = location.hash === "#race" || location.hash === "#compare" ||
      initQs.get("view") === "race" || initQs.has("v") || initQs.has("r") || initQs.has("date");
    if (wantRaceEarly) requestToday();
    const { data, model, report, hist } = await fetchAllPayloads(false, { includeToday: false });
    DATA = data;
    MODEL = model;
    EVALUATION = report;
    EVAL_HISTORY = hist;
    hydrateCatalogMaps(DATA);

    // Populate selectors
    const courseSel = document.getElementById("course-select");
    courseSel.innerHTML = DATA.courses.map(c =>
      `<option value="${c.jyo}">${c.jyo} ${esc(c.name)}競馬場（${esc(c.area)}・${esc(c.dir)} / 万馬券${c.manshu.toFixed(0)}%）</option>`
    ).join("");

    const sireSel = document.getElementById("sire-select");
    sireSel.innerHTML = `<option value="">種牡馬：標準（指定なし）</option>` +
      (DATA.sires || []).map(s =>
        `<option value="${esc(s.name)}">父：${esc(s.name)}（芝${s.tw.toFixed(1)}% / ダ${s.dw.toFixed(1)}%）</option>`
      ).join("");

    appState.jockeyId = DATA.jockeys[0]?.id || null;
    readInitialUrl();

    courseSel.value = appState.jyo;
    document.getElementById("surface-select").value = appState.surface;
    document.getElementById("dist-select").value = String(appState.dist);
    sireSel.value = appState.sireName;
    document.getElementById("cond-select").value = appState.cond;
    document.getElementById("style-select").value = appState.style;
    document.getElementById("form-select").value = appState.form;
    document.getElementById("field-select").value = String(appState.fieldSize);
    const initJ = jockeyById.get(appState.jockeyId) || DATA.jockeys[0];
    appState.jockeyId = initJ.id;
    document.getElementById("jockey-input").value = jockeyLabel(initJ);

    // Quick chips for top 6 jockeys & 6 major courses
    document.getElementById("quick-jockeys").innerHTML = DATA.jockeys.slice(0, 6).map(j =>
      `<button type="button" class="chip-btn" data-qj="${esc(j.id)}" aria-pressed="false">${esc(j.name)}</button>`
    ).join("");
    document.querySelectorAll("[data-qj]").forEach(b => { b.onclick = () => selectMainJockey(b.dataset.qj); });

    document.getElementById("quick-courses").innerHTML = ["05", "06", "08", "09", "07", "04"].map(jyo =>
      `<button type="button" class="chip-btn" data-qc="${jyo}" aria-pressed="false">${esc(JYO_NAMES[jyo])}</button>`
    ).join("");
    document.querySelectorAll("[data-qc]").forEach(b => {
      b.onclick = () => {
        appState.jyo = b.dataset.qc;
        courseSel.value = appState.jyo;
        renderWakuButtons();
        renderSinglePrediction();
      };
    });

    // Wire Navigation, Refresh & Controls
    document.querySelectorAll(".nav-btn").forEach(btn => { btn.onclick = () => switchView(btn.dataset.view); });
    attachTablistKeys(document.querySelector(".main-nav"));
    attachTablistKeys(document.querySelector('#race-ev-formation-card [role="tablist"]'));
    document.getElementById("brand-home").onclick = e => { e.preventDefault(); switchView("predict"); };
    document.getElementById("go-today-races").onclick = () => switchView("race");
    document.querySelector(".compare-link")?.addEventListener("click", e => {
      e.preventDefault();
      openCompareBoard();
    });
    window.addEventListener("hashchange", () => {
      if (location.hash === "#compare") openCompareBoard();
      else if (location.hash === "#race" && appState.view !== "race") switchView("race");
    });
    document.getElementById("header-refresh-btn")?.addEventListener("click", refreshAllData);
    document.getElementById("race-refresh-btn")?.addEventListener("click", refreshAllData);

    // Cross-race compare board wiring
    document.getElementById("compare")?.addEventListener("toggle", () => renderJraCompareBoard());
    document.getElementById("place-board")?.addEventListener("toggle", refreshPlaceBoard);
    ["jra-board-sort", "jra-board-open", "jra-board-weights", "jra-board-graded"].forEach(id => {
      document.getElementById(id)?.addEventListener("change", () => renderJraCompareBoard());
    });

    attachJockeyAutocomplete();
    document.getElementById("jockey-clear").onclick = () => {
      const inp = document.getElementById("jockey-input");
      inp.value = "";
      inp.focus();
    };
    courseSel.onchange = e => { appState.jyo = e.target.value; renderWakuButtons(); renderSinglePrediction(); };
    document.getElementById("surface-select").onchange = e => { appState.surface = e.target.value; renderWakuButtons(); renderSinglePrediction(); };
    document.getElementById("dist-select").onchange = e => { appState.dist = Number(e.target.value); renderSinglePrediction(); };
    sireSel.onchange = e => { appState.sireName = e.target.value; renderSinglePrediction(); };
    document.getElementById("cond-select").onchange = e => { appState.cond = e.target.value; renderSinglePrediction(); };
    document.getElementById("style-select").onchange = e => { appState.style = e.target.value; renderSinglePrediction(); };
    document.getElementById("form-select").onchange = e => { appState.form = e.target.value; renderSinglePrediction(); };
    document.getElementById("field-select").onchange = e => { appState.fieldSize = Number(e.target.value); renderSinglePrediction(); };

    document.querySelectorAll("[data-jtab]").forEach(btn => {
      btn.onclick = () => {
        appState.jockeyTab = btn.dataset.jtab;
        document.querySelectorAll("[data-jtab]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        renderJockeyDetailCard(jockeyById.get(appState.jockeyId));
      };
    });

    document.getElementById("copy-url-btn").onclick = async () => {
      syncUrl();
      try {
        await navigator.clipboard.writeText(window.location.href);
        showToast("現在の予想URLをコピーしました");
      } catch {
        showToast("URLをアドレスバーに反映しました");
      }
    };

    setInterval(() => { checkWeights(); checkResults(); renderPlaceBoard(); }, 60000);
    window.addEventListener("pageshow", e => {
      if (e.persisted) { checkWeights(true); checkResults(true); }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        clearJraOddsPoll();
        clearPlacePoll();
      } else {
        refreshPlaceBoard();
        applyLatestWeights();
        checkWeights();
        checkResults();
        if (appState.view === "race") refreshJraOdds({ force: false, silent: true });
      }
    });
    document.getElementById("view-race").addEventListener("focusout", event => {
      if (event.target?.dataset?.ticketKey?.startsWith("3t:")) {
        debouncedEvFormation.flush();
      }
      if (event.target.matches("input, select")) setTimeout(() => {
        applyLatestWeights();
        if (appState.view === "race" && !document.activeElement?.matches("#view-race input")) flushView("race");
      }, 0);
    });
    document.getElementById("race-forecast-summary").addEventListener("click", event => {
      const next = event.target.closest("[data-forecast]")?.dataset.forecast;
      if (!next || next === appState.forecast) return;
      appState.forecast = next;
      renderRaceSimulation();
      renderJraCompareBoard();
    });
    document.getElementById("weight-restore").onclick = () => {
      appState.weightOverrides.clear();
      saveJraOverrides();
      renderQuickWeightGrid();
      renderRaceSimulation();
    };

    // T-4m EV Formation Card controls
    document.getElementById("jra-refresh-odds-btn")?.addEventListener("click", () => {
      refreshJraOdds({ force: true, silent: false });
    });
    document.querySelectorAll("[data-ev-limit]").forEach(btn => {
      btn.onclick = () => {
        const lim = Number(btn.dataset.evLimit);
        if (![20, 40, 60].includes(lim)) return;
        appState.evLimit = lim;
        document.querySelectorAll("[data-ev-limit]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        if (lastJraSim) renderJraEvFormationCard(lastJraSim);
      };
    });
    document.querySelectorAll("[data-ev-order]").forEach(btn => {
      btn.onclick = () => {
        appState.evOrder = btn.dataset.evOrder === "ev" ? "ev" : "prob";
        document.querySelectorAll("[data-ev-order]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        if (lastJraSim) renderJraEvFormationCard(lastJraSim);
      };
    });
    document.getElementById("jra-ev-plus-toggle")?.addEventListener("click", e => {
      appState.evOnlyPlus = !appState.evOnlyPlus;
      e.currentTarget.classList.toggle("is-active", appState.evOnlyPlus);
      e.currentTarget.setAttribute("aria-pressed", String(appState.evOnlyPlus));
      if (lastJraSim) renderJraEvFormationCard(lastJraSim);
    });
    document.querySelectorAll("[data-ev-mode]").forEach(btn => {
      btn.onclick = () => {
        appState.evViewMode = ["list", "wide"].includes(btn.dataset.evMode) ? btn.dataset.evMode : "formation";
        document.querySelectorAll("[data-ev-mode]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-selected", String(act));
        });
        if (lastJraSim) renderJraEvFormationCard(lastJraSim);
      };
    });
    document.getElementById("jra-ev-copy-btn")?.addEventListener("click", async () => {
      const st = lastEvFormationState;
      if (!st?.ranked.items.length) return;
      const jyoName = JYO_NAMES[st.jyo] || st.jyo;
      const title = `${st.date} ${jyoName}${st.race.rno}R 3連単 ${st.orderName}の上位${appState.evLimit}点${appState.evOnlyPlus ? " (EV≥1.0)" : ""}`;
      const text = st.wide
        ? [`${st.date} ${jyoName}${st.race.rno}R ワイド 期待値順（${st.official ? "締切4分前の公式オッズ" : "オッズは3連単からの推定"}）`, ...st.ranked.items.map(t =>
          `${t.code} 期待値${t.ev.toFixed(2)} ${st.official ? `${formatDecimalOdds(t.odds)}〜${formatDecimalOdds(t.oddsMax)}` : `約${formatDecimalOdds(t.odds)}`}倍 確率${formatTriProb(t.prob)}`)].join("\n")
        : formatFormationCopyMemo(st.blocks, { title, totalTickets: st.ranked.items.length });
      try {
        await navigator.clipboard.writeText(text);
        showToast(st.wide ? `ワイド${st.ranked.items.length}点をコピーしました` : `投票フォーメーション（${st.blocks.length}組・${st.ranked.items.length}点）をコピーしました`);
      } catch {
        showToast("クリップボードへのコピーに失敗しました");
      }
    });
    // Lazily populate and release individual ticket DOM inside each formation <details> block.
    document.getElementById("jra-ev-body")?.addEventListener("toggle", event => {
      const details = event.target;
      if (!(details instanceof HTMLDetailsElement) || !details.classList.contains("ev-form-block")) return;
      const slot = details.querySelector("[data-ev-detail-slot]");
      if (!slot) return;
      if (!details.open) {
        slot.innerHTML = "";
        return;
      }
      const idx = Number(details.dataset.evBlockIdx);
      const blk = lastEvFormationState?.blocks?.[idx];
      if (!blk) return;
      slot.innerHTML = renderEvBlockDetailHtml(blk, lastEvFormationState.wakuByU);
    }, true);

    // Stake allocation / dutching simulator controls (lazily rendered when open)
    const syncAllocBudgetButtons = val => {
      document.querySelectorAll("[data-alloc-budget]").forEach(b => {
        const act = Number(b.dataset.allocBudget) === val;
        b.classList.toggle("is-active", act);
        b.setAttribute("aria-pressed", String(act));
      });
    };
    document.getElementById("jra-alloc-panel")?.addEventListener("toggle", () => {
      renderJraAllocationPanel();
    });
    document.getElementById("jra-alloc-budget")?.addEventListener("input", e => {
      const val = Number(e.target.value);
      if (Number.isFinite(val) && val >= 0) {
        appState.allocBudget = Math.min(1000000, Math.floor(val / 100) * 100);
        syncAllocBudgetButtons(appState.allocBudget);
        renderJraAllocationPanel();
      }
    });
    document.querySelectorAll("[data-alloc-budget]").forEach(btn => {
      btn.onclick = () => {
        const val = Number(btn.dataset.allocBudget);
        if (!Number.isFinite(val) || val < 100) return;
        appState.allocBudget = val;
        const inp = document.getElementById("jra-alloc-budget");
        if (inp) inp.value = String(val);
        syncAllocBudgetButtons(val);
        renderJraAllocationPanel();
      };
    });
    document.querySelectorAll("[data-alloc-mode]").forEach(btn => {
      btn.onclick = () => {
        appState.allocMode = btn.dataset.allocMode === "equal" ? "equal" : "dutch";
        document.querySelectorAll("[data-alloc-mode]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        renderJraAllocationPanel();
      };
    });
    document.getElementById("jra-alloc-count")?.addEventListener("change", e => {
      appState.allocCount = e.target.value || "10";
      renderJraAllocationPanel();
    });
    document.getElementById("jra-alloc-copy-btn")?.addEventListener("click", async () => {
      if (!lastAllocResult?.alloc?.allocations?.length) return;
      const { alloc, st } = lastAllocResult;
      const jyoName = JYO_NAMES[st.jyo] || st.jyo;
      const kind = `${st.wide ? "ワイド" : "3連単"} ${st.orderName}の上位${alloc.selectedCount}点`;
      const title = `${st.date} ${jyoName}${st.race.rno}R ${kind} 資金配分`;
      const text = formatAllocationCopyMemo(alloc, { title, wide: st.wide });
      try {
        await navigator.clipboard.writeText(text);
        showToast(`資金配分メモ（${alloc.selectedCount}点・計${alloc.totalStake.toLocaleString("ja-JP")}円）をコピーしました`);
      } catch {
        showToast("クリップボードへのコピーに失敗しました");
      }
    });

    // View 2 controls
    document.getElementById("sim-cond-select").onchange = e => {
      appState.simCond = e.target.value;
      appState.manualCond = e.target.value !== (appState.activeRace?.race?.cond || "良");
      saveJraOverrides();
      renderRaceSimulation();
    };
    document.getElementById("toggle-weights-btn").onclick = () => {
      appState.showWeightGrid = !appState.showWeightGrid;
      renderQuickWeightGrid();
    };
    document.getElementById("reset-race-overrides-btn").onclick = () => {
      if (!appState.activeRace) return;
      debouncedEvFormation.cancel();
      appState.simCond = appState.activeRace.race.cond || "良";
      appState.manualCond = false;
      document.getElementById("sim-cond-select").value = appState.simCond;
      appState.weightOverrides.clear();
      appState.oddsOverrides.clear();
      appState.ticketOdds.clear();
      clearJraOverrides();
      appState.ticketEvFilter = "all";
      document.querySelectorAll("[data-jra-ev-filter]").forEach(b => {
        const act = b.dataset.jraEvFilter === "all";
        b.classList.toggle("is-active", act);
        b.setAttribute("aria-pressed", String(act));
      });
      renderQuickWeightGrid();
      renderRaceSimulation();
      showToast("JRA公式の値にリセットしました");
    };
    document.querySelectorAll("[data-rsort]").forEach(btn => {
      btn.onclick = () => {
        appState.raceSort = btn.dataset.rsort;
        document.querySelectorAll("[data-rsort]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        if (lastJraSim) reorderRunnerTable(lastJraSim);
      };
    });
    document.getElementById("trifecta-head-filter").onchange = e => {
      appState.trifectaHead = e.target.value;
      if (lastJraSim) renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: true, secondary: false });
    };
    document.querySelector("#jra-ticket-coverage .coverage-options")?.addEventListener("click", ({ target }) => {
      const btn = target.closest("[data-tlim]");
      if (!btn) return;
      const lim = Number(btn.dataset.tlim);
      if (!JRA_TICKET_LIMITS.includes(lim)) return;
      appState.ticketLimit = lim;
      if (lastJraSim) renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: true, secondary: false });
    });
    document.querySelectorAll("[data-jra-ev-filter]").forEach(btn => {
      btn.onclick = () => {
        appState.ticketEvFilter = btn.dataset.jraEvFilter;
        document.querySelectorAll("[data-jra-ev-filter]").forEach(b => {
          const act = b.dataset.jraEvFilter === appState.ticketEvFilter;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        if (lastJraSim) renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: true, secondary: false });
      };
    });
    document.getElementById("jra-clear-ev-btn")?.addEventListener("click", () => {
      debouncedEvFormation.cancel();
      appState.ticketOdds.clear();
      saveJraOverrides();
      appState.ticketEvFilter = "all";
      document.querySelectorAll("[data-jra-ev-filter]").forEach(b => {
        const act = b.dataset.jraEvFilter === "all";
        b.classList.toggle("is-active", act);
        b.setAttribute("aria-pressed", String(act));
      });
      if (lastJraSim) {
        renderJraEvFormationCard(lastJraSim);
        renderTicketGrids(lastJraSim.race, lastJraSim.pred);
      } else {
        updateJraEvFilterBadges();
      }
      showToast("入力済みの買い目オッズをクリアしました");
    });
    document.querySelectorAll("[data-ticket]").forEach(btn => {
      btn.onclick = () => {
        appState.secondaryTicket = btn.dataset.ticket;
        document.querySelectorAll("[data-ticket]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        if (lastJraSim) renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: false, secondary: true });
      };
    });
    document.getElementById("secondary-axis-filter")?.addEventListener("change", e => {
      appState.secondaryAxis = e.target.value || "all";
      if (lastJraSim) renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: false, secondary: true });
    });
    document.getElementById("jra-secondary-copy-btn")?.addEventListener("click", async () => {
      const st = lastSecondaryState;
      if (!st?.items?.length) return;
      const kindMap = { quinella: "馬連", wide: "ワイド", exacta: "馬単", trio: "3連複" };
      const kindLbl = kindMap[st.kind] || st.kind;
      const jyoName = JYO_NAMES[st.jyo] || st.jyo || "";
      const axisLbl = st.axisNum != null ? `（軸${st.axisNum}番）` : "";
      const header = `${st.date || ""} ${jyoName}${st.race?.rno ?? ""}R ${kindLbl} 理論確率TOP${st.items.length}${axisLbl}`.trim();
      const autoWide = activeJraAutoOdds()?.wide?.map;
      const lines = [header, ...st.items.map(it => {
        const man = appState.ticketOdds.get(it.key);
        const autoW = it.key.startsWith("w:") ? autoWide?.get(it.code) : null;
        const oddsPart = man != null
          ? ` / 実オッズ${formatDecimalOdds(man)}倍 EV ${(it.prob * man).toFixed(2)}`
          : (autoW ? ` / 4分前${formatDecimalOdds(autoW[0])}〜${formatDecimalOdds(autoW[1])}倍 EV ${(it.prob * autoW[0]).toFixed(2)}` : "");
        return `${it.code}  ${(it.prob * 100).toFixed(2)}%（理論${formatOdds(it.prob)}倍${oddsPart}）`;
      })];
      try {
        await navigator.clipboard.writeText(lines.join("\n"));
        showToast(`${kindLbl} ${st.items.length}点をコピーしました`);
      } catch {
        showToast("クリップボードへのコピーに失敗しました");
      }
    });

    const raceTableWrap = document.getElementById("race-table-wrap");
    raceTableWrap?.addEventListener("input", ({ target }) => {
      if (target?.dataset?.horseOdds !== undefined) handleHorseOddsEvent(target, false);
    });
    raceTableWrap?.addEventListener("change", ({ target }) => {
      if (target?.dataset?.horseOdds !== undefined) handleHorseOddsEvent(target, true);
    });

    const qwGrid = document.getElementById("quick-weight-grid");
    qwGrid?.addEventListener("input", ({ target }) => {
      if (target?.dataset?.qwHw !== undefined || target?.dataset?.qwHwd !== undefined) {
        handleQuickWeightEvent(target, false);
      }
    });
    qwGrid?.addEventListener("change", ({ target }) => {
      if (target?.dataset?.qwHw !== undefined || target?.dataset?.qwHwd !== undefined) {
        handleQuickWeightEvent(target, true);
      }
    });

    const viewRaceEl = document.getElementById("view-race");
    viewRaceEl?.addEventListener("input", ({ target }) => {
      const key = target?.dataset?.ticketKey;
      if (!key) return;
      const prob = parseFloat(target.dataset.ticketProb);
      const val = target.value === "" ? null : parseFloat(target.value);
      const box = target.parentElement;
      const slot = box?.querySelector(".ev-src-slot");
      const out = box?.querySelector("output");
      if (val != null && Number.isFinite(val) && val >= 1) {
        appState.ticketOdds.set(key, val);
        const evMult = prob * val;
        if (slot) slot.innerHTML = srcPill("manual", "手", "手入力オッズ");
        if (out) {
          out.textContent = `EV ${evMult.toFixed(2)}`;
          out.className = `num ${evMult >= 1.0 ? "is-up" : "is-down"}`;
        }
        box?.classList.toggle("has-value", evMult >= 1.0);
      } else {
        appState.ticketOdds.delete(key);
        const auto = activeJraAutoOdds();
        const autoOdds = key.startsWith("3t:")
          ? auto?.map?.get(key.slice(3))
          : (key.startsWith("w:") ? auto?.wide?.map?.get(key.slice(2))?.[0] : null);
        if (autoOdds != null) {
          const evMult = prob * autoOdds;
          if (slot) slot.innerHTML = srcPill("api", "4分前", key.startsWith("w:") ? "締切4分前の公式ワイド下限オッズ" : "締切4分前公式オッズ");
          if (out) {
            out.textContent = `EV ${evMult.toFixed(2)}`;
            out.className = `num ${evMult >= 1.0 ? "is-up" : "is-down"}`;
          }
          box?.classList.toggle("has-value", evMult >= 1.0);
        } else {
          if (slot) slot.innerHTML = "";
          if (out) out.textContent = "";
          box?.classList.remove("has-value");
        }
      }
      saveJraOverrides();
      updateJraEvFilterBadges();
      if (key.startsWith("3t:") && lastJraSim) debouncedEvFormation();
    });
    viewRaceEl?.addEventListener("change", ({ target }) => {
      const key = target?.dataset?.ticketKey;
      if (!key) return;
      if (key.startsWith("3t:")) debouncedEvFormation.flush();
      if (appState.ticketEvFilter !== "all" && lastJraSim) {
        renderTicketGrids(lastJraSim.race, lastJraSim.pred, { trifecta: true, secondary: false });
      }
    });

    // View 3 & 4 controls
    ["hm-metric", "hm-sort"].forEach(id => { document.getElementById(id).onchange = renderCoursesHeatmap; });
    document.getElementById("rank-select").onchange = renderRankings;

    // Initial Render: only render the active tab (other 3 tabs render lazily on first open)
    refreshDataLabels();
    const startInRace = location.hash === "#race" || location.hash === "#compare" || Boolean(appState.urlRaceTarget);
    if (!startInRace) flushView(appState.view);

    document.getElementById("loading-state").hidden = true;
    document.getElementById("app-root").hidden = false;

    if (location.hash === "#compare") {
      openCompareBoard();
    } else if (startInRace) {
      switchView("race");
    }
  } catch (err) {
    const el = document.getElementById("loading-state");
    el.hidden = false;
    el.innerHTML = `<span style="color:var(--down);">データの読み込みに失敗しました (${esc(err.message)})。ページを再読み込みしてください。</span>`;
  }
}

document.addEventListener("DOMContentLoaded", init);
