import { concentration, conditionOnStarters, raceOddsKey, validRaceOdds } from "./race-options.mjs";
import { bindRatingState, motorDayResets, ratingFeatures } from "./ratings.mjs";
import { publicRevision } from "./public-version.mjs?v=3";
import { packWindows, withCourseWindows } from "./racer-windows.mjs?v=1";
import { venueData } from "./venue-data.mjs?v=20261221-1";
import { mountProgramBoard, renderCoverage } from "./program-board.mjs?v=20261229-2";
import { CLASS_MAP, assembleModelContext, effectiveLiveCourses, explainSingle, harville, liveFraction, normalizeWin, predictRace, summarizeRace } from "./race-model.mjs?v=7-support1";
import { formRows, longLogs, refinedRace, roughWaterActive, usableRefinement, usableRoughWater } from "./refine.mjs?v=4";
import { HIGH_CLASS_RE, computeVenueTrend, fetchVenueEnvironment, getJstDate, getSameDayPriorRuns, liveStatus, loadRaceDay, reconcileDay, pickDefaultRace, pickDefaultVenue, resolveExtWeightAge, resolveGradeP, resolveRaceGrade } from "./live-race.mjs?v=20270102-1";
import { allocateBoatStakes, buildBoatFormations, computeSyntheticOdds, evaluateBoatResultEv, extractRaceAutoOdds, fetchBoatOddsFeed, formatBoatCopyMemo, formatBoatStakeMemo, isOlderFeed, isProvisionalOdds, oddsScheduleInfo, rankTopEvTrifectas, rankValueQuinellas, trifectaReturns } from "./live-odds.mjs?v=20270102-1";

const dataGeneration = document.querySelector('meta[name="boat-data-generation"]')?.content;
const activeRosterMeta = document.querySelector('meta[name="boat-active-roster"]')?.content || "";
function dataAsset(name) {
  return "./data/" + (/^[a-f0-9]{16}$/.test(dataGeneration) ? "generation/" + dataGeneration + "/" : "") + name + ".json";
}

/* BOATRATE — Client-side Zero-Leakage Hierarchical Bayes Predictor & 24-Stadium Explorer */
"use strict";

const BRANCH_TO_JCDS = {
  "群馬": ["01"], "埼玉": ["02"], "東京": ["03", "04", "05"], "静岡": ["06"],
  "愛知": ["07", "08"], "三重": ["09"], "福井": ["10"], "滋賀": ["11"],
  "大阪": ["12"], "兵庫": ["13"], "徳島": ["14"], "香川": ["15"],
  "岡山": ["16"], "広島": ["17"], "山口": ["18", "19"], "福岡": ["20", "21", "22"],
  "佐賀": ["23"], "長崎": ["24"],
};

const QUICK_RACER_IDS = [4320, 4238, 4418, 3941, 4502, 4571, 4926, 3415];
const QUICK_STADIUM_JCDS = ["24", "19", "21", "02", "03", "04", "12", "16"];

// Half-width katakana and hiragana to hiragana, for search
const HW_KATA_MAP = {
  "ｱ":"ア","ｲ":"イ","ｳ":"ウ","ｴ":"エ","ｵ":"オ","ｶ":"カ","ｷ":"キ","ｸ":"ク","ｹ":"ケ","ｺ":"コ",
  "ｻ":"サ","ｼ":"シ","ｽ":"ス","ｾ":"セ","ｿ":"ソ","ﾀ":"タ","ﾁ":"チ","ﾂ":"ツ","ﾃ":"テ","ﾄ":"ト",
  "ﾅ":"ナ","ﾆ":"ニ","ﾇ":"ヌ","ﾈ":"ネ","ﾉ":"ノ","ﾊ":"ハ","ﾋ":"ヒ","ﾌ":"フ","ﾍ":"ヘ","ﾎ":"ホ",
  "ﾏ":"マ","ﾐ":"ミ","ﾑ":"ム","ﾒ":"メ","ﾓ":"モ","ﾔ":"ヤ","ﾕ":"ユ","ﾖ":"ヨ",
  "ﾗ":"ラ","ﾘ":"リ","ﾙ":"ル","ﾚ":"レ","ﾛ":"ロ","ﾜ":"ワ","ｦ":"ヲ","ﾝ":"ン",
  "ｧ":"ァ","ｨ":"ィ","ｩ":"ゥ","ｪ":"ェ","ｫ":"ォ","ｯ":"ッ","ｬ":"ャ","ｭ":"ュ","ｮ":"ョ","ｰ":"ー",
  "ｶﾞ":"ガ","ｷﾞ":"ギ","ｸﾞ":"グ","ｹﾞ":"ゲ","ｺﾞ":"ゴ","ｻﾞ":"ザ","ｼﾞ":"ジ","ｽﾞ":"ズ","ｾﾞ":"ゼ","ｿﾞ":"ゾ",
  "ﾀﾞ":"ダ","ﾁﾞ":"ヂ","ﾂﾞ":"ヅ","ﾃﾞ":"デ","ﾄﾞ":"ド","ﾊﾞ":"バ","ﾋﾞ":"ビ","ﾌﾞ":"ブ","ﾍﾞ":"ベ","ﾎﾞ":"ボ",
  "ﾊﾟ":"パ","ﾋﾟ":"ピ","ﾌﾟ":"プ","ﾍﾟ":"ペ","ﾎﾟ":"ポ","ｳﾞ":"ヴ"
};

function normSearch(str) {
  if (!str) return "";
  let s = String(str).replace(/[\s　]+/g, "");
  // Half-width katakana with dakuten/handakuten
  s = s.replace(/[ｦ-ﾟ][ﾞﾟ]?/g, ch => HW_KATA_MAP[ch] || HW_KATA_MAP[ch[0]] || ch);
  // Katakana to Hiragana
  s = s.replace(/[\u30a1-\u30f6]/g, ch => String.fromCharCode(ch.charCodeAt(0) - 0x60));
  return s.toLowerCase();
}

const clip = (p, e = 1e-4) => Math.max(e, Math.min(1 - e, p));
const logit = (p) => { const c = clip(p); return Math.log(c / (1 - c)); };
const sigmoid = (x) => (x >= 0 ? 1 / (1 + Math.exp(-x)) : Math.exp(x) / (1 + Math.exp(x)));

let DATA = null;
let MODEL = null;
let EVALUATION = null;
let EVAL_HISTORY = null;
let BOAT_FEATURES = null;
let REFINEMENT = null; // numbers of refine.mjs that fit MODEL, or null: the forecast model alone
let ROUGH_WATER = null; // live rough-water adjustment (rough_water.json) when matching MODEL and REFINEMENT
let LONG_FORECAST = null; // all of long_forecast.json, only where the venue files do not bring it
let FORM_STATE = null; // all of form_state.json with the full roster. Before that every venue file brings its part
let TODAY = null;
let OFFICIAL_TODAY_RAW = null;
let ACTIVE_RACE = null;
let ACTIVE_ENV = null;
let envRequestSeq = 0;
let envFetchedKey = null;
let pendingEnvForceRefresh = false;
let userEditedRaceSlots = false;
const RACE_DAY_CACHE = new Map();
const RACE_DAY_CACHE_MAX = 5;
let raceDayRequest = 0;
let followingToday = true;
let previewEnabled = true;
let siteOn = false; // the forecast with the venue's own exhibition times
let siteForecast = null;
let conditionalStarters = false;
let detailedRace = true;
let fullTickets = false;
let loadBuildAnalytics;
let partialRoster = false;
let activeRosterDate = null;
let activeCoveredIds = new Set();
let fullRosterLoaded = false;
let featureBundleFailed = false;
let ensureFullRoster;

let venues;
const waiting = new Map();
let startProgram;
let racerById = new Map();
let stadiumById = new Map();
let searchIndex = null;
const viewDirty = { predict: true, race: true, raceSlots: true, stadiums: true, analytics: true };
let lastBeforeCache = null;
let lastBoatSim = null;
let lastBoatEvState = null;
let urlRaceTarget = null;
let programBoard;
let lastBoatUpset = null;
let BOAT_ODDS_FEED = null;
let boatOddsFetchInFlight = null;
let boatGridStale = false;
let boatOddsPollTimer = null;
let boatOddsLastFetchedAt = 0;
let noRaceDay = false;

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

function syncWindSelectState() {
  const speedEl = document.getElementById("race-wind-speed");
  const selEl = document.getElementById("race-wind-select");
  if (!speedEl || !selEl) return;
  const hasNum = inputValue(speedEl) !== null;
  selEl.disabled = hasNum;
  selEl.title = hasNum ? "数値の風速(m/s)が入力されているため、こちらを優先使用しています" : "";
}

function enablePreviewIfDisabled() {
  if (previewEnabled) return;
  previewEnabled = true;
  const btn = document.getElementById("preview-mode-btn");
  if (btn) btn.setAttribute("aria-pressed", "true");
  showToast("展示反映モードをONに切り替えました");
}

function debounce(fn, wait = 100) {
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
  return debounced;
}
const debouncedRaceSim = debounce(() => renderRaceSimulation(), 100);

function getLocalAffinity(reg, jcd) {
  return venues.get(jcd)?.affinity[reg] ?? null;
}

function getLocalCourseCount(reg, jcd, course) {
  return venues.get(jcd)?.courses[reg]?.[course - 1] ?? null;
}

// Never show the last venue's probabilities under a new selection. The callback
// renders current inputs only, even when requests finish in the reverse order.
function venueReady(view, jcd) {
  const panel = document.getElementById("view-" + view);
  const status = document.getElementById(view + "-venue-status");
  const ready = venues.has(jcd);
  panel.classList.toggle("venue-pending", !ready);
  status.hidden = ready;
  if (ready) {
    waiting.delete(view);
    return true;
  }
  if (waiting.get(view) === jcd) return false;
  waiting.set(view, jcd);
  status.textContent = stadiumById.get(jcd).name + "の当地成績を読み込んでいます…";
  if (view === "race") {
    lastBoatSim = null;
    document.getElementById("race-model-mode").textContent = "計算準備中";
  }
  venues.ensure(jcd).then(() => {
    if (waiting.get(view) !== jcd) return;
    waiting.delete(view);
    viewDirty[view] = true;
    if (appState.view === view) flushView(view);
  }, () => {
    if (waiting.get(view) !== jcd) return;
    waiting.delete(view);
    status.textContent = "当地成績を取得できませんでした。";
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "chip-btn";
    retry.textContent = "再読み込み";
    retry.onclick = () => { viewDirty[view] = true; flushView(view); };
    status.append(retry);
  });
  return false;
}

const appState = {
  view: "predict",
  racerId: 4320,
  jcd: "24",
  course: 1,
  term: "1y",
  season: "",
  wind: "",
  exhRank: "",
  motor2ren: null,
  raceJcd: "24",
  raceSeason: "",
  raceWind: "",
  trifectaHead: "all",
  ticketLimit: 15,
  evFilter: "all",
  evViewMode: "list",
  evQuinellaShowAll: false,
  stakeSource: "ev10",
  stakeMode: "dutch",
  stakeBudget: 3000,
  manualEnv: { wind: false, wave: false, grade: false },
  raceSlots: [
    { reg: 4320, motor: null, exh: null },
    { reg: 4238, motor: null, exh: null },
    { reg: 4418, motor: null, exh: null },
    { reg: 3941, motor: null, exh: null },
    { reg: 4350, motor: null, exh: null },
    { reg: 3897, motor: null, exh: null },
  ],
};

const BOAT_STAKE_PREFS_KEY = "boatrate:stake-prefs";
const VALID_STAKE_SOURCES = new Set(["ev10", "evplus", "prob6", "prob10", "prob15", "quinella"]);
function loadBoatStakePrefs() {
  try {
    const raw = localStorage.getItem(BOAT_STAKE_PREFS_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (saved && typeof saved === "object") {
      if (VALID_STAKE_SOURCES.has(saved.source)) appState.stakeSource = saved.source;
      if (saved.mode === "equal" || saved.mode === "dutch") appState.stakeMode = saved.mode;
      const b = Math.floor((Number(saved.budget) || 0) / 100) * 100;
      if (Number.isFinite(b) && b >= 100 && b <= 1000000) appState.stakeBudget = b;
    }
  } catch { /* Storage may be disabled or corrupted. */ }
}
function saveBoatStakePrefs() {
  try {
    localStorage.setItem(BOAT_STAKE_PREFS_KEY, JSON.stringify({
      source: appState.stakeSource,
      mode: appState.stakeMode,
      budget: appState.stakeBudget,
    }));
  } catch { /* Storage may be disabled. */ }
}
loadBoatStakePrefs();

function srcPill(kind, label, title = "") {
  return `<span class="src-pill is-${kind}"${title ? ` title="${escapeHTML(title)}"` : ""}>${escapeHTML(label)}</span>`;
}

/** The official handbook pads each name to eight characters. */
function tidyName(name) {
  return name.split(/　{2,}/).map(part => part.replaceAll("　", "")).join(" ");
}

function unpackRacer(arr) {
  return {
    reg: arr[0],
    name: tidyName(arr[1]),
    kana: arr[2],
    branch: arr[3],
    grade: arr[4],
    gender: arr[5],
    age: arr[6],
    ability: arr[7],
    wr1y: arr[8],
    eff_wr: arr[9],
    st1y: arr[10],
    courses: arr[11], // [n_eff, kw, k2, k3, eff_st, r1_1y, n_1y, t2_1y, t3_1y, r1_6m, n_6m, r1_3y, n_3y]
    features: arr[13],
    methods34: arr[14],
    entryChanges: arr[15],
    adv: arr[12],     // [c1_nige, c1_sasare, c1_makurare, c2_nigashi, maezuke]
  };
}

function predictOne(racer, jcd, course, opts = {}) {
  const s = stadiumById.get(jcd);
  if (MODEL) {
    const wind = WIND_VALUES[Object.keys(DATA.wind).indexOf(opts.wind)];
    const ctx = modelContext(racer, s, course, course, opts.season, "general", wind);
    const motor = typeof opts.motor2ren === "number" && opts.motor2ren >= 0 && opts.motor2ren <= 100
      ? opts.motor2ren : null;
    const extSingle = [null, null, null, null, null, null, null, null, racer.age ?? null, CLASS_MAP[racer.grade] ?? -0.33];
    const forecast = explainSingle(
      MODEL,
      [course, course, motor, null, null, null, null, null, null, "", extSingle, null],
      ctx,
      s,
      opts.season || "",
    );
    const locArr = getLocalAffinity(racer.reg, jcd);
    return {
      win: forecast.win, top2: forecast.top2, top3: forecast.top3,
      breakdown: { pNat: forecast.pNat, pVen: forecast.pVen, nEff: ctx[0][0][2][0], isHome: ctx[5],
        locArr, terms: forecast.terms },
    };
  }
  const ci = course - 1;
  const cs = String(course);
  const P = DATA.params;
  const isHome = (BRANCH_TO_JCDS[racer.branch] || []).includes(jcd) ? 1.0 : 0.0;
  const locArr = getLocalAffinity(racer.reg, jcd); // [n, r1, t2, t3, avg_st, d_loc_w, d_loc_2, d_loc_3]

  const season = opts.season || "";
  const wind = opts.wind || "";
  const exhRank = opts.exhRank || ""; // "best" | "close" | "slow" | ""
  const motor2ren = opts.motor2ren;   // number | null

  const probs = {};
  let breakdown = null;

  ["win", "top2", "top3"].forEach((tgt, ti) => {
    const pNat = P.nat_baseline[cs][tgt];
    const L0 = logit(pNat);

    const anArr = ti === 0 ? s.an_w : (ti === 1 ? s.an_2 : s.an_3);
    const r3Arr = ti === 0 ? s.r3_w : (ti === 1 ? s.r3_2 : s.r3_3);
    let pVen = (0.7 * anArr[ci] + 0.3 * r3Arr[ci]) / 100;
    if (ti === 0 && season && s.seas[season]) {
      pVen = 0.55 * pVen + 0.45 * (s.seas[season][ci] / 100);
    }
    const dVen = logit(pVen) - L0;

    // Optional wind shift
    let dWind = 0;
    if (wind && DATA.wind[wind]) {
      const natW = DATA.nat[cs].win_pct / 100;
      const windW = DATA.wind[wind][ci] / 100;
      const scale = ti === 0 ? 0.7 : (ti === 1 ? 0.45 : 0.3);
      dWind = scale * (logit(windW) - logit(natW));
    }

    // Optional exhibition time rank shift (empirical 28,233-race lift, conservatively scaled by 0.65)
    let dExh = 0;
    if (exhRank && DATA.exh[cs]) {
      const keyMap = { best: "1位(一番時計)", close: "僅差(+0.01~0.03)", slow: "それ以外" };
      const ek = keyMap[exhRank];
      if (ek && DATA.exh[cs][ek]) {
        const pKey = ti === 2 ? "top3_pct" : "win_pct";
        const natRef = ti === 2 ? DATA.nat[cs].top3_pct : DATA.nat[cs].win_pct;
        const empP = DATA.exh[cs][ek][pKey] / 100;
        const scale = ti === 0 ? 0.65 : (ti === 1 ? 0.50 : 0.55);
        dExh = scale * (logit(empP) - logit(natRef / 100));
      }
    }

    // Optional motor 2-ren rate shift (centered at 35.0%, conservative empirical slope 0.018/pt)
    let dMotor = 0;
    if (typeof motor2ren === "number" && !Number.isNaN(motor2ren)) {
      const clamped = Math.max(0, Math.min(80, motor2ren));
      const slopeM = ti === 0 ? 0.018 : (ti === 1 ? 0.016 : 0.014);
      dMotor = slopeM * (clamped - 35.0);
    }

    const cData = racer.courses[ci];
    const nEff = cData[0];
    const kEff = ti === 0 ? cData[1] : (ti === 1 ? cData[2] : cData[3]);
    const effSt = cData[4];
    const effWr = racer.eff_wr;

    const slope = P.prior_wr_slope[tgt][cs];
    const pPrior = sigmoid(L0 + slope * (effWr - 5.45));
    const tau = P.tau_by_course[cs];
    const pEb = (kEff + tau * pPrior) / (nEff + tau);
    const dRacer = logit(pEb) - L0;
    const dWr = effWr - 5.45;
    const dAb = racer.ability > 0 ? (racer.ability - 55.0) / 10.0 : 0.0;
    const dSt = (P.course_avg_st[cs] - effSt) * 10.0;
    const dLocal = locArr ? locArr[5 + ti] : 0.0;

    const w = P.weights[tgt][cs];
    const cRacer = w.w_racer_eb * dRacer + w.w_wr * dWr + w.w_ability * dAb;
    const cVenue = w.w_venue * dVen;
    const cSt = w.w_st * dSt;
    const cLocal = w.w_local * dLocal;
    const cHome = w.w_home * isHome;

    const z = L0 + w.intercept_adj + cRacer + cVenue + cSt + cLocal + cHome + dWind + dExh + dMotor;
    probs[tgt] = sigmoid(z) * 100;

    if (tgt === "win") {
      const se = Math.sqrt(1.0 / Math.max(10.0, nEff + tau) + 0.025);
      breakdown = {
        pNat: pNat * 100,
        pVen: pVen * 100,
        pEb: pEb * 100,
        nEff,
        effSt,
        isHome: Boolean(isHome),
        locArr,
        ciLo: sigmoid(z - 1.28 * se) * 100,
        ciHi: sigmoid(z + 1.28 * se) * 100,
        terms: [
          { label: "選手コース実力", val: cRacer },
          { label: `${s.name} ${course}C水面`, val: cVenue },
          { label: `ST力 (推定${effSt.toFixed(3)})`, val: cSt },
          { label: "当地相性", val: cLocal },
          { label: "地元支部効果", val: cHome },
          { label: "風・展示・機力補正", val: dWind + dExh + dMotor },
        ],
      };
    }
  });

  if (probs.top2 < probs.win) probs.top2 = probs.win;
  if (probs.top3 < probs.top2) probs.top3 = probs.top2;
  return { win: probs.win, top2: probs.top2, top3: probs.top3, breakdown };
}

function buildVerdict(racer, stadium, course, res) {
  const w = res.win;
  const nat = res.breakdown.pNat;
  const diff = w - nat;
  const venDiff = res.breakdown.pVen - nat;
  const parts = [];

  if (course === 1) {
    if (w >= 78) parts.push(`<strong>1コースの推定勝率が高い条件</strong>です。${racer.name}の1コース地力が全国平均(${nat.toFixed(1)}%)を大きく引き上げています。`);
    else if (w >= 62) parts.push(`<strong>軸として信頼できるイン水準</strong>です。選手力と水面のバランスが良好です。`);
    else if (w >= 46) parts.push(`<strong>標準〜やや警戒が必要なイン戦</strong>です。2・3コースの攻めや展示気配を合わせて確認したい水準です。`);
    else parts.push(`<strong>波乱含みのイン戦（逃げ苦戦傾向）</strong>です。差し・捲りの頭まで視野に入ります。`);
  } else {
    if (diff >= 6) parts.push(`<strong>${course}コース巧者として明確な上積み（全国比+${diff.toFixed(1)}pt）</strong>があります。1着や連対の軸の候補になります。`);
    else if (diff >= 2) parts.push(`全国平均(${nat.toFixed(1)}%)を上回る好相性コースです。3連対率${res.top3.toFixed(1)}%で舟券の軸候補になります。`);
    else if (diff <= -3) parts.push(`${course}コースでは全国平均を下回る苦戦傾向です。展開待ちや紐評価が現実的です。`);
    else parts.push(`${course}コースの標準的な実力帯です。モーター気配や展示タイム次第で着順が動きます。`);
  }

  if (venDiff >= 3) parts.push(`${stadium.name}の${course}Cは全国屈指の追い風水面(${res.breakdown.pVen.toFixed(1)}%)。`);
  else if (venDiff <= -4) parts.push(`${stadium.name}の${course}Cは全国より厳しい水面(${res.breakdown.pVen.toFixed(1)}%)のため割引反映済み。`);

  if (res.breakdown.isHome) parts.push(`地元支部(${racer.branch})の水面傾向を反映しています。`);
  return parts.join(" ");
}

const racerLabel = r => `${r.name} (${r.reg})`;

/* ---------- Autocomplete Helper (Works for both Main & 6-Boat Slots) ---------- */
function attachRacerAutocomplete(inputEl, listEl, selected, onSelect) {
  let hiIdx = -1;
  let currentMatches = [];
  let typed = ""; // Entered since the field was opened. The name already in it is not a search.
  let closing = null;

  function renderList() {
    const searchIndex = getSearchIndex();
    const q = normSearch(typed);
    if (!q) {
      // Show top 12 by win_rate
      currentMatches = searchIndex.slice(0, 12);
    } else {
      const exact = [];
      const prefix = [];
      const partial = [];
      for (let i = 0; i < searchIndex.length; i++) {
        const item = searchIndex[i];
        if (item.regStr === q || item.nName === q) exact.push(item);
        else if (item.regStr.startsWith(q) || item.nName.startsWith(q) || item.nKana.startsWith(q)) prefix.push(item);
        else if (item.haystack.includes(q)) partial.push(item);
        if (exact.length + prefix.length + partial.length >= 40) break;
      }
      currentMatches = [...exact, ...prefix, ...partial].slice(0, 14);
    }

    hiIdx = currentMatches.length > 0 ? 0 : -1;
    if (currentMatches.length === 0) {
      listEl.innerHTML = `<div class="ac-item" role="option" aria-disabled="true"><span class="ac-item-meta">該当する選手が見つかりません</span></div>`;
    } else {
      listEl.innerHTML = currentMatches.map((m, idx) => `
        <button type="button" class="ac-item ${idx === hiIdx ? "is-hi" : ""}" data-idx="${idx}" role="option">
          <span class="ac-item-main">
            <span class="grade-tag g-${m.grade}">${m.grade}</span>
            <span class="ac-item-name">${m.name}</span>
            <span class="ac-item-meta mono">${m.reg}</span>
          </span>
          <span class="ac-item-meta num">${m.branch}${m.gender === "F" ? "・女" : ""} / ${m.wr.toFixed(2)}</span>
        </button>
      `).join("");
      listEl.querySelectorAll(".ac-item[data-idx]").forEach(btn => {
        btn.onmousedown = (ev) => {
          ev.preventDefault();
          pick(Number(btn.dataset.idx));
        };
      });
    }
    listEl.classList.add("is-open");
    inputEl.setAttribute("aria-expanded", "true");
  }

  function closeList() {
    listEl.classList.remove("is-open");
    inputEl.setAttribute("aria-expanded", "false");
  }

  const debouncedRender = debounce(renderList, 80);

  function loadAllRacers() {
    if (!partialRoster) return;
    ensureFullRoster?.().then(ok => {
      if (ok && listEl.classList.contains("is-open")) renderList();
    });
  }

  function pick(idx) {
    if (idx < 0 || idx >= currentMatches.length) return;
    debouncedRender.cancel();
    const item = currentMatches[idx];
    inputEl.value = racerLabel(item);
    closeList();
    onSelect(item.reg);
  }

  inputEl.addEventListener("focus", () => {
    clearTimeout(closing);
    debouncedRender.cancel();
    typed = "";
    inputEl.select();
    renderList();
    loadAllRacers();
  });
  inputEl.addEventListener("input", () => {
    typed = inputEl.value;
    debouncedRender();
    if (typed.trim()) loadAllRacers();
  });
  inputEl.addEventListener("blur", () => {
    debouncedRender.cancel();
    closing = setTimeout(() => {
      closeList();
      inputEl.value = racerLabel(selected()); // Text left without a choice must not stand for the racer in use.
    }, 140);
  });
  inputEl.addEventListener("keydown", (e) => {
    // Keys that convert Japanese input belong to the input method.
    if (e.isComposing || e.keyCode === 229 || !listEl.classList.contains("is-open")) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      hiIdx = Math.min(currentMatches.length - 1, hiIdx + 1);
      updateHi();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      hiIdx = Math.max(0, hiIdx - 1);
      updateHi();
    } else if (e.key === "Enter") {
      e.preventDefault();
      pick(hiIdx);
    } else if (e.key === "Escape") {
      closeList();
    }
  });

  function updateHi() {
    listEl.querySelectorAll(".ac-item[data-idx]").forEach((el, i) => {
      el.classList.toggle("is-hi", i === hiIdx);
      if (i === hiIdx) el.scrollIntoView({ block: "nearest" });
    });
  }
}

/* ---------- View 1: Single Predictor Rendering ---------- */
function renderCourseButtons() {
  const wrap = document.getElementById("course-grid");
  wrap.innerHTML = "";
  for (let c = 1; c <= 6; c++) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `course-btn ${appState.course === c ? "is-active" : ""}`;
    btn.setAttribute("aria-pressed", String(appState.course === c));
    btn.innerHTML = `<span class="boat-pill b${c}">${c}</span>`;
    btn.onclick = () => {
      appState.course = c;
      renderCourseButtons();
      renderSinglePrediction();
      syncUrl();
    };
    wrap.appendChild(btn);
  }
  const nat = DATA.params.nat_baseline[String(appState.course)].win * 100;
  document.getElementById("course-nat-hint").textContent = `全国平均 ${nat.toFixed(1)}%`;
}

function renderQuickChips() {
  const rWrap = document.getElementById("quick-racers");
  rWrap.innerHTML = QUICK_RACER_IDS.filter(id => racerById.has(id)).map(id => {
    const r = racerById.get(id);
    return `<button type="button" class="chip-btn ${appState.racerId === id ? "is-active" : ""}" data-rid="${id}">${r.name}</button>`;
  }).join("");
  rWrap.querySelectorAll(".chip-btn").forEach(btn => {
    btn.onclick = () => selectMainRacer(Number(btn.dataset.rid));
  });

  const sWrap = document.getElementById("quick-stadiums");
  sWrap.innerHTML = QUICK_STADIUM_JCDS.filter(j => stadiumById.has(j)).map(j => {
    const s = stadiumById.get(j);
    return `<button type="button" class="chip-btn ${appState.jcd === j ? "is-active" : ""}" data-jcd="${j}">${s.name}</button>`;
  }).join("");
  sWrap.querySelectorAll(".chip-btn").forEach(btn => {
    btn.onclick = () => selectMainStadium(btn.dataset.jcd);
  });
}

function selectMainRacer(regId) {
  if (!racerById.has(regId)) return;
  appState.racerId = regId;
  document.getElementById("racer-input").value = racerLabel(racerById.get(regId));
  renderQuickChips();
  renderSinglePrediction();
  syncUrl();
}

function selectMainStadium(jcd) {
  if (!stadiumById.has(jcd)) return;
  appState.jcd = jcd;
  document.getElementById("stadium-select").value = jcd;
  renderQuickChips();
  renderSinglePrediction();
  syncUrl();
}

function renderSinglePrediction() {
  const r = racerById.get(appState.racerId);
  const s = stadiumById.get(appState.jcd);
  if (!r || !s || !venueReady("predict", s.jcd)) return;
  if (featureBundleFailed) {
    document.getElementById("res-title").textContent = `${r.name} × ${s.name} × ${appState.course}コース`;
    document.getElementById("res-win-val").textContent = "—";
    document.getElementById("res-top2-val").textContent = "—";
    document.getElementById("res-top3-val").textContent = "—";
    document.getElementById("res-verdict").textContent =
      "特徴量またはモデルの取得に失敗したため、不完全な状態での予測を停止しています。ページを再読み込みしてください。";
    document.getElementById("factor-list").innerHTML = "";
    return;
  }
  if (partialRoster && !activeCoveredIds.has(r.reg)) {
    ensureFullRoster?.();
    return;
  }

  const res = predictOne(r, appState.jcd, appState.course, {
    season: appState.season,
    wind: appState.wind,
    exhRank: appState.exhRank,
    motor2ren: appState.motor2ren,
  });
  const b = res.breakdown;

  document.getElementById("stadium-quick-meta").textContent = `${s.water} / 1C ${s.an_w[0].toFixed(1)}%`;

  // Header
  const pill = document.getElementById("res-course-pill");
  pill.className = `boat-pill boat-pill-lg b${appState.course}`;
  pill.textContent = appState.course;
  document.getElementById("res-title").textContent = `${r.name} × ${s.name} × ${appState.course}コース`;

  const badges = [
    `<span class="grade-tag g-${escapeHTML(r.grade)}">${escapeHTML(r.grade)}</span>`,
    `<span class="badge-soft mono">登番 ${r.reg}</span>`,
    `<span class="badge-soft">${escapeHTML(r.branch)}支部${r.gender === "F" ? "・女子" : ""}</span>`,
    `<span class="badge-soft num">1年勝率 ${r.wr1y.toFixed(2)}</span>`,
    `<span class="badge-soft num">能力指数 ${r.ability}</span>`,
  ];
  if (b.isHome) badges.push(`<span class="badge-soft badge-home">地元水面</span>`);
  document.getElementById("res-badges").innerHTML = badges.join("");

  // Ring Gauge (circumference = 2 * pi * 50 = 314.16)
  const C = 314.16;
  const offset = C * (1 - Math.max(0, Math.min(100, res.win)) / 100);
  const arc = document.getElementById("win-ring-arc");
  arc.style.strokeDashoffset = offset.toFixed(2);
  arc.style.stroke = res.win >= 60 ? "var(--up)" : (res.win >= 20 ? "var(--teal)" : "var(--navy)");

  document.getElementById("res-win-val").textContent = res.win.toFixed(1);
  document.getElementById("res-top2-val").textContent = `${res.top2.toFixed(1)}%`;
  document.getElementById("res-top3-val").textContent = `${res.top3.toFixed(1)}%`;

  const natT2 = DATA.params.nat_baseline[String(appState.course)].top2 * 100;
  const natT3 = DATA.params.nat_baseline[String(appState.course)].top3 * 100;
  const d2 = res.top2 - natT2;
  const d3 = res.top3 - natT3;
  document.getElementById("res-top2-diff").innerHTML = `全国比 <span class="${d2 >= 0 ? "is-up" : "is-down"}">${d2 >= 0 ? "+" : ""}${d2.toFixed(1)}pt</span>`;
  document.getElementById("res-top3-diff").innerHTML = `全国比 <span class="${d3 >= 0 ? "is-up" : "is-down"}">${d3 >= 0 ? "+" : ""}${d3.toFixed(1)}pt</span>`;

  const fairOdds = (100 / Math.max(res.win, 0.00001)).toFixed(2);
  document.getElementById("res-meta-line").innerHTML = `
    ${MODEL ? "<span>出走表モード</span>" : `<span>80%信頼区間 <strong>${b.ciLo.toFixed(1)}〜${b.ciHi.toFixed(1)}%</strong></span>`}
    <span>理論単勝オッズ: <strong>${fairOdds}倍</strong></span>
    <span>有効進入数: <strong>${b.nEff.toFixed(1)}走</strong></span>
  `;

  document.getElementById("res-verdict").innerHTML = buildVerdict(r, s, appState.course, res);

  // Diverging Factor Bars
  document.getElementById("res-nat-base").textContent = `全国${appState.course}C基準 ${b.pNat.toFixed(1)}% → 場基準 ${b.pVen.toFixed(1)}%`;
  const maxAbs = Math.max(1.1, ...b.terms.map(t => Math.abs(t.val)));
  document.getElementById("factor-list").innerHTML = b.terms.map(t => {
    const halfPct = Math.min(48, (Math.abs(t.val) / maxAbs) * 48);
    const pos = t.val >= 0;
    const isZero = Math.abs(t.val) < 0.004;
    const style = pos ? `left:50%;width:${halfPct.toFixed(1)}%` : `left:${(50 - halfPct).toFixed(1)}%;width:${halfPct.toFixed(1)}%`;
    return `
      <div class="factor-row">
        <span class="factor-name">${escapeHTML(t.label)}</span>
        <div class="div-bar-track">
          <span class="div-bar-axis"></span>
          ${isZero ? "" : `<span class="div-bar-fill ${pos ? "is-pos" : "is-neg"}" style="${style}"></span>`}
        </div>
        <span class="factor-val mono ${isZero ? "is-flat" : (pos ? "is-up" : "is-down")}">${t.val >= 0 ? "+" : ""}${t.val.toFixed(3)}</span>
      </div>`;
  }).join("");

  // Left Detail Card: Racer 6-Course Table
  document.getElementById("racer-detail-title").textContent = `${r.name} コース別公式実績`;
  document.getElementById("racer-detail-sub").textContent = `全体平均ST ${r.st1y.toFixed(3)} / 年齢 ${r.age}歳`;

  document.getElementById("racer-courses-list").innerHTML = r.courses.map((cd, idx) => {
    const c = idx + 1;
    let wCnt, nCnt;
    if (appState.term === "6m") { wCnt = cd[9]; nCnt = cd[10]; }
    else if (appState.term === "3y") { wCnt = cd[11]; nCnt = cd[12]; }
    else { wCnt = cd[5]; nCnt = cd[6]; }
    const winP = nCnt > 0 ? (wCnt / nCnt) * 100 : 0;
    const t3P = cd[6] > 0 ? (cd[8] / cd[6]) * 100 : 0;
    const sel = c === appState.course;
    return `
      <div class="c-row ${sel ? "is-selected" : ""}" style="cursor:pointer;" data-pick-course="${c}">
        <span class="boat-pill b${c}">${c}</span>
        <div>
          <div class="c-row-top num">
            <span><strong>${winP.toFixed(1)}%</strong> <span class="c-row-sub">(${wCnt}勝/${nCnt}走)</span></span>
            <span class="c-row-sub">1年3連 ${t3P.toFixed(0)}% ・ ST ${cd[4].toFixed(2)}</span>
          </div>
          <div class="bar-bg"><div class="bar-fg" style="width:${Math.min(100, winP).toFixed(1)}%"></div></div>
        </div>
      </div>`;
  }).join("");

  document.querySelectorAll("#racer-courses-list [data-pick-course]").forEach(el => {
    bindRowActivation(el, () => {
      appState.course = Number(el.dataset.pickCourse);
      renderCourseButtons();
      renderSinglePrediction();
      syncUrl();
    });
  });

  const [nige, sasare, makurare, nigashi, maezuke] = r.adv;
  const period = DATA.meta.model_as_of ? `${DATA.meta.from}〜${DATA.meta.to}` : "直近6ヶ月";
  const direct = getLocalCourseCount(r.reg, s.jcd, appState.course) ?? b.locArr?.[8]?.[appState.course - 1];
  const more = r.methods34 ? `<div>3C 捲り ${r.methods34[0]}%・捲り差し ${r.methods34[1]}% ｜ 4C 捲り ${r.methods34[2]}%・捲り差し ${r.methods34[3]}%</div>` : "";
  const directHtml = direct ? `<div><strong>${appState.course}C当地直接実測</strong> ${direct[1]}勝 / ${direct[0]}走${direct[0] ? ` ・ 2連 ${(100 * direct[2] / direct[0]).toFixed(1)}% ・ 3連 ${(100 * direct[3] / direct[0]).toFixed(1)}%` : ""}</div>` : "";
  const locHtml = b.locArr
    ? `<div><strong>${escapeHTML(s.name)} 当地実測（全コース）</strong> ${b.locArr[1]}勝/${b.locArr[0]}走 (${(b.locArr[1]/b.locArr[0]*100).toFixed(1)}%) ・ 3連対 ${(b.locArr[3]/b.locArr[0]*100).toFixed(1)}% ・ ST ${b.locArr[4].toFixed(3)}</div>`
    : `<div><strong>${escapeHTML(s.name)} 当地実測（全コース）</strong> 出走データなし（全国コース実力＋場特性で算出）</div>`;
  document.getElementById("racer-extra-info").innerHTML = `
    <div><strong>${period} 決まり手</strong> 1C逃げ ${nige ?? "-"}%（差され ${sasare ?? "-"}% / 捲られ ${makurare ?? "-"}%）</div>
    <div>2C逃がし率 <strong>${nigashi ?? "-"}%</strong> ｜ 4〜6枠 前付け率 <strong>${maezuke ?? 0}%</strong></div>
    ${more}
    ${locHtml}
    ${directHtml}
  `;

  // Right Detail Card: Stadium 6-Course Profile
  document.getElementById("stadium-detail-title").textContent = `${s.name}ボートレース場 コース特性`;
  document.getElementById("stadium-detail-sub").textContent = `${s.area}地区 ・ ${s.water} ・ 干満差${s.tide} ・ ${s.motor}モーター`;
  document.getElementById("stadium-manshu-badge").textContent = `万舟率 ${s.manshu.toFixed(1)}% / 平均 ${s.avg3t.toLocaleString()}円`;

  document.getElementById("stadium-courses-list").innerHTML = s.an_w.map((v, idx) => {
    const c = idx + 1;
    const sel = c === appState.course;
    return `
      <div class="c-row ${sel ? "is-selected" : ""}">
        <span class="boat-pill b${c}">${c}</span>
        <div>
          <div class="c-row-top num">
            <span>通年 <strong>${v.toFixed(1)}%</strong> <span class="c-row-sub">(3ヶ月 ${s.r3_w[idx].toFixed(1)}%)</span></span>
            <span class="c-row-sub">2連 ${s.an_2[idx].toFixed(1)}% ・ 3連 ${s.an_3[idx].toFixed(1)}%</span>
          </div>
          <div class="bar-bg"><div class="bar-fg" style="width:${Math.min(100, v).toFixed(1)}%"></div></div>
        </div>
      </div>`;
  }).join("");

  document.getElementById("stadium-season-grid").innerHTML = [
    ["春 1C", s.seas.spring[0]],
    ["夏 1C", s.seas.summer[0]],
    ["秋 1C", s.seas.autumn[0]],
    ["冬 1C", s.seas.winter[0]],
  ].map(([lbl, val]) => `
    <div class="season-cell">
      <div class="season-cell-label">${lbl}</div>
      <div class="season-cell-val">${val.toFixed(1)}%</div>
    </div>`).join("");

  document.getElementById("stadium-extra-info").innerHTML = `
    <div><strong>決まり手傾向:</strong> 1C逃げ ${s.km[0]}% / 2C差し ${s.km[1]}%・捲り ${s.km[2]}% / 3C捲り ${s.km[3]}%・捲差 ${s.km[4]}% / 4C捲り ${s.km[5]}%</div>
    <div><strong>気象・配当実測:</strong> 平均風速 ${s.wind}m ・ 平均波高 ${s.wave}cm ・ 3連単1番人気的中 ${s.pop1}%</div>
  `;
}

/* ---------- View 2: 6-Boat Full Race Simulator ---------- */
const EV_ODDS = new Map();
let savedOdds = {};

function readSavedOdds() {
  try {
    return JSON.parse(sessionStorage.getItem(raceOddsKey(ACTIVE_RACE))) || {};
  } catch {
    return {};
  }
}

function persistOdds() {
  const key = raceOddsKey(ACTIVE_RACE);
  if (!key) return;
  try {
    if (Object.keys(savedOdds).length) sessionStorage.setItem(key, JSON.stringify(savedOdds));
    else sessionStorage.removeItem(key);
  } catch { /* The entered odds remain usable when storage is unavailable. */ }
}

function recordOdds(key, odds) {
  const ids = (key.match(/[1-6]/g) || []).map(frame => appState.raceSlots[Number(frame) - 1]?.reg);
  if (odds === null) delete savedOdds[key];
  else if (ids.every(Boolean)) savedOdds[key] = { odds, ids };
  persistOdds();
}

const WIND_VALUES = [0.5, 2.5, 4.5, 6];
const JST_DATE = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Tokyo", dateStyle: "short" });

function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

// The official program cuts names after four characters. The racer list has them in full.
function fullName(reg, name) {
  const known = racerById.get(reg)?.name;
  return known?.replaceAll(" ", "").startsWith(name.replace(/[\s　]+/g, "")) ? known : name;
}

function getSlotRacer(slot) {
  const racer = racerById.get(slot.reg);
  if (slot.name) return { ...racer, reg: slot.reg, name: fullName(slot.reg, slot.name), grade: slot.grade };
  return racer || { reg: slot.reg, name: `登録番号 ${slot.reg}`, grade: "—" };
}

function raceGrade(title, racers, gradeNumber = null) {
  return resolveRaceGrade(title, racers.map(r => r.gender), gradeNumber);
}

/** Last day whose results the page is built on. */
const resultsUntil = () => DATA.meta.features_as_of ?? DATA.meta.model_as_of;

function modelContext(racer, stadium, course, frame, season, grade, wind, wave, raceMeta) {
  const home = (BRANCH_TO_JCDS[racer.branch] || []).includes(stadium.jcd);
  const direct = getLocalCourseCount(racer.reg, stadium.jcd, course);
  return assembleModelContext(withCourseWindows(racer, course), stadium, course, frame, season, grade, wind, wave,
    getLocalAffinity(racer.reg, stadium.jcd), home, direct, raceMeta);
}

function inputValue(el) {
  return Number.isFinite(el.valueAsNumber) && el.validity.valid ? el.valueAsNumber : null;
}

function displayedRaceCourses() {
  const slots = appState.raceSlots.map((s, i) => [
    i + 1, i + 1, null, null, null, null, null, null, null, null, null,
    [s.manualCourse ? s.course : previewEnabled ? s.previewCourse : null],
  ]);
  return effectiveLiveCourses(slots).map(course => course + 1);
}

function renderRaceSlots() {
  const displayedCourses = displayedRaceCourses();
  const wrap = document.getElementById("race-slots");
  wrap.replaceChildren();
  appState.raceSlots.forEach((slot, idx) => {
    const frame = idx + 1;
    const racer = getSlotRacer(slot);
    const el = document.createElement("div");
    el.className = "race-slot";

    const statBits = [];
    if (racer.grade && racer.grade !== "—") {
      statBits.push(`<span class="grade-tag g-${escapeHTML(racer.grade)}">${escapeHTML(racer.grade)}</span>`);
    }
    if (slot.flying != null || slot.late != null) {
      const f = slot.flying ?? 0;
      const l = slot.late ?? 0;
      statBits.push(`<span class="${f > 0 || l > 0 ? "is-warn" : ""}">F${f}${l > 0 ? ` L${l}` : ""}</span>`);
    }
    if (slot.avgSt != null) statBits.push(`<span>平均ST ${slot.avgSt.toFixed(2)}</span>`);
    if (slot.previewSt) {
      const isF = String(slot.previewSt).startsWith("F") || (slot.previewStVal != null && slot.previewStVal < 0);
      statBits.push(`<span class="${isF ? "is-warn" : ""}">展示ST ${escapeHTML(slot.previewSt)}</span>`);
    }
    if (slot.natWr != null) statBits.push(`<span>全国 ${slot.natWr.toFixed(2)}</span>`);
    if (slot.locWr != null && slot.locWr > 0) statBits.push(`<span>当地 ${slot.locWr.toFixed(2)}</span>`);

    const equipBits = [];
    if (slot.motorNo != null) {
      equipBits.push(`<span>モーター #${slot.motorNo}${slot.motorTop3 != null ? ` ・ 3連 ${slot.motorTop3.toFixed(2)}%` : ""}</span>`);
    }
    if (slot.hullNo != null) {
      equipBits.push(`<span>ボート #${slot.hullNo}${slot.hullTop3 != null ? ` ・ 3連 ${slot.hullTop3.toFixed(2)}%` : ""}</span>`);
    }
    const tuningAlerts = [];
    if (slot.tilt != null && Math.abs(slot.tilt) > 0.001) {
      const t = `チルト ${slot.tilt > 0 ? "+" : ""}${slot.tilt.toFixed(1)}`;
      tuningAlerts.push(slot.tilt >= 0.5 ? `<span class="equip-alert">${t}</span>` : t);
    }
    if (slot.weightAdj != null && slot.weightAdj > 0) {
      tuningAlerts.push(`調整 +${slot.weightAdj.toFixed(1)}kg`);
    }
    if (slot.propeller) {
      tuningAlerts.push(`<span class="equip-alert">プロペラ:${escapeHTML(slot.propeller)}</span>`);
    }
    if (slot.parts && slot.parts.length) {
      tuningAlerts.push(`<span class="equip-alert">部品:${slot.parts.map(escapeHTML).join("・")}</span>`);
    }
    if (tuningAlerts.length) {
      equipBits.push(`<span>${tuningAlerts.join(" ・ ")}</span>`);
    }
    if (slot.series) {
      equipBits.push(`<span>今節 ${escapeHTML(slot.series)}</span>`);
    }

    const priorHtml = Array.isArray(slot.priorRuns) && slot.priorRuns.length
      ? `<div class="prior-run-line num">${slot.priorRuns.map(pr => {
        const placeCls = pr.place === 1 ? "is-good" : (pr.place != null && pr.place >= 7 ? "is-warn" : "");
        const stPart = pr.stSource ? ` ST ${escapeHTML(pr.stSource)}` : "";
        const exhPart = pr.exh != null
          ? ` 展示${pr.exh.toFixed(2)}${pr.exhRank === 1 ? '<span class="is-good">(1位)</span>' : (pr.exhRank ? `(${pr.exhRank}位)` : "")}`
          : "";
        return `<span><strong>本日${pr.rno}R</strong> ${pr.course}C <span class="${placeCls}">${escapeHTML(pr.placeLabel)}</span>${stPart}${exhPart}</span>`;
      }).join("")}</div>`
      : "";

    el.innerHTML = `
      <div class="race-slot-top">
        <span class="boat-pill b${frame}" aria-label="${frame}枠">${frame}</span>
        <div class="ac-wrap">
          <input type="text" class="search-input" id="race-in-${frame}" value="${escapeHTML(racerLabel(racer))}" autocomplete="off" aria-label="${frame}枠の選手検索" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="race-ac-${frame}" />
          <div class="ac-list" id="race-ac-${frame}" role="listbox"></div>
        </div>
      </div>
      ${statBits.length ? `<div class="racer-stat-line num">${statBits.join("")}</div>` : ""}
      ${priorHtml}
      <div class="race-slot-meta">
        <label class="slot-mini-field"><span>進入</span><select class="mini-select" data-slot="course" aria-label="${frame}枠の進入コース">
          ${[1, 2, 3, 4, 5, 6].map(c => `<option value="${c}" ${c === displayedCourses[idx] ? "selected" : ""}>${c}C</option>`).join("")}
        </select></label>
        <label class="slot-mini-field"><span>モーター率</span><input type="number" inputmode="decimal" step="any" min="0" max="100" data-slot="motor" value="${slot.motor ?? ""}" placeholder="35.0" aria-label="${frame}枠のモーター2連対率" /><span>%</span></label>
        <label class="slot-mini-field"><span>ボート率</span><input type="number" inputmode="decimal" step="any" min="0" max="100" data-slot="hullRate" value="${slot.hullRate ?? ""}" placeholder="35.0" aria-label="${frame}枠のボート2連対率" /><span>%</span></label>
        <label class="slot-mini-field"><span>展示</span><input type="number" inputmode="decimal" step="0.01" min="5" max="9" data-slot="exh" value="${slot.exh != null ? slot.exh.toFixed(2) : ""}" placeholder="6.80" aria-label="${frame}枠の展示タイム" /><span>秒</span></label>
      </div>
      ${equipBits.length ? `<div class="field-hint equipment-detail num">${equipBits.join("")}</div>` : ""}
    `;
    wrap.appendChild(el);

    attachRacerAutocomplete(el.querySelector("input[type=text]"), el.querySelector(".ac-list"), () => racer, reg => {
      userEditedRaceSlots = true;
      clearActiveRaceSelection();
      appState.raceSlots[idx] = { reg, course: slot.course, motor: null, exh: null };
      EV_ODDS.clear();
      renderRaceSlots();
      renderQuickExhibitionPanel();
      renderRaceSimulation();
    });

    el.querySelector('[data-slot="course"]').onchange = ({ target }) => {
      userEditedRaceSlots = true;
      const course = Number(target.value);
      const original = displayedRaceCourses();
      const other = original.indexOf(course);
      if (other !== -1 && other !== idx) original[other] = original[idx];
      original[idx] = course;
      appState.raceSlots.forEach((s, i) => {
        s.manualCourse = true;
        s.course = original[i];
        wrap.children[i].querySelector('[data-slot="course"]').value = original[i];
      });
      renderRaceSimulation();
    };
    for (const field of ["motor", "hullRate", "exh"]) {
      const inp = el.querySelector(`[data-slot="${field}"]`);
      inp.oninput = ({ target }) => {
        userEditedRaceSlots = true;
        slot[field] = inputValue(target);
        if (field === "exh") {
          if (slot.exh != null) enablePreviewIfDisabled();
          slot.exhSource = slot.exh != null ? "manual" : null; slot.exhCleared = slot.exh == null;
          const quickInput = document.getElementById(`quick-exh-${frame}`);
          if (quickInput && quickInput.value !== target.value) quickInput.value = target.value;
          const srcWrap = document.querySelector(`[data-qexh-src="${frame}"]`);
          if (srcWrap) srcWrap.innerHTML = slot.exh != null ? srcPill("manual", "手") : srcPill("missing", "未");
        } else if (field === "motor") {
          slot.motorManual = true;
        } else if (field === "hullRate") {
          slot.hullManual = true;
        }
        debouncedRaceSim();
      };
      inp.onchange = () => debouncedRaceSim.flush();
    }
  });
}

function activeAutoOdds() {
  return extractRaceAutoOdds(BOAT_ODDS_FEED, ACTIVE_RACE);
}

// The venue's own exhibition times [lap, turn, straight] by frame. They come with the odds.
function siteTimes() {
  const times = activeAutoOdds() && BOAT_ODDS_FEED.races[`${ACTIVE_RACE.jcd}-${ACTIVE_RACE.race.rno}`].site;
  return times?.length === 6 && times.every(row => row?.length === 3 && row.every(Number.isFinite)) ? times : null;
}

function activeRaceConditions() {
  const meta = activeAutoOdds()?.meta;
  const distance = meta?.distance ?? ACTIVE_RACE?.race?.distance ?? null;
  return { stabilizer: Boolean(meta?.stabilizer), shortened: distance != null && distance < 1800, distance };
}

// Chance, payout and EV of each 3連単 with odds, for the forecast on display.
function boatReturns(sim = lastBoatSim) {
  if (!sim?.race?.trifecta) return new Map();
  return trifectaReturns(sim.race.trifecta, {
    autoOdds: activeAutoOdds()?.map,
    manualOdds: EV_ODDS,
    isRefundCode: sim.isRefundCode,
  });
}

function clearBoatOddsPoll() {
  clearTimeout(boatOddsPollTimer);
  boatOddsPollTimer = null;
}

function scheduleBoatOddsPoll(autoMeta) {
  clearBoatOddsPoll();
  if (document.hidden || appState.view !== "race" || !ACTIVE_RACE) return;
  const info = oddsScheduleInfo(ACTIVE_RACE, autoMeta);
  if (info.nextPollMs == null) return;
  boatOddsPollTimer = setTimeout(() => {
    boatOddsPollTimer = null;
    if (!document.hidden && appState.view === "race") {
      refreshBoatOdds({ force: true, silent: true });
    }
  }, info.nextPollMs);
}

// A hidden page or another tab drops the timer. Restart it, and catch up on odds that may have landed.
function resumeBoatOdds() {
  if (document.hidden || appState.view !== "race" || !lastBoatSim || !ACTIVE_RACE) return;
  const autoMeta = activeAutoOdds()?.meta ?? null;
  scheduleBoatOddsPoll(autoMeta);
  const { state } = oddsScheduleInfo(ACTIVE_RACE, autoMeta);
  if (ACTIVE_RACE.date === getJstDate() && state !== "upcoming" && state !== "captured") refreshBoatOdds();
}

// Redraw what depends on the odds, or all of it when the venue's own times or race conditions changed.
function showBoatOdds() {
  const cond = activeRaceConditions();
  const newCond = cond.stabilizer !== Boolean(lastBoatSim.stabilizer) || cond.shortened !== Boolean(lastBoatSim.shortened);
  if (newCond) renderRaceSummary();
  const newTimes = String(siteTimes()) !== String(lastBoatSim.site) || newCond;
  // Rebuilding would remove the field being typed in. focusout redraws it.
  boatGridStale = Boolean(document.activeElement?.matches(`#race-trifecta-grid input${newTimes ? ", #race-table-wrap input" : ""}`));
  if (boatGridStale) {
    renderBoatEvTop10();
    updateBoatEvFilterBadges();
  } else if (newTimes) {
    renderRaceSimulation();
  } else {
    renderBoatTicketGrids(lastBoatSim, { exacta: false });
  }
}

async function refreshBoatOdds({ force = false, silent = true } = {}) {
  const btn = document.getElementById("refresh-odds-btn");
  if (!force && BOAT_ODDS_FEED && Date.now() - boatOddsLastFetchedAt < 15000) {
    return BOAT_ODDS_FEED;
  }
  boatOddsFetchInFlight ??= fetchBoatOddsFeed().then(({ feed }) => {
    if (feed) {
      if (!isOlderFeed(BOAT_ODDS_FEED, feed)) BOAT_ODDS_FEED = feed;
      boatOddsLastFetchedAt = Date.now();
      programBoard?.setOddsFeed?.(BOAT_ODDS_FEED);
    }
    if (lastBoatSim && appState.view === "race") {
      showBoatOdds();
      if (ACTIVE_RACE?.race?.result) {
        renderRaceResultReview(lastBoatSim.race, lastBoatSim.modeLabel || "");
      }
    }
    return feed;
  }).finally(() => {
    boatOddsFetchInFlight = null;
  });
  if (silent) return boatOddsFetchInFlight;
  // A press during an automatic check waits for that check and reports its outcome.
  if (btn) btn.disabled = true;
  return boatOddsFetchInFlight.then(feed => {
    const auto = activeAutoOdds();
    if (auto) {
      const qMsg = auto.meta.quinellaCount > 0 ? `・2連複 ${auto.meta.quinellaCount}/15` : "";
      const label = isProvisionalOdds(auto.meta) ? "締切繰下げ前の仮オッズ" : "締切4分前オッズ";
      showToast(`${label}（3連単 ${auto.meta.count}/120${qMsg}）を反映しました`);
    } else {
      const info = oddsScheduleInfo(ACTIVE_RACE, null);
      showToast(
        info.state === "upcoming"
          ? "締切4分前の自動取得待ちです"
          : info.state === "imminent"
            ? "締切4分前オッズを取得・反映中です。まもなく表示されます"
            : "このレースの締切4分前オッズは未配信です",
      );
    }
    return feed;
  }).finally(() => {
    if (btn) btn.disabled = false;
  });
}

function autoOddsPill(auto, title) {
  return isProvisionalOdds(auto?.meta)
    ? srcPill("missing", "仮", "締切繰下げ前の仮オッズ（再取得待ち）")
    : srcPill("api", "4分前", title);
}

const expectedPayout = item => item.payout === item.odds ? ""
  : `<span class="ev-odds-sub">確定見込 ${item.payout.toFixed(1)}倍</span>`;

function renderBoatEvItemHtml(item, idx, auto) {
  const plus = item.ev >= 1.0;
  const pill = item.source === "manual"
    ? srcPill("manual", "手", "手入力オッズ")
    : autoOddsPill(auto, "締切4分前公式オッズ");
  return `
    <div class="ev-top10-item ${plus ? "is-plus" : ""}">
      <span class="ev-rank-badge">${idx + 1}</span>
      <div class="ev-top10-main">
        <div class="ev-top10-head">
          <strong class="ev-top10-code mono">${item.code}</strong>
          ${pill}
        </div>
        <div class="ev-top10-meta">
          <span>${item.adjusted ? "補正確率" : "確率"} ${(item.prob * 100).toFixed(2)}%（AI ${item.probRank}位）</span>
          <span>理論 ${item.fairOdds.toFixed(1)}倍</span>
        </div>
      </div>
      <div class="ev-top10-right">
        <span class="ev-val-strong">EV ${item.ev.toFixed(2)}</span>
        <span class="ev-odds-sub">オッズ ${item.odds.toFixed(1)}倍</span>
        ${expectedPayout(item)}
      </div>
    </div>`;
}

function renderBoatValueQuinellas(sim, auto, info) {
  const section = document.getElementById("ev-quinella-section");
  const grid = document.getElementById("ev-quinella-grid");
  const statusEl = document.getElementById("ev-quinella-status");
  const badgeEl = document.getElementById("ev-quinella-badge");
  const toggleBtn = document.getElementById("ev-quinella-toggle-btn");
  if (!section || !grid) return null;

  const qMap = auto?.quinellaMap ?? null;
  if (!qMap || qMap.size === 0) {
    if (toggleBtn) toggleBtn.hidden = true;
    const hasTrifectaOnly = Boolean(auto?.map?.size);
    if (badgeEl) {
      badgeEl.textContent = hasTrifectaOnly ? "2連複未取得" : info.badge;
    }
    const emptyMsg = hasTrifectaOnly
      ? (info.nextPollMs != null
        ? "このレースの2連複オッズは未取得です（繰下げ後の締切約4分前に再取得します）。"
        : "このレースの2連複オッズは未取得です（以降のレースは締切約4分前に自動取得されます）。")
      : info.state === "upcoming"
        ? "締切約4分前の公式2連複オッズ取得後、期待値（EV）が1.00以上の目を自動で抽出します。"
        : info.state === "imminent"
          ? "締切4分前の公式2連複オッズを取得・反映待ちです。自動で再確認します。"
          : "このレースの締切4分前2連複オッズ記録はありません。";
    if (statusEl) statusEl.textContent = emptyMsg;
    grid.innerHTML = `<div class="ev-top10-empty">${escapeHTML(emptyMsg)}</div>`;
    return null;
  }

  const ranked = rankValueQuinellas(sim.race.trifecta, {
    autoQuinella: qMap,
    isRefundCode: sim.isRefundCode,
    showAll: appState.evQuinellaShowAll,
  });

  if (badgeEl) {
    badgeEl.textContent = ranked.plusCount > 0
      ? `EV≥1.0 ${ranked.plusCount}通り`
      : "EV≥1.0なし";
  }
  if (statusEl) {
    const note = isProvisionalOdds(auto.meta) ? "締切繰下げ前の仮オッズ ｜ " : "";
    if (appState.evQuinellaShowAll) {
      statusEl.textContent = `${note}全${ranked.totalWithOdds}通りをEV降順で表示中 ｜ EV≥1.00: ${ranked.plusCount} / ${ranked.totalWithOdds}通り`;
    } else if (ranked.mode === "value") {
      statusEl.textContent = `${note}EV≥1.00の目を抽出（${ranked.plusCount} / ${ranked.totalWithOdds}通り）`;
    } else {
      statusEl.textContent = `${note}EV≥1.00の目はありません（上位${ranked.items.length}通りを参考表示 / 全${ranked.totalWithOdds}通り）`;
    }
  }
  if (toggleBtn) {
    const canToggle = ranked.totalWithOdds > ranked.items.length || appState.evQuinellaShowAll;
    toggleBtn.hidden = !canToggle;
    toggleBtn.textContent = appState.evQuinellaShowAll
      ? "EV≥1.00のみ"
      : `全${ranked.totalWithOdds}通りを見る`;
  }

  if (ranked.items.length === 0) {
    grid.innerHTML = `<div class="ev-top10-empty">有効な2連複オッズがありません。</div>`;
    return ranked;
  }

  grid.innerHTML = ranked.items.map((item, idx) => {
    const plus = item.ev >= 1.0;
    return `
      <div class="ev-top10-item ev-quinella-item ${plus ? "is-plus" : ""}">
        <span class="ev-rank-badge">${idx + 1}</span>
        <div class="ev-top10-main">
          <div class="ev-top10-head">
            <span class="ev-quinella-pair" aria-label="2連複 ${item.code}">
              <span class="boat-pill b${item.a}">${item.a}</span><span class="ev-eq">=</span><span class="boat-pill b${item.b}">${item.b}</span>
            </span>
            ${autoOddsPill(auto, "締切4分前公式2連複オッズ")}
          </div>
          <div class="ev-top10-meta">
            <span>確率 ${(item.prob * 100).toFixed(1)}%（${item.probRank}位）</span>
            <span>理論 ${item.fairOdds.toFixed(1)}倍</span>
          </div>
        </div>
        <div class="ev-top10-right">
          <span class="ev-val-strong">EV ${item.ev.toFixed(2)}</span>
          <span class="ev-odds-sub">オッズ ${item.odds.toFixed(1)}倍</span>
          ${expectedPayout(item)}
        </div>
      </div>`;
  }).join("");
  return ranked;
}

function renderBoatEvTop10(sim = lastBoatSim) {
  const card = document.getElementById("race-ev-top10-card");
  const grid = document.getElementById("ev-top10-grid");
  const statusEl = document.getElementById("ev-top10-status");
  const badgeEl = document.getElementById("ev-top10-badge");
  const headingEl = document.getElementById("ev-top10-heading");
  const copyBtn = document.getElementById("boat-ev-copy-btn");
  if (!card || !grid) return;
  if (!sim?.race?.trifecta) {
    card.hidden = true;
    lastBoatEvState = null;
    lastBoatStakeState = null;
    if (copyBtn) copyBtn.disabled = true;
    const stakePanel = document.getElementById("boat-stake-panel");
    if (stakePanel) {
      stakePanel.hidden = true;
      const body = document.getElementById("boat-stake-body");
      if (body && !stakePanel.open) body.replaceChildren();
    }
    clearBoatOddsPoll();
    return;
  }
  const auto = activeAutoOdds();
  const autoMap = auto?.map ?? null;
  const autoMeta = auto?.meta ?? null;
  const head = appState.trifectaHead;
  const ranked = rankTopEvTrifectas(sim.race.trifecta, {
    autoOdds: autoMap,
    manualOdds: EV_ODDS,
    isRefundCode: sim.isRefundCode,
    head,
    limit: 10,
  });
  const blocks = buildBoatFormations(ranked.items);
  const info = oddsScheduleInfo(ACTIVE_RACE, autoMeta);
  const provisional = isProvisionalOdds(autoMeta);

  if (headingEl) {
    headingEl.textContent = head === "all"
      ? `3連単 期待値 TOP10（${provisional ? "締切繰下げ前の仮オッズ" : "締切4分前オッズ"}）`
      : `3連単 期待値 TOP10（1着${head}枠）`;
  }
  if (badgeEl) {
    badgeEl.textContent = ranked.hasAuto && ranked.hasManual
      ? `${provisional ? "仮" : "4分前"}＋手入力`
      : ranked.hasAuto
        ? info.badge
        : ranked.hasManual
          ? "手入力オッズ"
          : info.badge;
  }
  if (statusEl) {
    const summaryBits = [info.message];
    if (ranked.totalWithOdds > 0) {
      summaryBits.push(`EV≥1.00: ${ranked.plusCount} / ${ranked.totalWithOdds}通り`);
    }
    statusEl.textContent = summaryBits.join(" ｜ ");
  }

  const opened = new Set(lastBoatEvState?.race === ACTIVE_RACE
    ? [...grid.querySelectorAll("details.boat-form-block[open]")].map(d => d.dataset.boatFormKey) : []);

  if (ranked.items.length === 0) {
    grid.classList.remove("is-formation");
    grid.innerHTML = `<div class="ev-top10-empty">${escapeHTML(info.message)}</div>`;
  } else if (appState.evViewMode === "formation") {
    grid.classList.add("is-formation");
    const pillsFor = arr => arr.map(f => `<span class="boat-pill b${f}">${f}</span>`).join("");
    grid.innerHTML = blocks.map((blk, idx) => {
      const plus = blk.maxEv >= 1.0;
      const oddsBand = blk.minOdds === blk.maxOdds
        ? `${blk.minOdds.toFixed(1)}倍`
        : `${blk.minOdds.toFixed(1)}〜${blk.maxOdds.toFixed(1)}倍`;
      return `
        <details class="boat-form-block ${plus ? "is-plus" : ""}" data-boat-form-idx="${idx}" data-boat-form-key="${escapeHTML(blk.display)}">
          <summary class="boat-form-summary">
            <div class="boat-form-top">
              <div class="boat-form-legs">
                <span class="boat-form-leg"><span class="boat-form-lbl">1着</span>${pillsFor(blk.first)}</span>
                <span aria-hidden="true">—</span>
                <span class="boat-form-leg"><span class="boat-form-lbl">2着</span>${pillsFor(blk.second)}</span>
                <span aria-hidden="true">—</span>
                <span class="boat-form-leg"><span class="boat-form-lbl">3着</span>${pillsFor(blk.third)}</span>
                <strong class="mono" style="margin-left:4px;">${escapeHTML(blk.display)}</strong>
              </div>
              <span class="boat-form-pts">${blk.count}点 ▾</span>
            </div>
            <div class="boat-form-meta">
              <span>最大EV <strong class="boat-form-ev">${blk.maxEv.toFixed(2)}</strong> / 平均EV <strong>${blk.avgEv.toFixed(2)}</strong></span>
              <span>合計確率 <strong>${(blk.totalProb * 100).toFixed(2)}%</strong></span>
              <span>オッズ帯 ${oddsBand}</span>
            </div>
          </summary>
          <div class="boat-form-detail" data-boat-form-slot></div>
        </details>`;
    }).join("");
    if (opened.size) {
      grid.querySelectorAll("details.boat-form-block").forEach((d, i) => {
        if (opened.has(blocks[i].display)) d.open = true;
      });
    }
  } else {
    grid.classList.remove("is-formation");
    grid.innerHTML = ranked.items.map((item, idx) => renderBoatEvItemHtml(item, idx, auto)).join("");
  }
  const qRanked = renderBoatValueQuinellas(sim, auto, info);
  lastBoatEvState = { blocks, items: ranked.items, quinellas: qRanked?.items || [], auto, race: ACTIVE_RACE, head, sim };
  if (copyBtn) copyBtn.disabled = blocks.length === 0 && !(qRanked?.plusCount > 0);
  renderBoatStakePlanner(sim, auto, ranked, qRanked);
  card.hidden = false;
  scheduleBoatOddsPoll(autoMeta);
}

let lastBoatStakeState = null;

function getBoatStakeCandidates(source, sim, auto, evRanked, qRanked) {
  const head = appState.trifectaHead;
  const returns = boatReturns(sim);
  if (source === "ev10") {
    return { label: "3連単 EV TOP10", items: evRanked?.items || [] };
  }
  if (source === "evplus") {
    const allEv = rankTopEvTrifectas(sim.race.trifecta, {
      autoOdds: auto?.map ?? null,
      manualOdds: EV_ODDS,
      isRefundCode: sim.isRefundCode,
      head,
      limit: 120,
    });
    return { label: "3連単 EV≥1.00", items: allEv.items.filter(x => x.ev >= 1.0) };
  }
  if (source === "quinella") {
    const qAll = auto?.quinellaMap
      ? rankValueQuinellas(sim.race.trifecta, { autoQuinella: auto.quinellaMap, isRefundCode: sim.isRefundCode, showAll: false })
      : null;
    return {
      label: qAll?.plusCount > 0 ? "2連複 EV≥1.00" : "2連複 EV上位",
      items: qAll?.items || qRanked?.items || [],
    };
  }
  const limitMap = { prob6: 6, prob10: 10, prob15: 15 };
  const n = limitMap[source] || 10;
  const items = [];
  for (const [code, , winner] of sim.race.trifecta) {
    if (sim.isRefundCode(code)) continue;
    if (head !== "all" && String(winner) !== String(head)) continue;
    if (items.length >= n) break;
    const row = returns.get(code);
    if (row) items.push({ code, ...row });
  }
  return { label: `3連単 確率TOP${n}`, items };
}

function renderBoatStakePlanner(sim = lastBoatSim, auto = activeAutoOdds(), evRanked = null, qRanked = null) {
  const panel = document.getElementById("boat-stake-panel");
  const pill = document.getElementById("boat-stake-summary-pill");
  const body = document.getElementById("boat-stake-body");
  if (!panel || !body) return;

  const hasAnyOdds = Boolean(
    sim?.race?.trifecta && (
      (evRanked ? evRanked.totalWithOdds > 0 : boatReturns(sim).size > 0) ||
      (qRanked ? qRanked.totalWithOdds > 0 : (auto?.quinellaMap?.size || 0) > 0)
    ),
  );
  if (!hasAnyOdds) {
    panel.hidden = true;
    lastBoatStakeState = null;
    if (!panel.open && body.childElementCount) body.replaceChildren();
    return;
  }

  const resolvedEv = evRanked || {
    items: lastBoatEvState?.items || rankTopEvTrifectas(sim.race.trifecta, {
      autoOdds: auto?.map ?? null,
      manualOdds: EV_ODDS,
      isRefundCode: sim.isRefundCode,
      head: appState.trifectaHead,
      limit: 10,
    }).items,
  };
  const { label, items } = getBoatStakeCandidates(appState.stakeSource, sim, auto, resolvedEv, qRanked);
  const synth = computeSyntheticOdds(items);
  if (pill) {
    pill.textContent = synth.syntheticOdds != null
      ? `${label} 合成 ${synth.syntheticOdds.toFixed(2)}倍（${synth.count}点）`
      : `${label} 対象0点`;
  }
  panel.hidden = false;

  if (!panel.open) {
    if (body.childElementCount) body.replaceChildren();
    lastBoatStakeState = null;
    return;
  }

  const plan = allocateBoatStakes(items, {
    budget: appState.stakeBudget,
    mode: appState.stakeMode,
  });
  lastBoatStakeState = { plan, label, race: ACTIVE_RACE, head: appState.trifectaHead };

  const presets = [1000, 2000, 3000, 5000, 10000];
  let resultEl = body.querySelector("#boat-stake-result");
  if (!resultEl) {
    body.innerHTML = `
      <div class="boat-stake-controls">
        <label>対象
          <select id="boat-stake-source" class="mini-select" aria-label="資金配分の対象買い目">
            <option value="ev10">3連単 EV TOP10</option>
            <option value="evplus">3連単 EV≥1.00のみ</option>
            <option value="quinella">2連複 EVピックアップ</option>
            <option value="prob6">3連単 確率TOP6</option>
            <option value="prob10">3連単 確率TOP10</option>
            <option value="prob15">3連単 確率TOP15</option>
          </select>
        </label>
        <div class="seg-tabs" role="group" aria-label="配分方式">
          <button type="button" class="seg-btn" data-stake-mode="dutch">払戻均等</button>
          <button type="button" class="seg-btn" data-stake-mode="equal">均等買い</button>
        </div>
        <label>予算
          <input id="boat-stake-budget" type="number" class="boat-stake-budget-input num" inputmode="numeric" min="100" max="1000000" step="100" aria-label="予算（円）" />円
        </label>
        <div class="boat-stake-presets num" role="group" aria-label="予算プリセット">
          ${presets.map(v => `<button type="button" class="boat-stake-preset" data-stake-preset="${v}">${v.toLocaleString()}円</button>`).join("")}
        </div>
      </div>
      <div id="boat-stake-result"></div>`;
    resultEl = body.querySelector("#boat-stake-result");
  }

  const srcSelect = body.querySelector("#boat-stake-source");
  if (srcSelect && srcSelect.value !== appState.stakeSource) srcSelect.value = appState.stakeSource;
  const budgetInput = body.querySelector("#boat-stake-budget");
  if (budgetInput && document.activeElement !== budgetInput) {
    budgetInput.value = String(appState.stakeBudget);
  }
  body.querySelectorAll("[data-stake-mode]").forEach(btn => {
    const act = btn.dataset.stakeMode === appState.stakeMode;
    btn.classList.toggle("is-active", act);
    btn.setAttribute("aria-pressed", String(act));
  });
  body.querySelectorAll("[data-stake-preset]").forEach(btn => {
    btn.classList.toggle("is-active", Number(btn.dataset.stakePreset) === appState.stakeBudget);
  });

  if (!items.length) {
    resultEl.innerHTML = `<div class="ev-top10-empty">${escapeHTML(label)} に該当するオッズ付き買い目がありません。別の対象を選ぶかオッズを入力してください。</div>`;
    return;
  }

  const gamiClass = plan.allGami || plan.gamiCount > 0 ? "is-gami" : "is-good";
  const gamiText = plan.allGami
    ? "全点トリガミ"
    : plan.gamiCount > 0
      ? `トリガミ注意 ${plan.gamiCount}点`
      : plan.minProfit > 0 ? "全点プラス回収" : "トリガミなし・最低±0円";
  const retRange = plan.totalStake > 0
    ? (plan.minReturn === plan.maxReturn
      ? `${plan.minReturn.toLocaleString()}円`
      : `${plan.minReturn.toLocaleString()}〜${plan.maxReturn.toLocaleString()}円`)
    : "—";
  const budgetNotice = plan.insufficientBudget
    ? `<p class="board-alert" role="note">予算不足のため上位${plan.rows.filter(r => r.stake > 0).length}点のみ配分中（全${items.length}点には最低 ${plan.minBudget.toLocaleString()}円 必要）。</p>`
    : (plan.leftover > 0
      ? `<p class="section-sub num" style="margin:0;">100円単位の端数残高：${plan.leftover.toLocaleString()}円（実投資 ${plan.totalStake.toLocaleString()}円）</p>`
      : "");

  const rowsHtml = plan.rows.map(r => {
    const cls = r.stake === 0 ? "is-unallocated" : (r.isGami ? "is-gami" : "");
    const profText = r.stake > 0 ? `${r.profit >= 0 ? "+" : ""}${r.profit.toLocaleString()}円` : "—";
    const profCls = r.stake > 0 ? (r.profit >= 0 ? "is-up" : "is-down") : "";
    return `
      <tr class="${cls}">
        <td class="mono"><strong>${escapeHTML(r.code)}</strong></td>
        <td class="r">${r.odds.toFixed(1)}倍</td>
        <td class="r"><strong>${r.stake > 0 ? r.stake.toLocaleString() + "円" : "見送り"}</strong></td>
        <td class="r">${r.stake > 0 ? r.estReturn.toLocaleString() + "円" : "—"}</td>
        <td class="r ${profCls}">${profText}${r.isGami ? " ⚠" : ""}</td>
      </tr>`;
  }).join("");

  resultEl.innerHTML = `
    ${budgetNotice}
    <div class="boat-stake-kpis num">
      <div class="boat-stake-kpi"><span>合成オッズ</span><strong>${plan.syntheticOdds != null ? plan.syntheticOdds.toFixed(2) + "倍" : "—"}</strong></div>
      <div class="boat-stake-kpi"><span>合算確率 / 予想回収</span><strong>${(plan.allocatedProb * 100).toFixed(1)}%${plan.expectedRoi != null ? ` / ${(plan.expectedRoi * 100).toFixed(0)}%` : ""}</strong></div>
      <div class="boat-stake-kpi"><span>想定払戻（投資${plan.totalStake.toLocaleString()}円）</span><strong>${retRange}</strong></div>
      <div class="boat-stake-kpi ${gamiClass}"><span>トリガミ判定</span><strong>${gamiText}</strong></div>
    </div>
    <div class="table-wrap" role="region" aria-label="買い目別資金配分" tabindex="0">
      <table class="boat-stake-table num">
        <thead><tr><th>買い目</th><th class="r">オッズ</th><th class="r">配分額</th><th class="r">想定払戻</th><th class="r">収支</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
    <div class="boat-stake-footer">
      <span class="section-sub" style="margin:0;">※ 発売オッズ基準の100円単位配分（確定オッズ変動により実際の払戻は前後します）。</span>
      <button type="button" id="boat-stake-copy-btn" class="chip-btn ev-copy-btn" ${plan.totalStake > 0 ? "" : "disabled"}>金額入りメモコピー</button>
    </div>`;
}

// 単勝 has typed odds only. For 3連単, row is the entry of boatReturns().
function winReturn(p, odds) {
  return odds == null ? null : { odds, ev: p * odds, source: "manual" };
}

const evPill = (row, autoOdds) => !row ? ""
  : row.source === "manual"
    ? srcPill("manual", "手", "手入力オッズ")
    : autoOddsPill(autoOdds, "締切4分前公式オッズ");

function evText(row) {
  if (!row) return "";
  const basis = row.adjusted
    ? `（補正${(row.prob * 100).toFixed(2)}%×${row.payout.toFixed(1)}倍）`
    : row.source === "auto" ? `（${row.odds.toFixed(1)}倍）` : "";
  return `EV ${row.ev.toFixed(2)}${basis}${row.source === "manual" && row.ev >= 1 ? " · 推定1.00以上" : ""}`;
}

function evCell(key, p, row, autoOdds = null) {
  const auto = row?.source === "auto" ? row.odds : null;
  return `<label class="ev-control${row?.ev >= 1 ? " has-value" : ""}">
    <input type="number" inputmode="decimal" min="1" step="any" placeholder="${auto != null ? auto.toFixed(1) : "発売オッズ"}"
      aria-label="${key.startsWith("W") ? key.slice(1) + "枠 単勝" : key + " 3連単"} 発売オッズ"
      data-ev-key="${key}" data-prob="${p}" value="${EV_ODDS.get(key) ?? ""}" />
    <span class="ev-src-slot">${evPill(row, autoOdds)}</span><output aria-live="polite">${evText(row)}</output>
  </label>`;
}

function updateEv(input) {
  const key = input.dataset.evKey;
  const row = key.startsWith("W")
    ? winReturn(Number(input.dataset.prob), inputValue(input))
    : boatReturns().get(key);
  const ctrl = input.closest(".ev-control");
  const output = ctrl?.querySelector("output");
  const slot = ctrl?.querySelector(".ev-src-slot");
  if (slot) slot.innerHTML = evPill(row, activeAutoOdds());
  if (output) output.textContent = evText(row);
  ctrl?.classList.toggle("has-value", row?.ev >= 1);
}

function applyBoatUpsetPill() {
  const upsetEl = document.getElementById("boat-upset-pill");
  if (!upsetEl || !lastBoatUpset) return;
  upsetEl.className = lastBoatUpset.cls;
  upsetEl.title = lastBoatUpset.title || "";
  upsetEl.textContent = lastBoatUpset.text || "";
}

function updateBoatEvFilterBadges(sim = lastBoatSim) {
  const clearBtn = document.getElementById("clear-ev-odds-btn");
  if (clearBtn) clearBtn.hidden = EV_ODDS.size === 0;
  const head = appState.trifectaHead;
  let entered = 0;
  let plus = 0;
  for (const [code, { ev }] of boatReturns(sim)) {
    if (head !== "all" && code[0] !== head) continue;
    entered++;
    if (ev >= 1.0) plus++;
  }
  const enteredBtn = document.querySelector('[data-ev-filter="entered"]');
  if (enteredBtn) enteredBtn.textContent = entered > 0 ? (activeAutoOdds()?.map.size ? `オッズ有 (${entered})` : `入力済 (${entered})`) : "入力済";
  const plusBtn = document.querySelector('[data-ev-filter="plus"]');
  if (plusBtn) plusBtn.textContent = plus > 0 ? `EV≥1.0 (${plus})` : "EV≥1.0";
}

function renderBoatTicketGrids(sim = lastBoatSim, { exacta: includeExacta = false } = {}) {
  const triGrid = document.getElementById("race-trifecta-grid");
  const exGrid = document.getElementById("race-exacta-grid");
  const covPanel = document.getElementById("ticket-coverage");
  if (!sim || !triGrid) {
    if (covPanel) covPanel.hidden = true;
    renderBoatEvTop10(null);
    updateBoatEvFilterBadges(null);
    return;
  }
  const { race, refundSet, isRefundCode } = sim;
  const { exacta, trifecta } = race;
  const autoOdds = activeAutoOdds();
  const returns = boatReturns(sim);
  const head = appState.trifectaHead;
  const evMode = detailedRace ? appState.evFilter : "all";
  let filtered = trifecta.filter(([code, , winner]) =>
    !isRefundCode(code) && (head === "all" || String(winner) === head));
  if (evMode === "entered") {
    filtered = filtered.filter(([code]) => returns.has(code));
  } else if (evMode === "plus") {
    filtered = filtered.filter(([code]) => returns.get(code)?.ev >= 1.0);
  }
  const combo = ([code, p], withEv) => `
    <div class="combo-item ${withEv ? "has-ev" : ""}">
      <strong class="combo-code mono">${code}</strong>
      <span><span class="combo-prob">${(p * 100).toFixed(2)}%</span><span class="combo-odds">${(1 / p).toFixed(2)}倍</span></span>
      ${withEv ? evCell(code, p, returns.get(code), autoOdds) : ""}
    </div>`;
  const isEvFiltered = evMode !== "all";
  const visibleLimit = detailedRace ? appState.ticketLimit : Math.min(appState.ticketLimit, 15);
  const showAll = detailedRace && fullTickets;
  const allButton = document.getElementById("all-tickets-btn");
  allButton.disabled = isEvFiltered;
  allButton.title = isEvFiltered ? "EV絞り込み中は該当する全通りを表示しています" : "";
  allButton.setAttribute("aria-pressed", String(showAll && !isEvFiltered));
  allButton.textContent = showAll && !isEvFiltered ? "上位だけ表示" : sim.conditional ? "有効な全通り" : "全120通り";
  const triDisplay = isEvFiltered || showAll ? filtered : filtered.slice(0, visibleLimit);
  const titleEl = document.getElementById("trifecta-title");
  if (titleEl) {
    if (evMode === "plus") titleEl.textContent = "3連単 理論確率（EV≥1.0）";
    else if (evMode === "entered") titleEl.textContent = "3連単 理論確率（オッズ取得・入力済）";
    else if (showAll) titleEl.textContent = `3連単 理論確率 全${filtered.length}通り`;
    else titleEl.textContent = head === "all" ? `3連単 理論確率 TOP${visibleLimit}`
      : `3連単 TOP${visibleLimit}（1着${head}枠）`;
  }
  const filterBits = [];
  if (head !== "all") filterBits.push(`1着${head}枠`);
  if (evMode === "entered") filterBits.push("オッズ有");
  else if (evMode === "plus") filterBits.push("EV≥1.0");
  const caution = refundSet.size > 0
    ? "返還あり・参考値"
    : (sim.previewMissSet?.size > 0 ? "展示欠測あり・欠場注意" : "");
  const boardRef = (head === "all" && !isEvFiltered && !caution && programBoard)
    ? programBoard.getReference(ACTIVE_RACE, appState.raceSlots, appState.ticketLimit)
    : null;
  renderCoverage(
    covPanel,
    filtered,
    isEvFiltered || showAll ? filtered.length : visibleLimit,
    refundSet.size > 0,
    {
      mode: sim.coverageMode || "",
      filterLabel: filterBits.join("・"),
      caution,
      showOptions: !isEvFiltered,
      boardRef,
      showTotalHint: filterBits.length > 0,
    },
  );
  triGrid.innerHTML = triDisplay.length
    ? triDisplay.map(x => combo(x, true)).join("")
    : `<div class="section-sub" style="margin:0;grid-column:1/-1;">${refundSet.has(Number(head))
      ? "選択した1着艇は返還対象です" : evMode === "plus"
        ? "EV≥1.00 の3連単がありません" : "表示できる3連単がありません"}</div>`;

  if (includeExacta && exGrid) {
    const exDisplay = exacta.filter(([code]) => !isRefundCode(code));
    exGrid.innerHTML = exDisplay.slice(0, 6).map(x => combo(x, false)).join("");
  }
  renderBoatEvTop10(sim);
  updateBoatEvFilterBadges(sim);
}

let raceSimSeq = 0;

// Take every forecast off the screen, so that nothing of an earlier race stays under a new heading.
function showNoForecast(modeLabel, message, bannerClass = "") {
  document.getElementById("race-model-mode").textContent = modeLabel;
  lastBoatSim = null;
  lastBoatUpset = null;
  boatGridStale = false;
  renderBoatTicketGrids(null);
  document.getElementById("race-table-wrap").innerHTML =
    `<div class="scratch-banner${bannerClass}">${escapeHTML(message)}</div>`;
  for (const id of ["race-trifecta-grid", "race-exacta-grid"]) document.getElementById(id).innerHTML = "";
  for (const id of ["race-forecast-summary", "preview-mode-btn", "site-mode-btn", "race-tactics-panel"]) {
    document.getElementById(id).hidden = true;
  }
  renderRaceResultReview(null, modeLabel);
}

function renderRaceSimulation() {
  debouncedRaceSim.cancel();
  const seq = ++raceSimSeq;
  if (noRaceDay && !ACTIVE_RACE && !userEditedRaceSlots) {
    viewDirty.race = false;
    waiting.delete("race");
    document.getElementById("view-race").classList.remove("venue-pending");
    document.getElementById("race-venue-status").hidden = true;
    conditionalStarters = false;
    document.getElementById("scratch-mode-btn").hidden = true;
    showNoForecast("出走表なし（手入力で予測できます）",
      "選択した日付は非開催か、出走表を取得できませんでした。「6艇の詳細・展示入力を編集」で選手・進入・モーター・ボート・展示のいずれかを入力すると、手入力の6艇で予測します。",
      " is-warn");
    return;
  }
  if (!ACTIVE_RACE && !userEditedRaceSlots && location.hash === "#compare") return;
  viewDirty.race = false;
  const stadium = stadiumById.get(appState.raceJcd);
  const activeR = ACTIVE_RACE?.race;
  const tableWrap = document.getElementById("race-table-wrap");
  const triGrid = document.getElementById("race-trifecta-grid");
  const exGrid = document.getElementById("race-exacta-grid");

  const refundSet = new Set([...(activeR?.refundFrames || activeR?.result?.refunds || []),
    ...(activeR?.missingFrames || [])]);
  const canCondition = refundSet.size > 0 && refundSet.size <= 3 &&
    (!activeR.scratchedRace || matchingOfficialLineup(ACTIVE_RACE.jcd, activeR, ACTIVE_RACE.date));
  const conditionButton = document.getElementById("scratch-mode-btn");
  conditionButton.hidden = !canCondition;
  if (!canCondition) conditionalStarters = false;
  conditionButton.setAttribute("aria-pressed", String(conditionalStarters));
  if (activeR?.scratchedRace && !conditionalStarters) {
    waiting.delete("race");
    document.getElementById("view-race").classList.remove("venue-pending");
    document.getElementById("race-venue-status").hidden = true;
  } else {
    if (featureBundleFailed) {
      showNoForecast(
        "特徴量取得エラー（予測停止）",
        "特徴量またはモデルデータの取得に失敗したため、不完全な状態での予測を停止しています。ページを再読み込みしてください。"
      );
      return;
    }
    if (!MODEL && DATA.meta?.model_as_of) {
      document.getElementById("race-model-mode").textContent = "モデル・特徴量読込中…";
      return;
    }
    const needsFull = partialRoster && (
      !ACTIVE_RACE ||
      ACTIVE_RACE.date !== activeRosterDate ||
      appState.raceSlots.some(s => s.reg > 0 && !activeCoveredIds.has(s.reg))
    );
    if (needsFull) {
      document.getElementById("race-model-mode").textContent = "全選手データ読込中…";
      ensureFullRoster?.().then(ok => {
        // A later render, perhaps of another race, decides for itself.
        if (!ok && seq === raceSimSeq && appState.view === "race") {
          showNoForecast(
            "特徴量取得エラー（予測停止）",
            "全選手の特徴量データを取得できなかったため、このレースの予測を停止しています。正常な当日選手データは保持されており、当日開催レースの予想は引き続き利用できます。"
          );
        }
      });
      return;
    }
    if (!venueReady("race", stadium.jcd)) return;
  }

  if (activeR?.scratchedRace && !conditionalStarters) {
    const miss = (activeR.missingFrames || []).map(f => `${f}枠`).join("・") || "一部枠";
    document.getElementById("race-model-mode").textContent = "欠場あり（6艇モデル対象外）";
    lastBoatSim = null;
    lastBoatUpset = { cls: "upset-pill is-danger", title: "", text: `欠場あり（${miss}）` };
    applyBoatUpsetPill();
    renderBoatEvTop10(null);
    updateBoatEvFilterBadges(null);
    tableWrap.innerHTML = `<div class="scratch-banner">欠場あり（${escapeHTML(miss)}欠場・出走${activeR.boats.length}艇）：現行の6艇モデル対象外のため、予測確率・買い目算出を停止しています。</div>`;
    document.getElementById("ticket-coverage").hidden = true;
    triGrid.innerHTML = `<div class="section-sub" style="margin:0;">6艇揃いのレースのみ3連単を算出します。</div>`;
    exGrid.innerHTML = "";
    document.getElementById("race-forecast-summary").hidden = true;
    document.getElementById("preview-mode-btn").hidden = true;
    document.getElementById("site-mode-btn").hidden = true;
    const tacticsPanel = document.getElementById("race-tactics-panel");
    if (tacticsPanel) tacticsPanel.hidden = true;
    renderRaceResultReview(null, "欠場対象外");
    return;
  }

  const racers = appState.raceSlots.map(getSlotRacer);
  const pvRace = activeR?.preview;
  const hasOpenApiProgram = Boolean(activeR?.hasOpenApiProgram);
  const sub = activeR?.subtitle || "";
  const isHighClass = hasOpenApiProgram && HIGH_CLASS_RE.test(sub) ? 1 : 0;
  const currentCards = OFFICIAL_TODAY_RAW?.date === ACTIVE_RACE?.date ?
    OFFICIAL_TODAY_RAW?.venues?.[ACTIVE_RACE?.jcd] : null;
  const cardHeader = currentCards?.find(r => r[0] === activeR?.rno)?.[4] ??
    OFFICIAL_TODAY_RAW?.headers?.[ACTIVE_RACE?.jcd]?.[activeR?.rno] ??
    activeR?.header;
  const motorResets = MODEL?.version === 7 ?
    motorDayResets(BOAT_FEATURES, stadium.jcd, ACTIVE_RACE?.date, currentCards?.flatMap(r => r[3])) : null;
  const currentRatings = MODEL?.version === 7 ? ratingFeatures(appState.raceSlots.map((s, i) =>
    [i + 1, s.reg, s.name, s.grade, s.motorNo, null, null, null, s.series]),
    cardHeader || activeR?.subtitle || "", reg => racerById.get(reg)?.gender, BOAT_FEATURES, stadium.jcd, motorResets) : null;
  const slots = appState.raceSlots.map((s, i) => {
    const clsOrd = CLASS_MAP[racers[i].grade] ?? -0.33;
    const [extWeight, extAge] = resolveExtWeightAge({
      modelVersion: MODEL?.version ?? 6,
      hasOpenApiProgram,
      openapiWeight: s.weight ?? null,
      openapiAge: s.age ?? null,
      bWeight: s.bWeight ?? null,
      bAge: s.bAge ?? null,
      fanAge: racers[i].age ?? null,
    });
    const ext = [
      s.flying ?? null, s.late ?? null, s.avgSt ?? null,
      s.natTop3 ?? null, s.locTop3 ?? null, s.motorTop3 ?? null,
      s.hullTop3 ?? null, extWeight, extAge,
      clsOrd,
    ];
    const hasExt = ext.some(v => v !== null);
    const pvBoat = [
      s.manualCourse ? (s.course ?? i + 1) : (s.previewCourse ?? null), s.previewStVal ?? null, s.tilt ?? null,
      s.weightAdj ?? null, s.propeller ? 1 : 0, Array.isArray(s.parts) ? s.parts.length : 0,
    ];
    const hasPvBoat = s.manualCourse || s.previewCourse != null || s.previewStVal != null || s.tilt != null || s.propeller || (s.parts && s.parts.length);
    return [
      i + 1,
      s.manualCourse ? (s.course ?? i + 1) : i + 1,
      s.motor,
      s.exh,
      s.hullRate ?? null,
      s.natWr ?? null,
      s.natTop2 ?? null,
      s.locWr ?? null,
      s.locTop2 ?? null,
      s.series ?? "",
      hasExt ? ext : null,
      hasPvBoat ? pvBoat : null,
      ...(currentRatings ? [currentRatings[i]] : []),
    ];
  });
  const times = slots.map(s => s[3]).filter(v => v !== null);
  const fraction = previewEnabled ? liveFraction(times.length) : 0;
  const fastest = fraction > 0 ? Math.min(...times) : null;
  const weather = inputValue(document.getElementById("race-wind-speed"));
  const wave = inputValue(document.getElementById("race-wave-height"));
  const grade = document.getElementById("race-grade").value || raceGrade(appState.raceTitle || "", racers, activeR?.gradeNumber ?? null);
  const legacyWind = appState.raceWind ? WIND_VALUES[Object.keys(DATA.wind).indexOf(appState.raceWind)] : null;
  const hasMatchEnv = ACTIVE_ENV?.tide && ACTIVE_RACE?.jcd === stadium.jcd;
  const tideLv = hasMatchEnv ? (ACTIVE_ENV.tide.levelAtHour ?? 0) : 0;
  const tideSlope = hasMatchEnv ? (ACTIVE_ENV.tide.slopeAtHour ?? 0) : 0;
  const dlStr = activeR?.deadline || "";
  const clHr = /^\d{2}/.test(dlStr) ? Number(dlStr.slice(0, 2)) : 14;
  const isNight = clHr >= 18 ? 1 : 0;
  const isMorn = clHr <= 11 ? 1 : 0;
  const rnoNorm = activeR?.rno != null ? (activeR.rno - 6.5) / 5.5 : 0;
  const gradeP = resolveGradeP(activeR?.gradeNumber ?? null, grade);
  const raceMeta = [
    isHighClass,
    weather ?? pvRace?.windSpeed ?? null,
    pvRace?.windDirCode ?? null,
    wave ?? pvRace?.waveHeight ?? null,
    pvRace?.waterTemp ?? null,
    tideLv,
    tideSlope,
    isNight,
    isMorn,
    rnoNorm,
    gradeP,
  ];
  const contexts = slots.map(([frame, course], i) => modelContext(
    racers[i], stadium, course, frame, appState.raceSeason, grade, weather ?? legacyWind, wave, raceMeta));
  // The daily form must end before the race day. Otherwise the race is forecast by the model alone.
  const raceDay = ACTIVE_RACE?.date ?? getJstDate();
  const form = REFINEMENT && formRows(FORM_STATE ?? venues.get(stadium.jcd)?.form, resultsUntil(), stadium.jcd, raceDay,
    appState.raceSlots.map(s => [s.reg, s.motorNo ?? null, s.hullNo ?? null]), currentCards?.flatMap(r => r[3]));
  // The long-run forecast expects its own entry, so it stays out of a race whose courses were changed by hand.
  const long = form && !appState.raceSlots.some(s => s.manualCourse)
    ? longLogs(LONG_FORECAST ?? venues.get(stadium.jcd)?.long, REFINEMENT, resultsUntil(), stadium.jcd, raceDay, activeR?.rno, racers.map(r => r.reg)) : null;
  const roughOn = Boolean(form && previewEnabled && roughWaterActive(ROUGH_WATER, REFINEMENT, MODEL, long, slots, contexts));
  const predict = boats => form ? refinedRace(MODEL, REFINEMENT, boats, contexts, form, long, ROUGH_WATER) : predictRace(MODEL, boats, contexts);
  const withoutExhibition = slots.map(s => [s[0], s[1], s[2], null, ...s.slice(4, 11), null, ...s.slice(12)]);
  const fallback = useExhibition => {
    const raw = slots.map(([, course, motor, time], i) => {
      const delta = time !== null && fastest !== null ? time - fastest : null;
      const exhRank = useExhibition && delta !== null ? delta < .001 ? "best" : delta < .035 ? "close" : "slow" : "";
      const known = racerById.get(racers[i].reg);
      if (!known) return DATA.params.nat_baseline[course].win;
      return predictOne(known, stadium.jcd, course, {
        season: appState.raceSeason, wind: appState.raceWind, exhRank, motor2ren: motor,
      }).win / 100;
    });
    return harville(normalizeWin(raw));
  };
  const beforeKey = JSON.stringify([
    MODEL?.model_id || MODEL?.version || 0,
    venues.get(stadium.jcd)?.as_of,
    stadium.jcd, appState.raceSeason, appState.raceWind, grade, weather, wave, raceMeta,
    racers.map(r => r.reg), withoutExhibition, form, long,
  ]);
  let before;
  if (lastBeforeCache && lastBeforeCache.model === MODEL && lastBeforeCache.key === beforeKey) {
    before = lastBeforeCache.pred;
  } else {
    before = MODEL ? predict(withoutExhibition) : summarizeRace(fallback(false));
    lastBeforeCache = { key: beforeKey, model: MODEL, pred: before };
  }
  let race = before;
  if (fraction > 0) {
    if (MODEL) {
      race = predict(slots);
    } else {
      const pre = fallback(false);
      const live = fallback(true);
      race = summarizeRace(pre.map((p, i) => (1 - fraction) * p + fraction * live[i]));
    }
  }
  // These weights were learned on the complete forecast after the exhibition.
  const site = siteTimes();
  const siteFits = Boolean(site && long && fraction === 1 && !conditionalStarters);
  const withSite = siteFits && siteOn && siteForecast;
  if (withSite) race = siteForecast(race, site);
  if (conditionalStarters) {
    race = conditionOnStarters(race, refundSet) || race;
    before = conditionOnStarters(before, refundSet) || before;
  }
  const verTag = MODEL?.version ? `v${MODEL.version}${form ? "＋調子補正" : ""}${long ? "＋長期" : ""}${withSite ? "＋独自展示" : ""} ` : "従来モデル · ";
  const mode = fraction === 0 ? "出走表モード" : fraction === 1 ? "直前モード" : "展示一部反映";
  const count = times.length > 0 && times.length < 6 ? `（展示 ${times.length}/6艇）` : "";
  document.getElementById("race-model-mode").textContent = `${verTag}${mode}${count}`;

  // 波乱度 = 1 - P(1コース1着), by the course of the exhibition when live
  const effCourses = fraction > 0 ? effectiveLiveCourses(slots) : slots.map(s => s[1] - 1);
  const c1BoatIdx = Math.max(0, effCourses.indexOf(0));
  const c1WinP = race.probabilities[c1BoatIdx]?.[0] ?? race.probabilities[0][0];
  const upsetPct = Math.round(Math.max(1, Math.min(99, (1 - c1WinP) * 100)));
  const upsetTone = c1WinP >= 0.62 ? "is-up" : (c1WinP >= 0.48 ? "is-teal" : (c1WinP >= 0.36 ? "is-warn" : "is-danger"));
  const upsetLbl = c1WinP >= 0.62 ? "イン堅め" : (c1WinP >= 0.48 ? "標準" : (c1WinP >= 0.36 ? "やや荒れ" : "波乱注意"));
  const upsetInfo = {
    pct: upsetPct,
    tone: upsetTone,
    label: upsetLbl,
    c1Frame: c1BoatIdx + 1,
    c1WinP,
  };
  lastBoatUpset = {
    cls: `upset-pill ${upsetTone}`,
    title: `1コース(${upsetInfo.c1Frame}枠) 1着予測 ${(c1WinP * 100).toFixed(1)}%`,
    text: `1C以外の勝率 ${upsetPct}%`,
  };
  applyBoatUpsetPill();

  // Distinguish confirmed refund frames & pre-race preview-missing frames

  const previewMissSet = new Set(activeR?.previewMissingFrames || []);
  const isRefundFrame = frame => refundSet.has(frame);
  const isRefundCode = code => refundSet.size > 0 && code.split("-").some(f => refundSet.has(Number(f)));

  let noticeBanner = "";
  if (refundSet.size > 0) {
    const rFrames = [...refundSet].sort((a, b) => a - b).map(f => `${f}枠`).join("・");
    noticeBanner = `<div class="scratch-banner">返還艇あり（${escapeHTML(rFrames)}）：該当枠を含む買い目は「返還」ラベルで分離しています${conditionalStarters ? "。欠場艇を除外した条件付き確率です。進入の繰り上がり・変動は未反映" : "（6艇モデルの確率は参考値）"}。</div>`;
  } else if (previewMissSet.size > 0) {
    const mFrames = [...previewMissSet].sort((a, b) => a - b).map(f => `${f}枠`).join("・");
    noticeBanner = `<div class="scratch-banner is-warn">展示情報欠測（${escapeHTML(mFrames)}）：欠場・返還の可能性があるため公式直前情報をご確認ください。</div>`;
  }

  const rows = slots.map(([frame, , , time], i) => {
    const [p, top2, top3] = race.probabilities[i];
    const delta = (p - before.probabilities[i][0]) * 100;
    const clock = fastest !== null && time === fastest ? ' <span class="badge-soft badge-home">入力内最速</span>' : "";
    const move = fraction > 0 ? ` <span class="ev-delta" title="出走表モードからの変動"><span class="${delta < 0 ? "is-down" : "is-up"}">${delta >= 0 ? "+" : ""}${delta.toFixed(2)}pt</span></span>` : "";
    const grade = escapeHTML(racers[i].grade);
    const s = appState.raceSlots[i];
    const courseSrc = s.manualCourse
      ? srcPill("manual", "手", "手動変更の進入コース")
      : (fraction > 0 && s.previewCourse != null ? srcPill("api", "API", "展示進入コース") : "");
    const refundTag = isRefundFrame(frame)
      ? ` ${srcPill("refund", "返還", "返還対象艇")}`
      : (previewMissSet.has(frame) ? ` ${srcPill("missing", "展示未", "展示情報欠測")}` : "");
    const racerNameHtml = racers[i].reg > 0
      ? `<button type="button" class="racer-jump-btn" data-jump-racer="${racers[i].reg}" data-jump-course="${effCourses[i] + 1}" title="${escapeHTML(racers[i].name)}の勝率即時予測を開く"><strong>${escapeHTML(racers[i].name)}</strong></button>`
      : `<strong>${escapeHTML(racers[i].name)}</strong>`;
    const metaBits = [];
    const exhDisp = time ?? s.exh;
    if (typeof exhDisp === "number" && Number.isFinite(exhDisp)) {
      const isFast = fastest !== null && time === fastest;
      metaBits.push(`<span class="${isFast ? "is-fast" : ""}" title="展示タイム">展${exhDisp.toFixed(2)}</span>`);
    }
    if (site) metaBits.push(`<span title="場の独自展示（一周・まわり足・直線、秒）">周${site[i].map(v => v.toFixed(2)).join("・")}</span>`);
    if (s.previewSt) {
      const isF = String(s.previewSt).startsWith("F") || (s.previewStVal != null && s.previewStVal < 0);
      metaBits.push(`<span class="${isF ? "is-warn" : ""}" title="展示スタートタイミング">ST ${escapeHTML(s.previewSt)}</span>`);
    }
    if (typeof s.motor === "number" && Number.isFinite(s.motor)) {
      metaBits.push(`<span class="${s.motor >= 40 ? "is-good" : ""}" title="モーター2連対率">M${s.motor.toFixed(1)}%</span>`);
    }
    if ((s.flying ?? 0) > 0 || (s.late ?? 0) > 0) {
      const fl = `${(s.flying ?? 0) > 0 ? `F${s.flying}` : ""}${(s.late ?? 0) > 0 ? `${(s.flying ?? 0) > 0 ? " " : ""}L${s.late}` : ""}`;
      metaBits.push(`<span class="is-warn" title="今期フライング・出遅れ">${fl}</span>`);
    }
    if (s.tilt != null && Math.abs(s.tilt) > 0.001) {
      const tStr = `T${s.tilt > 0 ? "+" : ""}${s.tilt.toFixed(1)}`;
      metaBits.push(`<span class="${s.tilt >= 0.5 ? "is-alert" : ""}" title="チルト角度">${tStr}</span>`);
    }
    if (s.parts && s.parts.length) {
      metaBits.push(`<span class="is-alert" title="部品交換：${escapeHTML(s.parts.join("・"))}">部:${escapeHTML(s.parts.join("・"))}</span>`);
    }
    if (s.propeller) {
      metaBits.push(`<span class="is-alert" title="プロペラ：${escapeHTML(s.propeller)}">ペラ:${escapeHTML(s.propeller)}</span>`);
    }
    if (Array.isArray(s.priorRuns) && s.priorRuns.length) {
      const prTxt = s.priorRuns.map(pr => `${pr.rno}R${pr.course}C${escapeHTML(pr.placeLabel)}`).join("・");
      metaBits.push(`<span class="is-prior" title="当日既走成績">当日 ${prTxt}</span>`);
    }
    const metaHtml = metaBits.length ? `<div class="boat-mini-meta num">${metaBits.join("")}</div>` : "";
    return `
      <tr class="${isRefundFrame(frame) ? "is-refund-row" : ""}">
        <td><span class="boat-pill b${frame}">${frame}</span><span class="field-hint"> ${effCourses[i] + 1}C</span> ${courseSrc}</td>
        <td class="boat-racer-cell"><div>${racerNameHtml} <span class="grade-tag g-${grade}">${grade}</span>${clock}${refundTag}</div>${metaHtml}</td>
        <td class="r num"><strong>${(p * 100).toFixed(2)}%</strong>${move}</td>
        <td class="r num">${isRefundFrame(frame) ? "返還" : `${(1 / p).toFixed(2)}倍 ${evCell("W" + frame, p, winReturn(p, EV_ODDS.get("W" + frame)))}`}</td>
        <td class="r num">${(top2 * 100).toFixed(2)}%</td>
        <td class="r num">${(top3 * 100).toFixed(2)}%</td>
      </tr>`;
  }).join("");

  tableWrap.innerHTML = `${noticeBanner}
    <table class="data-table">
      <thead><tr><th>枠・進入</th><th>選手</th><th class="r">1着率</th>
        <th class="r">単勝理論・EV</th><th class="r">2連対率</th><th class="r">3連対率</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>`;
  const hasApiDetail = Boolean(activeR && TODAY?.source === "openapi");
  const hasTide = hasMatchEnv && (tideLv !== 0 || tideSlope !== 0);
  const hasEnv = weather != null || wave != null || pvRace?.windSpeed != null || pvRace?.waveHeight != null || hasTide;
  const modePrefix = MODEL ? "" : "暫定・";
  const coverageMode = conditionalStarters ? "欠場艇を除外した参考確率" : fraction === 1
    ? `${modePrefix}直前モード（展示反映後）`
    : fraction > 0
      ? `${modePrefix}展示一部反映（${times.length}/6艇）`
      : hasApiDetail
        ? `${modePrefix}出走表モード（API詳細${hasEnv ? "・気象等" : ""}反映）`
        : hasEnv
          ? `${modePrefix}出走表モード（気象等反映）`
          : ACTIVE_RACE
            ? `${modePrefix}出走表モード（公式番組表のみ）`
            : `${modePrefix}出走表モード（手入力）`;
  const raceCond = activeRaceConditions();
  lastBoatSim = { race, site, stabilizer: raceCond.stabilizer, shortened: raceCond.shortened, refundSet, previewMissSet, isRefundCode, coverageMode, modeLabel: mode, conditional: conditionalStarters };
  const summary = document.getElementById("race-forecast-summary");
  const missingHistory = racers.flatMap((r, i) => r.reg && !racerById.has(r.reg) ? [i + 1] : []);
  const ranked = race.probabilities.map(([p], i) => ({ p, i })).sort((a, b) => b.p - a.p);
  const [lead, next] = ranked;
  const mass = race.trifecta.slice(0, 15).reduce((sum, [, p]) => sum + p, 0);
  const beforeMass = before.trifecta.slice(0, 15).reduce((sum, [, p]) => sum + p, 0);
  const delta = (mass - beforeMass) * 100;
  const previewButton = document.getElementById("preview-mode-btn");
  previewButton.hidden = !activeR || !times.length;
  previewButton.setAttribute("aria-pressed", String(previewEnabled));
  previewButton.textContent = previewEnabled ? "展示反映　出走表のみに切替" : "出走表のみ　展示反映に切替";
  const siteButton = document.getElementById("site-mode-btn");
  siteButton.hidden = !siteFits;
  siteButton.setAttribute("aria-pressed", String(Boolean(withSite)));
  siteButton.textContent = withSite ? "独自展示入り（試験中）　標準の予想に切替" : "標準の予想　独自展示入りに切替";
  const percent = p => (100 * p).toFixed(1) + "%";
  const detectedConditions = {
    wind: (weather ?? pvRace?.windSpeed ?? 0) >= 6 ? "強風" : null,
    wave: (wave ?? pvRace?.waveHeight ?? 0) >= 6 ? "高波" : null,
    outside: effCourses[lead.i] >= 3 ? "外コース本命" : null,
    course: pvRace?.hasCourseChange ? "展示で進入変更" : null,
    deep_in: effCourses[0] === 0 && effCourses.slice(3).some(c => c <= 2) ? "深イン警戒" : null,
    motor: motorResets?.size > 0 ? "初下ろし機あり" : null,
    history: missingHistory.length > 0 ? "選手履歴不足" : null,
  };
  const modeAlerts = MODEL?.risk_alerts?.[fraction > 0 ? "live" : "pre"] ?? [];
  const uncertainty = modeAlerts.map(key => detectedConditions[key]).filter(Boolean);
  if (raceCond.stabilizer) uncertainty.push("安定板使用");
  if (raceCond.shortened) uncertainty.push(`${raceCond.distance}m短縮`);
  const evidence = [];
  if (currentRatings) {
    const row = currentRatings[lead.i];
    if (row[3] > 0 && row[3] >= Math.max(...currentRatings.map(r => r[3]))) evidence.push("モーター機力上位");
    if (row[5] >= .25) evidence.push("前走までの展示足良好");
    if (effCourses[lead.i] === 0 && row[2] > 0) evidence.push("1コースの過去成績が良好");
    if (row[9]) evidence.push("進入固定");
  }
  summary.innerHTML = `
    <div class="section-heading"><h2>予想の要点</h2></div>
    <p class="section-sub">本命度 <strong>${concentration(race.probabilities.map(row => row[0]), mass)}/100</strong> · 1着確率の集中度とTOP15の合計。利益の指標ではありません。</p>
    ${uncertainty.length ? `<p class="section-sub">波乱・不確実性の警戒　${uncertainty.map(v => `<span class="alert-pill is-warn">${v}</span>`).join(" ")}</p>` : ""}
    ${evidence.length ? `<p class="section-sub">予想根拠の参考　${evidence.slice(0, 3).map(v => `<span class="badge-soft">${v}</span>`).join(" ")}</p>` : ""}
    <div class="meta-strip num">
      <span class="meta-chip">${lead.i + 1}号艇 ${escapeHTML(racers[lead.i].name)} <strong>${percent(lead.p)}</strong></span>
      <span class="meta-chip">2番手との差 <strong>${((lead.p - next.p) * 100).toFixed(1)}pt</strong></span>
      <span class="meta-chip">標準 TOP15 <strong>${percent(mass)}</strong>${fraction > 0 ? ` <span class="forecast-delta">${delta >= 0 ? "+" : ""}${delta.toFixed(1)}pt</span>` : ""}</span>
      <span class="meta-chip">15点すべて外れる確率 <strong>${percent(1 - mass)}</strong></span>
      ${missingHistory.length ? `<span class="meta-chip">選手履歴なし <strong>${missingHistory.join("・")}号艇</strong>（参考値）</span>` : ""}
    </div>
    <p class="section-sub">${times.length > 0 && times.length < 3 ? "展示モデルは3艇以上で反映 ／ " : ""}${escapeHTML(coverageMode)}${roughOn ? " ／ 荒天水面補正反映" : ""}${activeR?.result ? " ／ 確定後の再計算" : ""}${refundSet.size ? " ／ 返還あり・参考値" : ""}。確率上位15点、表示フィルター適用前。</p>
    ${withSite ? `<p class="section-sub">場の独自展示（一周・まわり足・直線）を足した試験中の予想です。12月の1,508レースでは、確率の精度は少し良くなり、的中率は変わりませんでした。</p>` : ""}`;
  summary.hidden = false;
  renderBoatTicketGrids(lastBoatSim, { exacta: true });
  renderRaceTactics(stadium, racers, slots, effCourses, weather ?? legacyWind, wave, upsetInfo);
  renderRaceResultReview(race, mode);
}

function renderRaceTactics(stadium, racers, slots, effCourses, windVal, waveVal, upsetInfo = null) {
  const panel = document.getElementById("race-tactics-panel");
  if (!panel || !stadium) return;

  const byCourse = new Map();
  slots.forEach(([frame], i) => {
    const course = effCourses[i] + 1;
    byCourse.set(course, { frame, course, slot: appState.raceSlots[i], racer: racers[i] });
  });

  const c1 = byCourse.get(1);
  const c2 = byCourse.get(2);
  const c3 = byCourse.get(3);
  const c4 = byCourse.get(4);

  const c1Adv = c1?.racer?.adv;
  const c2Adv = c2?.racer?.adv;
  const c3M = c3?.racer?.methods34;
  const c4M = c4?.racer?.methods34;

  const nige = c1Adv?.[0];
  const sasare = c1Adv?.[1];
  const makurare = c1Adv?.[2];
  const nigashi = c2Adv?.[3];
  const wallLabel = nigashi == null ? "" : (nigashi >= 58 ? "壁・強" : (nigashi <= 46 ? "壁・薄" : "標準"));

  const c3Atk = c3M ? (c3M[0] + c3M[1]) : null;
  const c4Atk = c4M ? (c4M[2] + c4M[3]) : null;
  const c3St = c3?.slot?.avgSt ?? c3?.racer?.courses?.[2]?.[4] ?? c3?.racer?.st1y ?? null;
  const c4St = c4?.slot?.avgSt ?? c4?.racer?.courses?.[3]?.[4] ?? c4?.racer?.st1y ?? null;

  const alerts = [];

  // F-hold alerts
  const fHolders = appState.raceSlots
    .map((s, i) => ({ frame: i + 1, name: shortRacerName(getSlotRacer(s).name), f: s.flying ?? 0 }))
    .filter(x => x.f > 0);
  if (fHolders.length) {
    const hasInnerF = fHolders.some(x => x.frame === 1);
    alerts.push(`<span class="alert-pill ${hasInnerF ? "is-danger" : "is-warn"}">F持ち警戒: ${fHolders.map(x => `${x.frame}枠${escapeHTML(x.name)}(F${x.f})`).join("・")}</span>`);
  }

  // Maezuke (front-entry) alerts for outer boats (4-6 frame)
  const maezukeBoats = appState.raceSlots
    .map((s, i) => ({ frame: i + 1, name: shortRacerName(getSlotRacer(s).name), pct: racerById.get(s.reg)?.adv?.[4] ?? 0 }))
    .filter(x => x.frame >= 4 && x.pct >= 15);
  if (maezukeBoats.length) {
    alerts.push(`<span class="alert-pill is-warn">前付け警戒: ${maezukeBoats.map(x => `${x.frame}枠${escapeHTML(x.name)} ${x.pct.toFixed(0)}%`).join("・")}</span>`);
  }

  // Kado (4C) attack alert
  if ((c4St != null && c3St != null && c3St - c4St >= 0.025) || (c4Atk != null && c4Atk >= 20)) {
    const detail = c4St != null && c3St != null
      ? `4C ST${c4St.toFixed(2)} vs 3C ST${c3St.toFixed(2)}`
      : `4C捲り系 ${c4Atk.toFixed(1)}%`;
    alerts.push(`<span class="alert-pill is-warn">4Cカド攻め注意（${detail}）</span>`);
  }

  // Wall strength alert
  if (nigashi != null && nigashi <= 46) {
    alerts.push(`<span class="alert-pill is-warn">2C壁薄い（逃がし率 ${nigashi.toFixed(1)}%）</span>`);
  } else if (nige != null && nige >= 70 && nigashi != null && nigashi >= 58) {
    alerts.push(`<span class="alert-pill is-up">イン鉄壁組合せ（1C逃げ${nige.toFixed(0)}% × 2C逃がし${nigashi.toFixed(0)}%）</span>`);
  }

  // Equipment & tuning alerts
  const modBoats = appState.raceSlots
    .map((s, i) => {
      const tags = [];
      if (s.propeller) tags.push(`ペラ${s.propeller}`);
      if (s.parts?.length) tags.push(s.parts.join("・"));
      if (s.tilt != null && s.tilt >= 0.5) tags.push(`チルト+${s.tilt.toFixed(1)}`);
      return { frame: i + 1, tags };
    })
    .filter(x => x.tags.length);
  if (modBoats.length) {
    alerts.push(`<span class="alert-pill is-teal">整備・チルト: ${modBoats.map(x => `${x.frame}枠(${escapeHTML(x.tags.join("/"))})`).join("・")}</span>`);
  }

  // Preview start-display F alerts
  const exhF = appState.raceSlots
    .map((s, i) => ({ frame: i + 1, st: s.previewSt }))
    .filter(x => x.st && String(x.st).startsWith("F"));
  if (exhF.length) {
    alerts.push(`<span class="alert-pill">展示F: ${exhF.map(x => `${x.frame}枠 ${escapeHTML(x.st)}`).join("・")}</span>`);
  }

  // Wind & wave alerts
  if ((windVal != null && windVal >= 5) || (waveVal != null && waveVal >= 5)) {
    const pv = ACTIVE_RACE?.race?.preview;
    const rel = pv?.windRelation ? `・${pv.windRelation}` : "";
    const windHint = pv?.windRelation === "向かい風" ? "捲り警戒" : (pv?.windRelation === "追い風" ? "差し・流れ注意" : "波乱注意");
    alerts.push(`<span class="alert-pill is-danger">強風/高波（風${windVal ?? "-"}m${rel}・波${waveVal ?? "-"}cm：${windHint}）</span>`);
  }

  // Stabilizer & shortened-lap alerts
  const raceCond = activeRaceConditions();
  if (raceCond.stabilizer || raceCond.shortened) {
    const condTags = [raceCond.stabilizer ? "安定板使用" : "", raceCond.shortened ? `2周短縮(${raceCond.distance}m)` : ""].filter(Boolean).join("・");
    alerts.push(`<span class="alert-pill is-danger">${condTags}（展示差のブレ拡大・荒れ水面注意）</span>`);
  }

  // Tide alert for tidal stadiums
  if (ACTIVE_ENV?.tide && ACTIVE_RACE?.jcd === stadium.jcd) {
    alerts.push(`<span class="alert-pill is-teal">潮位 ${escapeHTML(ACTIVE_ENV.tide.phase)}：${escapeHTML(ACTIVE_ENV.tide.racingHint)}</span>`);
  }

  const upsetBadge = upsetInfo
    ? `<span class="upset-pill ${upsetInfo.tone} num" title="1C(${upsetInfo.c1Frame}枠)勝率 ${(upsetInfo.c1WinP * 100).toFixed(1)}%">波乱度 ${upsetInfo.pct}%・${upsetInfo.label}</span>`
    : "";
  panel.innerHTML = `
    <div class="section-heading" style="margin-bottom:2px;">
      <h2>展開・波乱警戒ポイント</h2>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        ${upsetBadge}
        <span class="section-sub">過去2年決まり手 × 当日F/整備/気象/潮位</span>
      </div>
    </div>
    <div class="tactics-grid num">
      <div class="tactics-box">
        <span class="tactics-box-title">1Cイン逃げ × 2C壁</span>
        <div>
          <strong>${c1 ? `${c1.frame}枠 ${escapeHTML(shortRacerName(c1.racer.name))}` : "1C"}</strong>：
          逃げ <strong>${nige != null ? nige.toFixed(1) + "%" : "—"}</strong>
          <span class="section-sub" style="margin:0;">（差され ${sasare != null ? sasare.toFixed(1) + "%" : "—"} / 捲られ ${makurare != null ? makurare.toFixed(1) + "%" : "—"}）</span>
        </div>
        <div>
          <strong>${c2 ? `${c2.frame}枠 ${escapeHTML(shortRacerName(c2.racer.name))}` : "2C"}</strong>：
          2C逃がし率 <strong>${nigashi != null ? nigashi.toFixed(1) + "%" : "—"}</strong>${wallLabel ? ` <span class="badge-soft">${wallLabel}</span>` : ""}
        </div>
      </div>
      <div class="tactics-box">
        <span class="tactics-box-title">センター攻め手（3C・4Cカド）</span>
        <div>
          <strong>${c3 ? `${c3.frame}枠 ${escapeHTML(shortRacerName(c3.racer.name))}` : "3C"}</strong>：
          3C捲り ${c3M ? c3M[0].toFixed(1) + "%" : "—"} / 捲差 ${c3M ? c3M[1].toFixed(1) + "%" : "—"}${c3St != null ? ` ・ ST ${c3St.toFixed(2)}` : ""}
        </div>
        <div>
          <strong>${c4 ? `${c4.frame}枠 ${escapeHTML(shortRacerName(c4.racer.name))}` : "4C"}</strong>：
          4C捲り ${c4M ? c4M[2].toFixed(1) + "%" : "—"} / 捲差 ${c4M ? c4M[3].toFixed(1) + "%" : "—"}${c4St != null ? ` ・ ST ${c4St.toFixed(2)}` : ""}
        </div>
      </div>
    </div>
    ${alerts.length ? `<div class="tactics-alerts">${alerts.join("")}</div>` : `<div class="section-sub" style="margin:0;">特段の波乱警戒フラグなし（標準的な枠なり想定）</div>`}
  `;
  panel.hidden = false;
}

function renderRaceResultReview(simRace, modeLabel) {
  const card = document.getElementById("race-result-review");
  if (!card) return;
  const res = ACTIVE_RACE?.race?.result;
  if (!ACTIVE_RACE || !res || !res.boats?.length) {
    card.hidden = true;
    card.innerHTML = "";
    return;
  }

  const top3 = res.boats.filter(b => b.place != null && b.place <= 3);
  const podiumHtml = top3.map(b => `
    <span class="podium-item num">
      <strong>${b.place}着</strong>
      <span class="boat-pill b${b.frame}">${b.frame}</span>
      <span>${escapeHTML(b.name || `登録${b.reg}`)}</span>
      <span class="section-sub" style="margin:0;">(${b.course ?? b.frame}C${b.stSource ? ` ST ${escapeHTML(b.stSource)}` : ""})</span>
    </span>
  `).join("");

  const payChips = [];
  const winPay = res.payouts?.win?.[0];
  const exPay = res.payouts?.exacta?.[0];
  const qPay = res.payouts?.quinella?.[0];
  const triPay = res.payouts?.trifecta?.[0];
  if (winPay?.amount != null) payChips.push(`<span class="badge-soft num">単勝 ${escapeHTML(winPay.combination)}：<strong>${winPay.amount.toLocaleString()}円</strong></span>`);
  if (exPay?.amount != null) payChips.push(`<span class="badge-soft num">2連単 ${escapeHTML(exPay.combination)}：<strong>${exPay.amount.toLocaleString()}円</strong></span>`);
  if (qPay?.amount != null) payChips.push(`<span class="badge-soft num">2連複 ${escapeHTML(qPay.combination)}：<strong>${qPay.amount.toLocaleString()}円</strong></span>`);
  if (triPay?.amount != null) payChips.push(`<span class="badge-soft num">3連単 ${escapeHTML(triPay.combination)}：<strong>${triPay.amount.toLocaleString()}円</strong></span>`);
  if (res.refunds?.length) payChips.push(`<span class="alert-pill is-danger">返還艇: ${res.refunds.join("・")}枠</span>`);

  // Model verification against actual result
  const checks = [];
  const winner = top3.find(b => b.place === 1);
  if (winner && simRace?.probabilities) {
    const rankedWin = simRace.probabilities
      .map((row, idx) => ({ frame: idx + 1, p: row[0] }))
      .sort((a, b) => b.p - a.p);
    const winRank = rankedWin.findIndex(x => x.frame === winner.frame) + 1;
    const winProb = rankedWin[winRank - 1]?.p ?? 0;
    const hitBadge = winRank === 1 ? '<span class="alert-pill is-up">本命1着的中</span>' : `<span class="badge-soft">モデル1着予測 ${winRank}位</span>`;
    checks.push(`<div>1着 <strong>${winner.frame}枠</strong>：${hitBadge} （予測1着率 <strong>${(winProb * 100).toFixed(1)}%</strong> / 理論 ${(1 / Math.max(winProb, 1e-4)).toFixed(2)}倍）</div>`);
  }
  if (triPay?.combination && simRace?.trifecta) {
    const triIdx = simRace.trifecta.findIndex(([code]) => code === triPay.combination);
    if (triIdx >= 0) {
      const [, pTri] = simRace.trifecta[triIdx];
      const fairOdds = 1 / Math.max(pTri, 1e-6);
      const actualOdds = triPay.amount != null ? triPay.amount / 100 : null;
      const evStr = actualOdds != null ? ` ・ 実配当 ${actualOdds.toFixed(1)}倍` : "";
      checks.push(`<div>3連単 <strong class="mono">${escapeHTML(triPay.combination)}</strong>：モデル予測 <strong>${triIdx + 1}位</strong> / 120通り（確率 ${(pTri * 100).toFixed(2)}% / 理論 ${fairOdds.toFixed(1)}倍${evStr}）</div>`);
    }
  }
  const auto = activeAutoOdds();
  const oddsName = isProvisionalOdds(auto?.meta) ? "締切繰下げ前の仮オッズ" : "締切4分前";
  const evCheck = evaluateBoatResultEv(res, simRace?.trifecta, {
    autoOdds: auto?.map ?? null,
    autoQuinella: auto?.quinellaMap ?? null,
    isRefundCode: lastBoatSim?.isRefundCode || (() => false),
  });
  if (evCheck?.trifecta) {
    const t = evCheck.trifecta;
    const top10Badge = t.top10Hit
      ? `<span class="alert-pill is-up">EV ${t.top10Rank}位的中</span>${t.top10Roi != null ? `（均等${t.top10Count}点回収率 <strong>${(t.top10Roi * 100).toFixed(0)}%</strong>）` : ""}`
      : `<span class="badge-soft">EV TOP${t.top10Count} 不的中</span>`;
    const plusBit = t.plusCount > 0
      ? ` ／ EV≥1.00（${t.plusCount}点）：${t.plusHit ? `<strong class="is-up">的中${t.plusRoi != null ? `（回収率 ${(t.plusRoi * 100).toFixed(0)}%）` : ""}</strong>` : "不的中"}`
      : "";
    checks.push(`<div>${oddsName} 3連単EV：${top10Badge}${plusBit}</div>`);
  }
  if (evCheck?.quinella) {
    const q = evCheck.quinella;
    const qPlusBit = q.plusCount > 0
      ? (q.plusHit
        ? `<span class="alert-pill is-up">EV≥1.00的中</span>（${q.plusCount}点回収率 <strong>${q.plusRoi != null ? (q.plusRoi * 100).toFixed(0) + "%" : "—"}</strong>）`
        : `<span class="badge-soft">EV≥1.00（${q.plusCount}点）不的中</span>`)
      : '<span class="badge-soft">EV≥1.00該当なし</span>';
    checks.push(`<div>${oddsName} 2連複 <strong class="mono">${escapeHTML(q.code)}</strong>：EV ${q.rank ?? "—"}位 / ${q.total}通り · ${qPlusBit}</div>`);
  }

  const venue = stadiumById.get(ACTIVE_RACE.jcd)?.name ?? ACTIVE_RACE.jcd;
  card.innerHTML = `
    <div class="section-heading" style="margin-bottom:8px;">
      <h2>確定結果 ＆ 現在の条件での再計算（${escapeHTML(venue)} ${ACTIVE_RACE.race.rno}R）</h2>
      <span class="badge-soft">${res.technique ? `決まり手：${escapeHTML(res.technique)}` : "確定"} · ${escapeHTML(modeLabel)}</span>
    </div>
    <div class="result-podium">${podiumHtml}</div>
    ${!triPay ? '<p class="section-sub">3連単の公式払戻は確認待ちです。</p>' : ""}
    ${payChips.length ? `<div class="result-payouts">${payChips.join("")}</div>` : ""}
    ${checks.length ? `<div class="result-model-check num">${checks.join("")}</div>` : ""}
  `;
  card.hidden = false;
}

function seasonFor(iso) {
  const month = Number(iso.slice(5, 7));
  return ["winter", "spring", "summer", "autumn"][Math.floor((month % 12) / 3)];
}

function matchingTop3(equipment, officialNumber, officialRate) {
  return equipment?.[0] === officialNumber && Math.abs(equipment[1] - officialRate) <= .02 ? equipment[2] : null;
}

function shortRacerName(name) {
  const s = String(name || "").trim();
  if (!s) return "";
  const parts = s.split(/[\s　]+/).filter(Boolean);
  return parts[0] || s.slice(0, 3);
}

function formatCourseOrder(boats) {
  return [...boats]
    .sort((a, b) => (a.previewCourse ?? a.frame) - (b.previewCourse ?? b.frame))
    .map(b => b.frame)
    .join("");
}

function renderQuickExhibitionPanel() {
  const panel = document.getElementById("quick-exh-panel");
  const grid = document.getElementById("quick-exh-grid");
  const apiExhBtn = document.getElementById("apply-api-exh-btn");
  const apiCourseBtn = document.getElementById("apply-api-course-btn");
  if (!panel || !grid) return;

  panel.hidden = false;
  grid.replaceChildren();
  appState.raceSlots.forEach((slot, idx) => {
    const frame = idx + 1;
    const racer = getSlotRacer(slot);
    const pillKind = slot.exh == null ? "missing" : (slot.exhSource === "api" ? "api" : "manual");
    const pillLbl = slot.exh == null ? "未" : (slot.exhSource === "api" ? "API" : "手");
    const cell = document.createElement("label");
    cell.className = "quick-exh-item";
    cell.innerHTML = `
      <span class="quick-exh-item-top">
        <span class="boat-pill b${frame}">${frame}</span>
        <span class="quick-exh-name">${escapeHTML(shortRacerName(racer.name))}</span>
        <span data-qexh-src="${frame}">${srcPill(pillKind, pillLbl)}</span>
      </span>
      <input type="number" id="quick-exh-${frame}" class="quick-exh-input num" inputmode="decimal"
        step="0.01" min="5" max="9" value="${slot.exh != null ? slot.exh.toFixed(2) : ""}" placeholder="6.80"
        aria-label="${frame}枠 ${escapeHTML(racer.name)}の展示タイム" />
    `;
    const input = cell.querySelector("input");
    input.oninput = ({ target }) => {
      userEditedRaceSlots = true;
      slot.exh = inputValue(target);
      if (slot.exh != null) enablePreviewIfDisabled();
      slot.exhSource = slot.exh != null ? "manual" : null; slot.exhCleared = slot.exh == null;
      const srcWrap = cell.querySelector(`[data-qexh-src="${frame}"]`);
      if (srcWrap) srcWrap.innerHTML = slot.exh != null ? srcPill("manual", "手") : srcPill("missing", "未");
      const slotEl = document.querySelectorAll("#race-slots .race-slot")[idx];
      const slotExh = slotEl?.querySelector('[data-slot="exh"]');
      if (slotExh && slotExh.value !== target.value) slotExh.value = target.value;
      debouncedRaceSim();
    };
    input.onchange = () => debouncedRaceSim.flush();
    grid.appendChild(cell);
  });

  const pv = ACTIVE_RACE?.race?.preview;
  if (pv && pv.exhCount >= 3) {
    apiExhBtn.hidden = false;
    apiExhBtn.textContent = pv.exhCount === 6 ? "API展示を参考入力" : `API展示を参考入力 (${pv.exhCount}/6)`;
  } else {
    apiExhBtn.hidden = true;
  }

  if (pv && pv.hasCourseChange && pv.previewCourses) {
    const order = formatCourseOrder(ACTIVE_RACE.race.boats);
    apiCourseBtn.hidden = false;
    apiCourseBtn.textContent = `展示進入を反映 (${order})`;
  } else {
    apiCourseBtn.hidden = true;
  }
}

function renderRaceSummary() {
  const box = document.getElementById("today-race-summary");
  if (!box) return;
  if (!ACTIVE_RACE) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const { jcd, date, race } = ACTIVE_RACE;
  const stadium = stadiumById.get(jcd);
  const venue = stadium?.name ?? jcd;
  const pv = race.preview;
  const chips = [];
  if (race.dayLabel) chips.push(`<span class="badge-soft">${escapeHTML(race.dayLabel)}</span>`);
  if (race.subtitle) chips.push(`<span class="badge-soft">${escapeHTML(race.subtitle)}</span>`);
  if (race.deadline) chips.push(`<span class="badge-soft num">締切 ${escapeHTML(race.deadline)} JST</span>`);
  if (race.finished) chips.push(`<span class="badge-soft">終了済</span>`);
  if (race.scratchedRace) chips.push(`<span class="alert-pill is-danger">欠場あり（${(race.missingFrames || []).join("・")}枠）</span>`);
  const cond = activeRaceConditions();
  if (cond.stabilizer) chips.push('<span class="alert-pill is-danger" title="荒天・高波対応のため全艇に安定板を装着（展示タイム差のブレ拡大に注意）">安定板使用</span>');
  if (cond.shortened) chips.push(`<span class="alert-pill is-warn" title="2周短縮レース（${cond.distance}m）">${cond.distance}m短縮</span>`);
  if (pv?.weather) chips.push(`<span class="badge-soft">${escapeHTML(pv.weather)}</span>`);
  if (pv?.windSpeed != null) {
    const rel = pv.windRelation && pv.windRelation !== pv.windDir ? `・${escapeHTML(pv.windRelation)}` : "";
    const dir = pv.windDir ? ` ${escapeHTML(pv.windDir)}${rel}` : "";
    chips.push(`<span class="badge-soft num">風 ${pv.windSpeed}m${dir} ${srcPill("api", "API")}</span>`);
  } else if (ACTIVE_ENV?.forecast) {
    const fc = ACTIVE_ENV.forecast;
    chips.push(`<span class="badge-soft num">予報風 ${fc.windSpeed.toFixed(1)}m ${escapeHTML(fc.windDir)} ${srcPill("api", "予報")}</span>`);
    chips.push(`<button type="button" id="apply-forecast-wind-btn" class="chip-btn forecast-apply-btn">予報風速を反映</button>`);
  }
  if (pv?.waveHeight != null) chips.push(`<span class="badge-soft num">波 ${pv.waveHeight}cm ${srcPill("api", "API")}</span>`);
  if (pv?.exhCount) chips.push(`<span class="badge-soft num">API展示 ${pv.exhCount}/6艇あり</span>`);
  if (ACTIVE_ENV?.tide) {
    const td = ACTIVE_ENV.tide;
    const hl = `満${td.highs.join("/")}/干${td.lows.join("/")}`;
    chips.push(`<span class="badge-soft tide-chip num" title="${escapeHTML(td.racingHint)}">潮位: ${escapeHTML(td.phase)}（${hl} · 潮差${td.rangeCm}cm）${srcPill("api", "API")}</span>`);
  } else if (ACTIVE_ENV?.hasTide && !ACTIVE_ENV.tide) {
    chips.push(`<span class="badge-soft is-warn" title="Open-Meteo Marine潮位データの取得に失敗したため標準値0で計算しています">潮位: 未取得（標準0で代用）${srcPill("missing", "未")}</span>`);
  }

  // Same-day track bias (prior finished races at this venue)
  const trend = computeVenueTrend(TODAY?.venues?.[jcd], race.rno);
  let trendHtml = "";
  if (trend && trend.validWinners >= 1) {
    const label = trend.isPriorOnly
      ? `本日ここまでの水面（${trend.fromRno}R〜${trend.toRno}R）`
      : `本日の水面結果（${trend.fromRno}R〜${trend.toRno}R）`;
    const rawDiff = stadium && trend.c1WinPct != null ? trend.c1WinPct - stadium.an_w[0] : null;
    const c1Diff = rawDiff != null && Math.abs(rawDiff) < 0.05 ? 0 : rawDiff;
    const c1DiffStr = c1Diff != null
      ? ` <span class="${c1Diff >= 4 ? "is-up" : (c1Diff <= -4 ? "is-down" : "")}">(通年比 ${c1Diff >= 0 ? "+" : ""}${c1Diff.toFixed(1)}pt)</span>`
      : "";
    const techParts = ["逃げ", "差し", "まくり", "まくり差し", "抜き", "恵まれ"]
      .filter(k => trend.techniques[k])
      .map(k => `${k}${trend.techniques[k]}`);
    const windTrend = trend.recentWinds.length >= 2
      ? `直近風速 ${trend.recentWinds.map(w => `${w.rno}R:${w.speed}m`).join("→")}`
      : "";
    trendHtml = `
      <div class="today-venue-trend num">
        <div class="today-venue-trend-head">
          <span>${escapeHTML(label)}</span>
          <span>1C勝率 <strong>${trend.c1WinPct.toFixed(1)}%</strong> (${trend.c1Wins}/${trend.validWinners})${c1DiffStr}</span>
        </div>
        <div class="today-venue-trend-row">
          ${techParts.length ? `<span>決まり手: ${escapeHTML(techParts.join("・"))}</span>` : ""}
          ${trend.avgTrifecta != null ? `<span>3連単平均 ${trend.avgTrifecta.toLocaleString()}円（万舟${trend.manshuCount}回）</span>` : ""}
          ${windTrend ? `<span>${escapeHTML(windTrend)}</span>` : ""}
        </div>
      </div>
    `;
  }

  const urls = race.officialUrls;
  const srcTag = TODAY?.source === "official" ? srcPill("official", "公式") : srcPill("api", "API");
  const venueRaces = TODAY?.venues?.[jcd] || [];
  const curIdx = venueRaces.findIndex(r => r.rno === race.rno);
  const prevRace = curIdx > 0 ? venueRaces[curIdx - 1] : null;
  const nextRace = curIdx >= 0 && curIdx < venueRaces.length - 1 ? venueRaces[curIdx + 1] : null;
  const stepHtml = venueRaces.length > 1 ? `
    <span class="race-step-group" role="group" aria-label="前後レース移動">
      <button type="button" class="race-step-btn" id="boat-prev-race-btn" ${prevRace ? "" : "disabled"} aria-label="前のレース">◀ 前R</button>
      <button type="button" class="race-step-btn" id="boat-next-race-btn" ${nextRace ? "" : "disabled"} aria-label="次のレース">次R ▶</button>
    </span>` : "";
  const shareBtnHtml = `<button type="button" class="race-share-btn" id="boat-copy-race-url-btn" title="このレースの直リンクURLをコピー">レースURLコピー</button>`;
  box.innerHTML = `
    <div class="race-summary-top">
      <div class="race-summary-title">
        ${race.gradeLabel ? `<span class="badge-soft">${escapeHTML(race.gradeLabel)}</span>` : ""}
        <span>${escapeHTML(jcd)} ${escapeHTML(venue)} ${race.rno}R</span>
        ${race.title ? `<span style="font-weight:600;color:var(--ink-2);">${escapeHTML(race.title)}</span>` : ""}
        ${stepHtml}
        ${shareBtnHtml}
      </div>
      <span class="section-sub num" style="margin:0;">${srcTag} ${escapeHTML(TODAY?.sourceLabel || date)}</span>
    </div>
    <div class="race-summary-meta"><span id="boat-upset-pill"></span>${chips.join("")}</div>
    ${trendHtml}
    <div class="official-links">
      <a class="ext-link-pill" href="${escapeHTML(urls.beforeinfo)}" target="_blank" rel="noopener noreferrer">公式 直前情報（展示）↗</a>
      <a class="ext-link-pill" href="${escapeHTML(urls.racelist)}" target="_blank" rel="noopener noreferrer">公式 出走表 ↗</a>
      <a class="ext-link-pill" href="${escapeHTML(urls.odds3t)}" target="_blank" rel="noopener noreferrer">公式 3連単オッズ ↗</a>
      <a class="ext-link-pill" href="${escapeHTML(urls.stadiumHome)}" target="_blank" rel="noopener noreferrer">${escapeHTML(venue)}公式（オリジナル展示）↗</a>
    </div>
  `;
  const stepTo = target => {
    if (!target) return;
    document.querySelectorAll("#today-race-buttons button").forEach(b => {
      b.setAttribute("aria-pressed", String(Number(b.dataset.rno) === target.rno));
    });
    selectOfficialRace(jcd, target, date);
  };
  const prevBtn = box.querySelector("#boat-prev-race-btn");
  if (prevBtn) prevBtn.onclick = () => stepTo(prevRace);
  const nextBtn = box.querySelector("#boat-next-race-btn");
  if (nextBtn) nextBtn.onclick = () => stepTo(nextRace);
  const shareBtn = box.querySelector("#boat-copy-race-url-btn");
  if (shareBtn) {
    shareBtn.onclick = async () => {
      const url = new URL(window.location.pathname, window.location.origin);
      url.searchParams.set("view", "race");
      url.searchParams.set("date", date);
      url.searchParams.set("v", jcd);
      url.searchParams.set("rno", String(race.rno));
      url.hash = "race";
      try {
        await navigator.clipboard.writeText(url.toString());
        showToast(`${venue}${race.rno}R の共有URLをコピーしました`);
      } catch {
        window.history.replaceState(null, "", url.toString());
        showToast("URLをアドレスバーに反映しました");
      }
    };
  }
  const fcBtn = box.querySelector("#apply-forecast-wind-btn");
  if (fcBtn && ACTIVE_ENV?.forecast) {
    fcBtn.onclick = () => {
      document.getElementById("race-wind-speed").value = String(ACTIVE_ENV.forecast.windSpeed);
      appState.manualEnv.wind = true;
      syncWindSelectState();
      renderRaceSimulation();
      showToast(`予報風速 ${ACTIVE_ENV.forecast.windSpeed.toFixed(1)}m を反映しました`);
    };
  }
  applyBoatUpsetPill();
  box.hidden = false;
}

function clearActiveRaceSelection() {
  ACTIVE_RACE = null;
  ACTIVE_ENV = null;
  envFetchedKey = null;
  lastBoatUpset = null;
  envRequestSeq++;
  debouncedRaceSim.cancel();
  document.querySelectorAll("#today-race-buttons [aria-pressed=true]").forEach(button =>
    button.setAttribute("aria-pressed", "false"));
  if (appState.view !== "race") {
    viewDirty.raceSlots = true;
    viewDirty.race = true;
    return;
  }
  renderRaceSummary();
  renderQuickExhibitionPanel();
}

// The chosen day has no races. Keep the six racers as a start for manual input, and drop the rest.
function leaveOfficialRace() {
  noRaceDay = true;
  userEditedRaceSlots = false;
  fullTickets = false;
  clearBoatOddsPoll();
  EV_ODDS.clear();
  savedOdds = {};
  lastBoatSim = null;
  boatGridStale = false;
  appState.raceTitle = "";
  appState.trifectaHead = "all";
  appState.evFilter = "all";
  appState.evQuinellaShowAll = false;
  appState.manualEnv = { wind: false, wave: false, grade: false };
  document.getElementById("trifecta-head-filter").value = "all";
  document.querySelectorAll("[data-ev-filter]").forEach(b => {
    const act = b.dataset.evFilter === "all";
    b.classList.toggle("is-active", act);
    b.setAttribute("aria-pressed", String(act));
  });
  for (const id of ["race-wind-speed", "race-wave-height", "race-grade"]) document.getElementById(id).value = "";
  syncWindSelectState();
  clearActiveRaceSelection();
  if (appState.view === "race") renderRaceSimulation();
}

function matchingOfficialLineup(venue, race, date) {
  if (OFFICIAL_TODAY_RAW?.date !== date) return null;
  const card = OFFICIAL_TODAY_RAW.venues?.[venue]?.find(r => r[0] === race.rno)?.[3];
  return card?.length === 6 && race.boats.every(b => card[b.frame - 1]?.[1] === b.reg) ? card : null;
}

function selectOfficialRace(jcd, race, date, { ocrEntries = [], preserveExh = false, forceEnvRefresh = false } = {}) {
  const sameRace = ACTIVE_RACE?.date === date && ACTIVE_RACE?.jcd === jcd && ACTIVE_RACE?.race?.rno === race.rno;
  const keepInputs = preserveExh && sameRace;
  const keptApi = keepInputs && appState.raceSlots.some(s => s.exhSource === "api");
  const prevSlotsByFrame = keepInputs
    ? new Map(appState.raceSlots.map((s, idx) => [idx + 1, s]))
    : new Map();
  const prevWind = keepInputs && appState.manualEnv.wind ? document.getElementById("race-wind-speed").value : null;
  const prevWave = keepInputs && appState.manualEnv.wave ? document.getElementById("race-wave-height").value : null;
  const prevGrade = keepInputs && appState.manualEnv.grade ? document.getElementById("race-grade").value : null;

  ACTIVE_RACE = { jcd, date, race };
  refreshLabel(TODAY);
  ACTIVE_ENV = null;
  appState.raceJcd = jcd;
  appState.raceTitle = race.title || "";
  appState.raceSeason = seasonFor(date);
  if (!keepInputs) {
    previewEnabled = true;
    conditionalStarters = false;
    fullTickets = false;
    appState.raceWind = "";
    appState.trifectaHead = "all";
    appState.evFilter = "all";
    appState.evQuinellaShowAll = false;
    appState.manualEnv = { wind: false, wave: false, grade: false };
    EV_ODDS.clear();
    document.querySelectorAll("[data-ev-filter]").forEach(b => {
      const act = b.dataset.evFilter === "all";
      b.classList.toggle("is-active", act);
      b.setAttribute("aria-pressed", String(act));
    });
  }
  const priorRunMap = getSameDayPriorRuns(TODAY?.venues?.[jcd], race.rno);
  const boatByFrame = new Map((race.boats || []).map(b => [b.frame, b]));
  const keepCourses = keepInputs && boatByFrame.size === 6 &&
    race.boats.every(boat => prevSlotsByFrame.get(boat.frame)?.reg === boat.reg) &&
    new Set(appState.raceSlots.map(slot => slot.course)).size === 6 &&
    appState.raceSlots.every(slot => Number.isInteger(slot.course) && slot.course >= 1 && slot.course <= 6);
  savedOdds = Object.fromEntries(validRaceOdds(readSavedOdds(), race.boats));
  EV_ODDS.clear();
  for (const [key, row] of Object.entries(savedOdds)) EV_ODDS.set(key, row.odds);
  persistOdds();
  const original = matchingOfficialLineup(jcd, race, date);
  appState.raceSlots = [1, 2, 3, 4, 5, 6].map((frame, i) => {
    const b = boatByFrame.get(frame);
    if (!b) {
      const card = original?.find(e => e[0] === frame);
      return { course: frame, reg: card?.[1] || 0,
        motorNo: card?.[4], motor: card?.[5], hullNo: card?.[6], hullRate: card?.[7],
        series: card?.[8], natWr: card?.[9], natTop2: card?.[10], locWr: card?.[11], locTop2: card?.[12],
        lastReg: prevSlotsByFrame.get(frame)?.reg || prevSlotsByFrame.get(frame)?.lastReg, name: card?.[2] || "欠場", grade: card?.[3] || "—", exh: null, exhSource: null };
    }
    const ocr = ocrEntries[i];
    const prev = prevSlotsByFrame.get(frame);
    const sameReg = prev && prev.reg === b.reg;
    const automatic = race.preview?.exhCount === 6 && !race.result && !race.scratchedRace;
    const apiExh = (automatic || keptApi) && (!sameReg ||
      (prev.exhSource === "api" || (prev.exh == null && !prev.exhCleared)));
    const keptExh = apiExh ? (b.previewExh ?? null) : sameReg && prev.exh != null ? prev.exh : null;
    const keptExhSrc = apiExh ? "api" : keptExh !== null ? "manual" : null;
    return {
      course: keepCourses && prev.manualCourse ? prev.course :
        keepCourses && prev.apiCourse ? (race.preview?.previewCourses?.[i] ?? frame) : frame,
      apiCourse: Boolean(keepCourses && prev.apiCourse && !prev.manualCourse),
      manualCourse: Boolean(keepCourses && prev.manualCourse),
      reg: b.reg,
      name: b.name,
      grade: b.grade,
      flying: b.flying,
      late: b.late,
      avgSt: b.avgSt,
      age: b.age,
      weight: b.weight,
      bAge: b.bAge ?? null,
      bWeight: b.bWeight ?? null,
      natWr: b.natWr,
      natTop2: b.natTop2,
      natTop3: b.natTop3,
      locWr: b.locWr,
      locTop2: b.locTop2,
      locTop3: b.locTop3,
      motorNo: b.motorNo,
      motor: sameReg && prev.motorNo === b.motorNo && prev.motorManual ? prev.motor : b.motor,
      motorManual: Boolean(sameReg && prev.motorNo === b.motorNo && prev.motorManual),
      motorTop3: b.motorTop3 ?? matchingTop3(ocr?.motor, b.motorNo, b.motor),
      hullNo: b.hullNo,
      hullRate: sameReg && prev.hullNo === b.hullNo && prev.hullManual ? prev.hullRate : b.hullRate,
      hullManual: Boolean(sameReg && prev.hullNo === b.hullNo && prev.hullManual),
      hullTop3: b.hullTop3 ?? matchingTop3(ocr?.hull, b.hullNo, b.hullRate),
      series: b.series,
      previewCourse: b.previewCourse,
      previewSt: b.previewSt,
      previewStVal: b.previewStVal,
      weightAdj: b.weightAdj,
      tilt: b.tilt,
      propeller: b.propeller,
      parts: b.parts,
      priorRuns: priorRunMap.get(b.reg) || [],
      exh: keptExh,
      exhSource: keptExhSrc,
      exhCleared: Boolean(sameReg && prev.exhCleared),
    };
  });
  const pv = race.preview;
  for (const [id, value] of Object.entries({
    "race-stadium-select": jcd,
    "race-season-select": appState.raceSeason,
    "race-wind-select": keepInputs ? document.getElementById("race-wind-select").value : "",
    "race-wind-speed": prevWind !== null ? prevWind : (pv?.windSpeed != null ? String(pv.windSpeed) : ""),
    "race-wave-height": prevWave !== null ? prevWave : (pv?.waveHeight != null ? String(pv.waveHeight) : ""),
    "trifecta-head-filter": appState.trifectaHead,
    "race-grade": prevGrade !== null ? prevGrade : (race.modelGrade || ""),
  })) document.getElementById(id).value = value;
  syncWindSelectState();

  debouncedRaceSim.cancel();
  envFetchedKey = null;
  lastBoatUpset = null;
  if (!keepInputs) {
    lastBoatSim = null;
    updateBoatEvFilterBadges();
  }
  const venue = stadiumById.get(jcd)?.name ?? jcd;
  document.getElementById("today-race-status").textContent = race.scratchedRace
    ? `${date} JST · ${venue} ${race.rno}R は欠場あり（${(race.missingFrames || []).join("・")}枠欠場・6艇モデル対象外）`
    : `${date} JST · ${venue} ${race.rno}R の6艇・機材情報を自動反映しました${keepInputs ? "（手入力を保持）" : "（展示タイムは下で手入力できます）"}`;
  if (appState.view !== "race") {
    viewDirty.raceSlots = true;
    viewDirty.race = true;
    pendingEnvForceRefresh = pendingEnvForceRefresh || forceEnvRefresh;
    return;
  }
  viewDirty.raceSlots = false;
  viewDirty.race = false;
  renderRaceSummary();
  renderRaceSlots();
  renderQuickExhibitionPanel();
  renderRaceSimulation();
  ensureActiveRaceEnv(forceEnvRefresh);
}

function ensureActiveRaceEnv(forceRefresh = false) {
  if (!ACTIVE_RACE) return;
  const { jcd, date, race } = ACTIVE_RACE;
  const key = `${date}:${jcd}:${race.rno}`;
  if (!forceRefresh && envFetchedKey === key) return;
  envFetchedKey = key;
  // Asynchronously enrich with tide (12 tidal venues) and hourly forecast wind
  const seq = ++envRequestSeq;
  fetchVenueEnvironment(jcd, date, race.deadline, { forceRefresh }).then(env => {
    if (seq !== envRequestSeq || !ACTIVE_RACE || ACTIVE_RACE.jcd !== jcd || ACTIVE_RACE.race.rno !== race.rno) return;
    const prevTideLv = ACTIVE_ENV?.tide?.levelAtHour ?? 0;
    const prevTideSlope = ACTIVE_ENV?.tide?.slopeAtHour ?? 0;
    ACTIVE_ENV = env;
    const nextTideLv = env?.tide?.levelAtHour ?? 0;
    const nextTideSlope = env?.tide?.slopeAtHour ?? 0;
    const tideChanged = nextTideLv !== prevTideLv || nextTideSlope !== prevTideSlope;
    if (appState.view !== "race") {
      viewDirty.raceSlots = true;
      if (tideChanged) viewDirty.race = true;
      return;
    }
    renderRaceSummary();
    if (tideChanged) renderRaceSimulation();
  });
}

function renderRaceDay(dayData, { preferredJcd = null, preferredRno = null, autoSelect = true, preserveExh = false, forceEnvRefresh = false } = {}) {
  const message = document.getElementById("today-race-status");
  const select = document.getElementById("today-venue");
  const buttons = document.getElementById("today-race-buttons");
  if (!dayData || !dayData.venueCodes?.length) {
    TODAY = null;
    programBoard.setLive(null, document.getElementById("today-date")?.value || null);
    select.replaceChildren();
    select.disabled = true;
    buttons.replaceChildren();
    // A forecast typed in after the day was chosen belongs to no race. A repeated check leaves it alone.
    if (ACTIVE_RACE || !userEditedRaceSlots) leaveOfficialRace();
    message.textContent = "選択した日付の出走表データが見つかりませんでした。別の日付を選ぶか、下で手入力できます。";
    return;
  }

  noRaceDay = false;
  TODAY = dayData;
  programBoard.setLive(dayData);
  const venueCodes = dayData.venueCodes.filter(jcd => stadiumById.has(jcd));
  select.replaceChildren(...venueCodes.map(jcd => {
    const races = dayData.venues[jcd] || [];
    const unfinished = races.filter(r => !r.finished).length;
    const tag = dayData.date === getJstDate()
      ? (unfinished > 0 ? `（残${unfinished}R）` : "（終了）")
      : `（${races.length}R）`;
    return new Option(`${jcd} ${stadiumById.get(jcd).name}${tag}`, jcd);
  }));
  select.disabled = !venueCodes.length;

  const initialJcd = (preferredJcd && venueCodes.includes(preferredJcd))
    ? preferredJcd
    : pickDefaultVenue(dayData, new Set(venueCodes));
  if (initialJcd) select.value = initialJcd;

  function showRaces({ pickRno = null, shouldSelect = true, keepExh = false } = {}) {
    const jcd = select.value;
    const races = dayData.venues[jcd] ?? [];
    const targetRace = pickRno != null
      ? (races.find(r => r.rno === pickRno) || pickDefaultRace(races, dayData.date))
      : pickDefaultRace(races, dayData.date);

    buttons.replaceChildren(...races.map(race => {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.rno = String(race.rno);
      button.className = `race-num-btn num${race.finished ? " is-finished" : ""}${race.scratchedRace ? " is-scratched" : ""}`;
      const dot = race.preview?.exhCount >= 3 && !race.finished && !race.scratchedRace ? '<span class="rnum-dot" title="直前情報あり"></span>' : "";
      const subText = race.scratchedRace ? "欠" : (race.finished ? "済" : (race.deadline || ""));
      button.innerHTML = `<span class="rnum-main">${race.rno}R${dot}</span><span class="rnum-sub">${escapeHTML(subText)}</span>`;
      const isSelected = shouldSelect && targetRace && race.rno === targetRace.rno;
      button.setAttribute("aria-pressed", String(Boolean(isSelected)));
      button.onclick = () => {
        buttons.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
        selectOfficialRace(jcd, race, dayData.date);
      };
      return button;
    }));

    if (shouldSelect && targetRace) {
      selectOfficialRace(jcd, targetRace, dayData.date, { preserveExh: keepExh, forceEnvRefresh });
    }
  }

  select.onchange = () => showRaces({ shouldSelect: true });
  message.textContent = `${dayData.date} JST · ${venueCodes.length}場開催 · ${dayData.sourceLabel}`;
  showRaces({ pickRno: preferredRno, shouldSelect: autoSelect, keepExh: preserveExh });
}

let boardVersion = null;
let boardStamp = 0;
let boardWarning = "";
let lastCheck = 0;
let loadingDay = false;

async function loadProgramPair() {
  const version = await publicRevision("main");
  if (version && boardVersion === version && OFFICIAL_TODAY_RAW?.date === getJstDate()) return { unchanged: true };
  const base = version && "https://raw.githubusercontent.com/imakurudev-eng/-/" + version + "/boatrace/data/";
  for (const source of [base, "./data/"].filter(Boolean)) {
    try {
      const [raw, scores] = await Promise.all(["today_races", "program_scores"].map(async name => {
        const res = await fetch(source + name + ".json", { cache: source === base ? "default" : "no-store", signal: AbortSignal.timeout(6500) });
        if (!res.ok) throw new Error("board unavailable");
        return res.json();
      }));
      if (raw?.date !== getJstDate() || !raw.venues || scores?.date !== raw.date ||
          !Number.isFinite(Date.parse(raw.fetched_at)) || scores.fetched_at !== raw.fetched_at ||
          !(Date.parse(scores.generated_at) >= Date.parse(raw.fetched_at)) ||
          !scores.races?.length || !scores.races.every(r => Array.isArray(r.ids) && Array.isArray(r.win) && Array.isArray(r.top))) continue;
      return { raw, scores, version: source === base ? version : null };
    } catch { /* A partial refresh must never replace the displayed pair. */ }
  }
  return null;
}

function refreshLabel(day) {
  const panel = document.getElementById("today-freshness");
  const clock = ts => new Date(ts).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Tokyo" });
  const race = ACTIVE_RACE?.date === day?.date ? ACTIVE_RACE?.race : null;
  const notes = [];
  if (day?.date === OFFICIAL_TODAY_RAW?.date && OFFICIAL_TODAY_RAW?.fetched_at) {
    notes.push("番組表取得 " + clock(OFFICIAL_TODAY_RAW.fetched_at));
  }
  if (day?.published) notes.push("速報配信 " + clock(day.published));
  if (race && day?.source === "openapi") {
    notes.push(race.finished ? "結果あり" : "展示 " + (race.preview?.exhCount || 0) + "/6艇");
  }
  const warning = liveStatus(day, race, lastCheck);
  if (warning) notes.push(warning);
  document.getElementById("boat-api-fallback").hidden = day?.source !== "official";
  if (boardWarning && day?.date === getJstDate()) notes.push(boardWarning);
  if (lastCheck) notes.push(clock(lastCheck) + " 確認（日本時間）");
  panel.textContent = notes.join(" ｜ ");
  return warning;
}

async function fetchAndRenderRaceDay(dateIso, { forceRefresh = false, autoSelect = true,
  keepCurrentSelection = false, background = false } = {}) {
  const message = document.getElementById("today-race-status");
  const btns = ["today-refresh-btn", "header-refresh-btn"].map(id => document.getElementById(id));
  const request = ++raceDayRequest;
  loadingDay = true;
  btns.forEach(b => { b.disabled = !background; b.classList.toggle("is-loading", !background); });
  if (!background) message.textContent = dateIso + " の出走表・速報を確認中…";
  try {
    const cached = RACE_DAY_CACHE.get(dateIso);
    const today = dateIso === getJstDate();
    if (today) refreshBoatOdds({ force: forceRefresh, silent: true });
    const needsBoard = today && (OFFICIAL_TODAY_RAW?.date !== dateIso || (forceRefresh && !background) || !boardStamp);
    const pair = needsBoard ? await loadProgramPair() : null;
    if (request !== raceDayRequest) return;
    if (needsBoard) {
      const before = Date.parse(OFFICIAL_TODAY_RAW?.fetched_at) || 0;
      if (pair?.raw && Date.parse(pair.raw.fetched_at) >= before && Date.parse(pair.scores.generated_at) >= boardStamp) {
        OFFICIAL_TODAY_RAW = pair.raw;
        boardVersion = pair.version;
        boardStamp = Date.parse(pair.scores.generated_at);
        boardWarning = pair.version ? "" : "番組表は予備配信";
        programBoard.setProgram(pair.raw, pair.scores);
      } else if (!pair?.unchanged) {
        boardWarning = "番組表の最新版未確認";
      } else boardWarning = "";
    }
    const incoming = !forceRefresh && !today && cached ? cached :
      await loadRaceDay(dateIso, { officialToday: OFFICIAL_TODAY_RAW, forceRefresh, previous: cached });
    if (request !== raceDayRequest) return;
    // Leave an editor in place when a request that began earlier finally returns.
    if (background && (document.hidden || appState.view !== "race" || editingRace())) return;
    const day = reconcileDay(cached, incoming);
    lastCheck = Date.now();
    const sameDate = keepCurrentSelection && ACTIVE_RACE?.date === dateIso;
    const selected = sameDate && day?.venues[ACTIVE_RACE.jcd]?.find(r => r.rno === ACTIVE_RACE.race.rno);
    const selectedChanged = selected && JSON.stringify(ACTIVE_RACE.race) !== JSON.stringify(selected);
    const unchanged = cached && day && cached.source === day.source &&
      (cached.venues === day.venues || JSON.stringify(cached.venues) === JSON.stringify(day.venues));
    if (day) {
      RACE_DAY_CACHE.delete(day.date);
      RACE_DAY_CACHE.set(day.date, day);
      if (RACE_DAY_CACHE.size > RACE_DAY_CACHE_MAX) RACE_DAY_CACHE.delete(RACE_DAY_CACHE.keys().next().value);
    }
    if (unchanged && TODAY?.date === dateIso) {
      TODAY = day;
      if (lastBoatSim && pair?.raw && appState.view === "race") renderBoatTicketGrids(lastBoatSim, { exacta: false });
      if (!background) {
        message.textContent = sameDate ? stadiumById.get(ACTIVE_RACE.jcd)?.name + " " + ACTIVE_RACE.race.rno + "R を表示中" : "選択内容を保持しています";
        if (appState.view === "race" && sameDate) ensureActiveRaceEnv(true);
      }
    } else {
      const target = urlRaceTarget;
      urlRaceTarget = null;
      renderRaceDay(day, {
        preferredJcd: sameDate ? ACTIVE_RACE.jcd : (target?.jcd || null),
        preferredRno: sameDate ? ACTIVE_RACE.race.rno : (target?.rno ?? null),
        autoSelect: autoSelect && (!userEditedRaceSlots || sameDate),
        preserveExh: sameDate, forceEnvRefresh: forceRefresh && !background,
      });
    }
    const warning = refreshLabel(day);
    if (forceRefresh && !background) {
      const info = !day || day.failure || day.source === "official" ? warning :
        selectedChanged ? "選択レースの速報を反映" : sameDate ? "選択レースに変更なし" :
        unchanged ? "速報に変更なし" : "レース情報を取得";
      showToast([info, warning !== info && warning, today && boardWarning].filter(Boolean).join(" ／ "));
    }
  } catch (err) {
    if (request !== raceDayRequest) return;
    console.warn("Race refresh failed", err);
    message.textContent = "速報の確認に失敗しました。時間をおいて再取得します。";
    if (!background) showToast("速報の確認に失敗しました");
  } finally {
    if (request === raceDayRequest) {
      loadingDay = false;
      btns.forEach(b => { b.disabled = false; b.classList.remove("is-loading"); });
    }
  }
}

function editingRace() {
  return document.activeElement?.matches("#view-race input, #view-race select, #view-race textarea");
}

function initRaceDaySelector() {
  const dateInput = document.getElementById("today-date");
  const refreshBtn = document.getElementById("today-refresh-btn");
  const headerRefreshBtn = document.getElementById("header-refresh-btn");
  const clearExhBtn = document.getElementById("clear-exh-btn");
  const applyApiExhBtn = document.getElementById("apply-api-exh-btn");
  const applyApiCourseBtn = document.getElementById("apply-api-course-btn");

  const todayIso = getJstDate();
  dateInput.value = urlRaceTarget?.date || todayIso;
  followingToday = dateInput.value === todayIso;
  dateInput.onchange = () => {
    if (!dateInput.value) return;
    followingToday = dateInput.value === getJstDate();
    userEditedRaceSlots = false;
    fetchAndRenderRaceDay(dateInput.value, { forceRefresh: false, autoSelect: true, keepCurrentSelection: false });
  };
  const triggerRefresh = () => {
    const target = followingToday ? getJstDate() : dateInput.value || getJstDate();
    dateInput.value = target;
    fetchAndRenderRaceDay(target, { forceRefresh: true, autoSelect: true, keepCurrentSelection: true });
  };
  refreshBtn.onclick = triggerRefresh;
  if (headerRefreshBtn) headerRefreshBtn.onclick = triggerRefresh;
  const check = (resume = false) => {
    if (document.hidden || appState.view !== "race" || editingRace()) return;
    if (followingToday && dateInput.value !== getJstDate()) {
      dateInput.value = getJstDate();
      userEditedRaceSlots = false;
      fetchAndRenderRaceDay(dateInput.value, { forceRefresh: true });
      return;
    }
    if (loadingDay || document.hidden || appState.view !== "race" || editingRace() ||
        dateInput.value !== getJstDate() || Date.now() - lastCheck < (resume ? 30000 : 180000)) return;
    fetchAndRenderRaceDay(dateInput.value, { forceRefresh: true, keepCurrentSelection: true, background: true });
  };
  setInterval(check, 60000);
  const resume = () => { check(true); resumeBoatOdds(); };
  document.addEventListener("visibilitychange", () => { if (document.hidden) clearBoatOddsPoll(); else resume(); });
  window.addEventListener("pageshow", e => { if (e.persisted) resume(); });
  window.addEventListener("online", resume);
  clearExhBtn.onclick = () => {
    appState.raceSlots.forEach(s => { s.exh = null; s.exhSource = null; s.exhCleared = true; });
    renderRaceSlots();
    renderQuickExhibitionPanel();
    renderRaceSimulation();
    showToast("展示タイムをクリアしました");
  };
  applyApiExhBtn.onclick = () => {
    if (!ACTIVE_RACE?.race?.boats) return;
    enablePreviewIfDisabled();
    const byFrame = new Map(ACTIVE_RACE.race.boats.map(b => [b.frame, b]));
    appState.raceSlots.forEach((slot, i) => {
      const b = byFrame.get(i + 1);
      if (b?.previewExh != null) {
        slot.exh = b.previewExh;
        slot.exhSource = "api";
        slot.exhCleared = false;
      }
    });
    renderRaceSlots();
    renderQuickExhibitionPanel();
    renderRaceSimulation();
    showToast("API取得済みの展示タイムを反映しました（手入力で修正可）");
  };
  applyApiCourseBtn.onclick = () => {
    const courses = ACTIVE_RACE?.race?.preview?.previewCourses;
    if (!courses || courses.length !== 6 || new Set(courses).size !== 6) return;
    enablePreviewIfDisabled();
    courses.forEach((course, i) => {
      appState.raceSlots[i].manualCourse = false;
      appState.raceSlots[i].apiCourse = true;
      appState.raceSlots[i].previewCourse = course;
    });
    renderRaceSlots();
    renderRaceSimulation();
    showToast("スタート展示の進入コースを反映しました");
  };
}

function initScreenshot() {
  const picker = document.getElementById("race-screenshot");
  const label = document.getElementById("race-screenshot-label");
  const status = document.getElementById("race-screenshot-status");
  const review = document.getElementById("ocr-review");
  const reviewFields = document.getElementById("ocr-review-fields");

  function apply(entries) {
    const ids = entries.map(r => r.reg);
    const exact = TODAY ? Object.entries(TODAY.venues).flatMap(([jcd, races]) => races
      .filter(race => race.boats.every((boat, i) => boat.reg === ids[i]))
      .map(race => [jcd, race])) : [];
    if (exact.length === 1) {
      const [jcd, race] = exact[0];
      const select = document.getElementById("today-venue");
      if ([...select.options].some(o => o.value === jcd)) {
        renderRaceDay(TODAY, { preferredJcd: jcd, preferredRno: race.rno, autoSelect: false });
        document.querySelectorAll("#today-race-buttons button").forEach(b => {
          b.setAttribute("aria-pressed", String(Number(b.dataset.rno) === race.rno));
        });
      }
      selectOfficialRace(jcd, race, TODAY.date, { ocrEntries: entries });
      status.textContent = "6艇を反映しました。開催場・レースと自動照合しました。";
    } else {
      userEditedRaceSlots = true;
      appState.raceSlots = entries.map(({ reg, grade, motor: motorStats, hull: hullStats }) => {
        const racer = racerById.get(reg);
        const [motorNo, motor, motorTop3] = motorStats ?? [null, null, null];
        const [hullNo, hullRate, hullTop3] = hullStats ?? [null, null, null];
        return { reg, name: racer?.name ?? `登録番号 ${reg}`, grade: grade || racer?.grade || "—",
          motorNo, motor, motorTop3, hullNo, hullRate, hullTop3, exh: null };
      });
      appState.raceTitle = "";
      EV_ODDS.clear();
      document.getElementById("today-race-status").textContent = "スクショから読み取った6艇を表示中";
      for (const id of ["race-wind-speed", "race-wave-height", "race-grade"]) document.getElementById(id).value = "";
      clearActiveRaceSelection();
      renderRaceSlots();
      renderRaceSimulation();
      const motors = entries.filter(entry => entry.motor).length;
      const hulls = entries.filter(entry => entry.hull).length;
      const equipment = motors || hulls ? `モーター${motors}/6艇・ボート${hulls}/6艇の機材情報を読み取りました。` : "";
      status.textContent = `6艇を反映しました。${equipment}予測に使う競艇場を確認し、展示タイムを入力してください。`;
    }
    review.hidden = true;
  }

  async function read(file) {
    if (!file || picker.disabled) return;
    picker.disabled = true;
    review.hidden = true;
    status.textContent = "画像を端末内で読み取り中…";
    try {
      if (partialRoster) {
        const ok = await ensureFullRoster?.();
        if (!ok) {
          status.textContent = "全選手の特徴量データを取得できないため、OCR結果からの予測を停止しました。";
          return;
        }
      }
      const known = new Set(racerById.keys());
      const { recognizeScreenshot } = await import("./screenshot-ocr.mjs?v=20261223-2");
      const { entries, observed } = await recognizeScreenshot(file, known, value => {
        if (value > 0) status.textContent = `画像を端末内で読み取り中… ${value}%`;
      });
      if (entries) {
        apply(entries);
      } else {
        status.textContent = observed.length
          ? `枠順を確定できませんでした。読み取れた候補 ${observed.join("、")}`
          : "登録番号を読み取れませんでした。出走表が見える画像を選ぶか、登録番号を入力してください。";
        reviewFields.replaceChildren(...Array.from({ length: 6 }, (_, i) => {
          const field = document.createElement("label");
          const input = document.createElement("input");
          input.type = "text";
          input.inputMode = "numeric";
          input.pattern = "[2-6][0-9]{3}";
          input.maxLength = 4;
          input.required = true;
          field.append(`${i + 1}枠 `, input);
          return field;
        }));
        review.hidden = false;
      }
    } catch (error) {
      status.textContent = `画像を読み取れませんでした。出走表のPNGまたはJPEGで再試行できます。`;
      console.error("Screenshot OCR failed", error);
    } finally {
      picker.disabled = false;
      picker.value = "";
    }
  }

  picker.onchange = () => read(picker.files[0]);
  document.getElementById("ocr-panel").addEventListener("paste", event => {
    const file = [...event.clipboardData.files].find(item => item.type.startsWith("image/"));
    if (file) {
      event.preventDefault();
      read(file);
    }
  });
  label.addEventListener("keydown", event => {
    if (["Enter", " "].includes(event.key)) {
      event.preventDefault();
      picker.click();
    }
  });
  review.onsubmit = event => {
    event.preventDefault();
    const ids = [...reviewFields.querySelectorAll("input")].map(input => Number(input.value));
    if (new Set(ids).size !== 6) {
      status.textContent = "枠ごとに異なる登録番号を入力してください。";
      return;
    }
    apply(ids.map(reg => ({ reg })));
  };
}

async function applyPasteText() {
  const raw = document.getElementById("race-paste-area").value.trim();
  if (!raw) return;
  if (partialRoster) {
    const ok = await ensureFullRoster?.();
    if (!ok) return;
  }
  const lines = raw.split(/\r?\n/).map(l => l.trim()).filter(Boolean).slice(0, 6);
  let matched = 0;
  lines.forEach((line, idx) => {
    const tokens = line.split(/[\s,、\t]+/).filter(Boolean);
    let foundReg = null, foundMotor = null, foundExh = null;
    for (const tk of tokens) {
      if (!foundReg && /^\d{4}$/.test(tk) && racerById.has(Number(tk))) {
        foundReg = Number(tk);
      } else if (/^\d\.\d{2}$/.test(tk) && parseFloat(tk) >= 6.0 && parseFloat(tk) <= 7.8) {
        foundExh = parseFloat(tk);
      } else if (/^\d{1,2}(\.\d+)?%?$/.test(tk) && parseFloat(tk) >= 5 && parseFloat(tk) <= 95 && !/^[1-6]$/.test(tk)) {
        foundMotor = parseFloat(tk);
      } else if (!foundReg && tk.length >= 2 && !/^\d+$/.test(tk)) {
        const nq = normSearch(tk);
        const hit = getSearchIndex().find(x => x.nName === nq || x.nName.includes(nq));
        if (hit) foundReg = hit.reg;
      }
    }
    if (foundReg) {
      appState.raceSlots[idx] = { reg: foundReg, motor: foundMotor, exh: foundExh };
      matched++;
    }
  });
  userEditedRaceSlots = true;
  appState.raceTitle = "";
  EV_ODDS.clear();
  clearActiveRaceSelection();
  renderRaceSlots();
  renderRaceSimulation();
  showToast(`${matched}艇分の出走表データを反映しました`);
}

/* ---------- View 3: 24-Stadium Heatmap ---------- */
function renderHeatmap() {
  const metric = document.getElementById("hm-metric").value;
  const area = document.getElementById("hm-area").value;
  const sort = document.getElementById("hm-sort").value;

  let list = DATA.stadiums.filter(s => area === "all" || s.area === area);
  if (sort === "c1_desc") list.sort((a, b) => b.an_w[0] - a.an_w[0]);
  else if (sort === "c1_asc") list.sort((a, b) => a.an_w[0] - b.an_w[0]);
  else if (sort === "manshu_desc") list.sort((a, b) => b.manshu - a.manshu);
  else list.sort((a, b) => a.jcd.localeCompare(b.jcd));

  const isSeas = metric === "seas";
  const headers = isSeas ? ["春1C", "夏1C", "秋1C", "冬1C", "季節差"] : ["1C", "2C", "3C", "4C", "5C", "6C"];
  const mins = isSeas ? [40, 40, 40, 40, 1] : (metric === "an_3" ? [73, 54, 52, 44, 33, 15] : (metric === "an_2" ? [61, 34, 32, 23, 15, 4] : [42, 9.5, 10, 7, 3.5, 0.8]));
  const maxs = isSeas ? [66, 66, 66, 66, 11] : (metric === "an_3" ? [88, 63, 58, 51, 43, 28] : (metric === "an_2" ? [81, 42, 39, 31, 24, 11] : [65, 20, 18, 15, 9, 4.3]));

  const cellStyle = (v, i) => {
    const t = Math.max(0, Math.min(1, (v - mins[i]) / Math.max(0.1, maxs[i] - mins[i])));
    return `background: hsla(194, 80%, 38%, ${(0.05 + t * 0.28).toFixed(2)});`;
  };

  const rows = list.map(s => {
    const vals = isSeas
      ? [s.seas.spring[0], s.seas.summer[0], s.seas.autumn[0], s.seas.winter[0], +(Math.max(s.seas.spring[0], s.seas.summer[0], s.seas.autumn[0], s.seas.winter[0]) - Math.min(s.seas.spring[0], s.seas.summer[0], s.seas.autumn[0], s.seas.winter[0])).toFixed(1)]
      : s[metric];
    const tds = vals.map((v, i) =>
      `<td class="r num" style="${cellStyle(v, i)}font-weight:700;">${v.toFixed(1)}${isSeas && i === 4 ? "pt" : "%"}</td>`
    ).join("");
    return `
      <tr class="clickable" data-hm-jcd="${escapeHTML(s.jcd)}">
        <td><strong class="mono" style="color:var(--ink-3);margin-right:6px;">${escapeHTML(s.jcd)}</strong><strong>${escapeHTML(s.name)}</strong></td>
        <td style="color:var(--ink-2);">${escapeHTML(s.area)}・${escapeHTML(s.water)}</td>
        ${tds}
        <td class="r num">${s.manshu.toFixed(1)}%</td>
        <td class="r num">${s.avg3t.toLocaleString()}円</td>
      </tr>`;
  }).join("");

  document.getElementById("hm-table-wrap").innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>競艇場</th><th>地区・水質</th>
          ${headers.map(h => `<th class="r">${h}</th>`).join("")}
          <th class="r">万舟率</th><th class="r">平均3連単</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>`;

  document.querySelectorAll("[data-hm-jcd]").forEach(tr => {
    bindRowActivation(tr, () => {
      selectMainStadium(tr.dataset.hmJcd);
      switchView("predict");
      showToast(`${stadiumById.get(tr.dataset.hmJcd).name}を勝率予測にセットしました`);
    });
  });
}

/* ---------- View 4: Analytics, Rankings & Validation ---------- */
function renderRankings() {
  const key = document.getElementById("rank-select").value;
  const list = (DATA.rankings[key] || []).map(x => ({ ...x, name: tidyName(x.name) }));
  let head = "", body = "";

  if (key === "overall" || key === "women") {
    head = `<tr><th>順位</th><th>選手</th><th>支部</th><th class="r">勝率</th><th class="r">1着率</th><th class="r">3連対率</th><th class="r">平均ST</th><th class="r">出走</th></tr>`;
    body = list.map((x, i) => `
      <tr class="clickable" data-rk-reg="${x.reg_no}">
        <td class="mono">${i + 1}</td>
        <td><strong>${escapeHTML(x.name)}</strong> <span class="grade-tag g-${escapeHTML(x.grade)}">${escapeHTML(x.grade)}</span></td>
        <td>${escapeHTML(x.branch)}</td>
        <td class="r num"><strong>${x.win_rate.toFixed(2)}</strong></td>
        <td class="r num">${x.win_pct.toFixed(1)}%</td>
        <td class="r num">${x.top3_pct.toFixed(1)}%</td>
        <td class="r num">${x.avg_st.toFixed(3)}</td>
        <td class="r num">${x.starts}</td>
      </tr>`).join("");
  } else if (key.startsWith("c")) {
    const crs = Number(key.slice(1));
    head = `<tr><th>順位</th><th>選手</th><th>支部</th><th class="r">${crs}C 1着率</th><th class="r">2連対率</th><th class="r">3連対率</th><th class="r">進入数</th><th class="r">平均ST</th></tr>`;
    body = list.map((x, i) => `
      <tr class="clickable" data-rk-reg="${x.reg_no}" data-rk-crs="${crs}">
        <td class="mono">${i + 1}</td>
        <td><strong>${escapeHTML(x.name)}</strong> <span class="grade-tag g-${escapeHTML(x.grade)}">${escapeHTML(x.grade)}</span></td>
        <td>${escapeHTML(x.branch)}</td>
        <td class="r num"><strong style="color:var(--teal);">${x.win_pct.toFixed(1)}%</strong></td>
        <td class="r num">${x.top2_pct.toFixed(1)}%</td>
        <td class="r num">${x.top3_pct.toFixed(1)}%</td>
        <td class="r num">${x.entries}</td>
        <td class="r num">${x.avg_st.toFixed(3)}</td>
      </tr>`).join("");
  } else if (key === "nigashi_high" || key === "nigashi_low") {
    head = `<tr><th>順位</th><th>選手</th><th>支部</th><th class="r">2C逃がし率</th><th class="r">2C差し率</th><th class="r">2C捲り率</th><th class="r">2C走数</th></tr>`;
    body = list.map((x, i) => `
      <tr class="clickable" data-rk-reg="${x.reg_no}" data-rk-crs="2">
        <td class="mono">${i + 1}</td>
        <td><strong>${escapeHTML(x.name)}</strong> <span class="grade-tag g-${escapeHTML(x.grade)}">${escapeHTML(x.grade)}</span></td>
        <td>${escapeHTML(x.branch)}</td>
        <td class="r num"><strong>${x.nigashi_pct.toFixed(1)}%</strong></td>
        <td class="r num">${x.sashi_pct.toFixed(1)}%</td>
        <td class="r num">${x.makuri_pct.toFixed(1)}%</td>
        <td class="r num">${x.c2_n}</td>
      </tr>`).join("");
  } else if (key === "maezuke") {
    head = `<tr><th>順位</th><th>選手</th><th>支部</th><th class="r">4〜6枠 前付け率</th><th class="r">4〜6枠出走数</th></tr>`;
    body = list.map((x, i) => `
      <tr class="clickable" data-rk-reg="${x.reg_no}" data-rk-crs="1">
        <td class="mono">${i + 1}</td>
        <td><strong>${escapeHTML(x.name)}</strong> <span class="grade-tag g-${escapeHTML(x.grade)}">${escapeHTML(x.grade)}</span></td>
        <td>${escapeHTML(x.branch)}</td>
        <td class="r num"><strong style="color:var(--teal);">${x.maezuke_pct.toFixed(1)}%</strong></td>
        <td class="r num">${x.outer_n}</td>
      </tr>`).join("");
  } else if (key === "local_kings") {
    head = `<tr><th>順位</th><th>選手</th><th>得意場</th><th class="r">当地実測1着</th><th class="r">期待勝率</th><th class="r">超過幅</th><th class="r">3連対率</th><th class="r">走数</th></tr>`;
    body = list.map((x, i) => {
      const stObj = DATA.stadiums.find(s => s.name === x.stadium);
      return `
        <tr class="clickable" data-rk-reg="${x.reg_no}" data-rk-jcd="${stObj ? escapeHTML(stObj.jcd) : ""}">
          <td class="mono">${i + 1}</td>
          <td><strong>${escapeHTML(x.name)}</strong> <span class="grade-tag g-${escapeHTML(x.grade)}">${escapeHTML(x.grade)}</span></td>
          <td><strong>${escapeHTML(x.stadium)}</strong></td>
          <td class="r num">${x.obs_win_pct.toFixed(1)}%</td>
          <td class="r num" style="color:var(--ink-3);">${x.exp_win_pct.toFixed(1)}%</td>
          <td class="r num is-up"><strong>+${x.diff_pt.toFixed(1)}pt</strong></td>
          <td class="r num">${x.top3_pct.toFixed(1)}%</td>
          <td class="r num">${x.n}</td>
        </tr>`;
    }).join("");
  }

  document.getElementById("rank-table-wrap").innerHTML = `<table class="data-table"><thead>${head}</thead><tbody>${body}</tbody></table>`;
  document.querySelectorAll("#rank-table-wrap [data-rk-reg]").forEach(tr => {
    bindRowActivation(tr, async () => {
      const rid = Number(tr.dataset.rkReg);
      if (partialRoster && !racerById.has(rid)) {
        const ok = await ensureFullRoster?.();
        if (!ok || !racerById.has(rid)) return;
      }
      if (!racerById.has(rid)) return;
      if (tr.dataset.rkCrs) appState.course = Number(tr.dataset.rkCrs);
      if (tr.dataset.rkJcd) selectMainStadium(tr.dataset.rkJcd);
      renderCourseButtons();
      selectMainRacer(rid);
      switchView("predict");
      showToast(`${racerById.get(rid).name}を勝率予測にセットしました`);
    });
  });
}

function refreshDataLabels() {
  const { active_racers, races, from, to } = DATA.meta;
  document.getElementById("active-racer-count").textContent = active_racers.toLocaleString("ja-JP");
  document.getElementById("history-race-count").textContent = races.toLocaleString("ja-JP") + "R";
  document.getElementById("history-range").textContent = `${from}〜${to}`;
  const win = EVALUATION?.models.exhibition.win;
  document.getElementById("eval-summary").textContent = win ?
    `未来60日 AUC ${win.auc.toFixed(4)} / ECE ${(win.ece * 100).toFixed(2)}%` :
    DATA.meta.model_as_of ? "未来60日検証" : `既存モデル AUC ${DATA.eval.win.mod.auc.toFixed(4)}`;
}

function renderEvaluation() {
  if (!EVALUATION) return;
  const { test, train_races, test_races, models } = EVALUATION;
  const calibration = EVALUATION.pre_rank_calibration;
  const calibrated = calibration?.published_on === MODEL?.pre_rank_calibrated_on && calibration?.holdout;
  const ver = EVALUATION.model_version ?? MODEL?.version ?? 3;
  const evalHeading = document.getElementById("eval-heading");
  if (evalHeading) {
    evalHeading.textContent = `ゼロリーク未来検証（未来60日 / ${test_races.toLocaleString()}R）`;
  }
  const targets = [["win", "1着"], ["top2", "2連対"], ["top3", "3連対"]];
  const preLabel = ver >= 6 ? `v6 出走表（75特徴・潮位/級別＋Depth-4残差GBDT${calibrated ? "・着順補正前" : ""}）`
    : (ver >= 5 ? "v5 出走表（66特徴・CondLogit＋残差GBDT）"
      : (ver >= 4 ? "v4 出走表（51特徴・条件付きロジット）" : "＋ボート"));
  const liveLabel = ver >= 6 ? "v6 直前モード（108特徴・展示進入連動＋Depth-4残差GBDT）"
    : (ver >= 5 ? "v5 直前モード（93特徴・直前情報＋残差GBDT）"
      : (ver >= 4 ? "v4 直前モード（＋展示58特徴）" : "＋展示タイム"));
  const labels = [
    ["baseline", "コースのみ"], ["racer_venue_course", "選手×場×コース"],
    ["motor", "＋モーター"],
    ["equipment", preLabel],
    ["exhibition", liveLabel],
    ["motor_absolute_only", "モーター絶対値のみ"], ["motor_relative_only", "モーター相対値のみ"],
  ];
  const percent = p => `${(100 * p).toFixed(2)}%`;
  const rows = targets.flatMap(([target, name]) => labels.map(([key, label]) => {
    const m = models[key][target];
    return `<tr><th scope="row">${name}</th><td>${label}</td><td>${m.log_loss.toFixed(5)}</td>
      <td>${m.brier.toFixed(5)}</td><td>${m.auc.toFixed(5)}</td><td>${percent(m.ece)}</td>
      <td>${percent(m.top1_hit)}</td><td>${percent(m.top2_contains_winner)}</td><td>${percent(m.ordered_top2_hit)}</td></tr>`;
  }));
  document.getElementById("eval-table-wrap").innerHTML = `<table class="data-table">
    <thead><tr><th>対象</th><th>モデル</th><th>LogLoss</th><th>Brier</th><th>AUC</th><th>ECE</th>
    <th>1位的中</th><th>上位2艇内</th><th>1・2着順序的中</th></tr></thead>
    <tbody class="num">${rows.join("")}</tbody></table>`;
  const ranking = EVALUATION.ranking;
  const formatRank = (label, stats) =>
    `${label} LogLoss ${stats.log_loss.toFixed(4)}・TOP15 平均予測 ${percent(stats.top15_mass)} / 実測 ${percent(stats.top15_hit)}`;
  const rankLabel = ver >= 6
    ? (ranking?.active === "direct" ? `v${ver} 全6×6スジ着順モデル` : `v${ver} 補正Harville`)
    : (ver >= 4
      ? (ranking?.active === "direct" ? `v${ver} 条件付き着順モデル` : `v${ver} 補正Harville`)
      : (ranking?.active === "direct" ? "条件付きモデル" : "補正Harville"));
  const detail = ranking ? `
3連単（${rankLabel}） · ` +
    [formatRank(calibrated ? "出走表・補正前" : "出走表", ranking.deployed.equipment),
      formatRank(calibrated ? "展示反映・補正前" : "展示反映", ranking.deployed.exhibition)].join(" · ") : "";
  const rankCalibration = calibrated ? ` · 出走表の着順補正 ${calibration.holdout.dates.join("〜")} ` +
    `${calibration.holdout.after.n.toLocaleString()}R：3連単LogLoss ` +
    `${calibration.holdout.before.log_loss.toFixed(5)} → ${calibration.holdout.after.log_loss.toFixed(5)}、` +
    `TOP15的中率 ${percent(calibration.holdout.before.top15_hit)} → ${percent(calibration.holdout.after.top15_hit)}（差は統計的に未確定）` : "";
  document.getElementById("eval-footnote").textContent =
    `未来60日 ${test[0]}〜${test[1]} · 学習 ${train_races.toLocaleString()}R / テスト ${test_races.toLocaleString()}R${detail}${rankCalibration}`;
  renderRefinementCheck();
}

/** What daily form and the long-run forecast changed on races after the ones that they were fitted on. */
function renderRefinementCheck() {
  const panel = document.getElementById("refine-eval");
  const check = REFINEMENT?.check;
  panel.hidden = !check;
  if (!check) return;
  const percent = p => `${(100 * p).toFixed(1)}%`;
  const columns = [["log_loss", "3連単LogLoss", v => v.toFixed(3)], ["top15", "TOP15的中", percent],
    ["top10", "TOP10的中", percent], ["winner", "1着的中", percent]];
  const row = (label, { before, after }) => `<tr><th scope="row">${label}</th>${columns.map(([key, , show]) =>
    `<td class="r">${show(before[key])} → <strong>${show(after[key])}</strong></td>`).join("")}</tr>`;
  const { first, last, races } = check.pre;
  panel.innerHTML = `<h3>調子補正と長期データの効果（v6だけ → 公開中の予想）</h3><table class="data-table num">
    <thead><tr><th>対象</th>${columns.map(([, name]) => `<th class="r">${name}</th>`).join("")}</tr></thead>
    <tbody>${row("出走表", check.pre)}${row("展示後", check.live)}</tbody></table>
    <p class="section-sub">${first}〜${last} の${races.toLocaleString()}R。この期間より前のレースだけで学習し、係数を決めて確かめました。</p>`;
}

function renderVenueDrift() {
  const panel = document.getElementById("venue-drift-card");
  const drift = EVAL_HISTORY?.venue_drift ?? EVALUATION?.venue_drift;
  if (!panel || !drift?.venues) return;
  const fixed = (value, digits) => Number.isFinite(value) ? value.toFixed(digits) : "—";
  const pct = value => Number.isFinite(value) ? `${fixed(100 * value, 1)}%` : "—";
  const rows = Object.entries(drift.venues).map(([jcd, v]) => {
    const name = stadiumById.get(jcd)?.name ?? jcd;
    return `<tr><td><strong>${escapeHTML(name)}</strong></td><td class="r">${v.n}</td><td class="r">${v.n_c1}</td>
      <td class="r">${pct(v.c1_actual)}</td><td class="r">${pct(v.c1_predicted)}</td><td class="r">${fixed(v.c1_z, 2)}</td>
      <td class="r">${fixed(v.trifecta_ll, 3)}</td><td>${v.alert ? "ドリフト警戒" : "—"}</td></tr>`;
  }).join("");
  panel.innerHTML = `
    <div class="section-heading">
      <h2>開催場別ドリフト診断</h2>
      <span class="section-sub">${EVAL_HISTORY?.venue_drift ? "最新の候補" : "稼働モデル"}の評価 ${escapeHTML(drift.start)}〜${escapeHTML(drift.end)}。1Cは予測進入と確定進入が一致したレースで集計。</span>
    </div>
    <div class="table-wrap" role="region" aria-label="開催場別ドリフト診断" tabindex="0">
      <table class="data-table">
        <thead><tr><th>場</th><th class="r">件数</th><th class="r">1C一致</th><th class="r">1C実測</th><th class="r">1C予測</th><th class="r">z値</th><th class="r">3連単LogLoss</th><th>状態</th></tr></thead>
        <tbody class="num">${rows}</tbody>
      </table>
    </div>`;
  panel.hidden = false;
}

function renderAutoLoopDashboard() {
  renderVenueDrift();
  const card = document.getElementById("eval-history-card");
  if (!card) return;
  const hist = EVAL_HISTORY;
  const daily = hist?.daily;
  if (!hist || !Array.isArray(daily) || !daily.length) {
    card.hidden = true;
    return;
  }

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
  const r7 = hist.rolling7 || {};
  const engName = name => ({
    hybrid_d4_ens2: "CondLogit＋2シード残差GBDT(d4)",
    hybrid_d4: "CondLogit＋残差GBDT(d4)",
    hybrid_d3: "CondLogit＋残差GBDT(d3)",
    hybrid_d3_reg: "CondLogit＋強正則化GBDT(d3)",
  }[name] || "CondLogit線形");
  const preTrees = MODEL?.pre_gbdt?.trees?.length ?? 0;
  const liveTrees = MODEL?.live_gbdt?.trees?.length ?? 0;
  const challenger = hist.challenger?.pre;
  const challengerMetrics = challenger?.candidates?.[challenger.selected];
  const contender = Number.isFinite(challengerMetrics?.val_race_ce)
    ? " ／ 選定時の単勝LogLoss " + challengerMetrics.val_race_ce.toFixed(4) : "";

  // Build 7-day rolling curves for live_top1 and live_t15
  const series = daily.map((row, idx) => {
    const win = daily.slice(Math.max(0, idx - 6), idx + 1);
    const mean = key => win.reduce((s, x) => s + (x[key] ?? 0), 0) / win.length;
    return {
      date: row.date,
      top1: mean("live_top1") * 100,
      t15: mean("live_t15") * 100,
      rawTop1: (row.live_top1 ?? 0) * 100,
      rawT15: (row.live_t15 ?? 0) * 100,
    };
  });

  const W = 720, H = 190, PL = 42, PR = 14, PT = 14, PB = 26;
  const plotW = W - PL - PR;
  const plotH = H - PT - PB;
  const yMin = 42, yMax = 76;
  const sx = i => PL + (series.length <= 1 ? plotW / 2 : (i / (series.length - 1)) * plotW);
  const sy = v => PT + plotH * (1 - Math.max(0, Math.min(1, (v - yMin) / (yMax - yMin))));
  const pathOf = key => series.map((d, i) => `${i === 0 ? "M" : "L"}${sx(i).toFixed(1)},${sy(d[key]).toFixed(1)}`).join(" ");

  const gridLines = [45, 55, 65, 75].map(v => `
    <line x1="${PL}" y1="${sy(v).toFixed(1)}" x2="${W - PR}" y2="${sy(v).toFixed(1)}" stroke="currentColor" stroke-opacity="0.12" stroke-dasharray="3 3" />
    <text x="${PL - 6}" y="${(sy(v) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="currentColor" opacity="0.65">${v}%</text>
  `).join("");

  const labelIdx = [...new Set([0, Math.floor(series.length / 2), series.length - 1])];
  const xLabels = labelIdx.map(i => `
    <text x="${sx(i).toFixed(1)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : (i === series.length - 1 ? "end" : "middle")}" font-size="10" fill="currentColor" opacity="0.65">${series[i].date.slice(5)}</text>
  `).join("");

  const recentRows = daily.slice(-10).reverse().map(d => `
    <tr>
      <td class="mono">${escapeHTML(d.date)}</td>
      <td class="r">${d.races}R</td>
      <td class="r"><strong>${(d.live_top1 * 100).toFixed(1)}%</strong> <span class="c-row-sub">(${(d.pre_top1 * 100).toFixed(1)}%)</span></td>
      <td class="r"><strong>${(d.live_t15 * 100).toFixed(1)}%</strong></td>
      <td class="r">${d.live_auc.toFixed(4)}</td>
      <td class="r">${d.live_3t_ll.toFixed(3)}</td>
    </tr>`).join("");

  card.innerHTML = `
    <div class="section-heading">
      <div>
        <h2>自動データ収集・日次精度推移 ＆ 自己改善モニター</h2>
        <div class="section-sub">毎日GitHub Actionsで無料公開データを自動蓄積・Champion/Challenger検証ゲートで劣化防止しながら自動更新</div>
      </div>
      <span class="alert-pill ${promo.promoted !== false ? "is-up" : "is-warn"}">v${hist.model_version ?? 5} · ${status}</span>
    </div>
    <p class="section-sub" role="status">最新 Challenger 検証結果　${escapeHTML(decision + count + contender)}</p>
    <div class="autoloop-kpi-grid num">
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">蓄積レース資産（自動収集）</span>
        <span class="autoloop-kpi-val">${(assets.k_races ?? 0).toLocaleString()}R</span>
        <span class="autoloop-kpi-sub">直前情報 ${(assets.p_races ?? 0).toLocaleString()}R · オリジナル展示 ${(assets.o_races ?? 0).toLocaleString()}R</span>
      </div>
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">直近${r7.days ?? 7}日 1着本命的中</span>
        <span class="autoloop-kpi-val">${r7.live_top1 != null ? (r7.live_top1 * 100).toFixed(2) + "%" : "—"}</span>
        <span class="autoloop-kpi-sub">3連単TOP15的中 ${r7.live_t15 != null ? (r7.live_t15 * 100).toFixed(2) + "%" : "—"}</span>
      </div>
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">直近${r7.days ?? 7}日 AUC / 3連単LL</span>
        <span class="autoloop-kpi-val">${r7.live_auc != null ? r7.live_auc.toFixed(4) : "—"}</span>
        <span class="autoloop-kpi-sub">3連単 LogLoss ${r7.live_3t_ll != null ? r7.live_3t_ll.toFixed(4) : "—"}</span>
      </div>
      <div class="autoloop-kpi">
        <span class="autoloop-kpi-label">稼働中 Champion</span>
        <span class="autoloop-kpi-val" style="font-size:13.5px;">${escapeHTML(engName(MODEL?.live_gbdt?.engine))}</span>
        <span class="autoloop-kpi-sub">出走表 ${preTrees}木 / 直前 ${liveTrees}木 · 潮位 ${(assets.t_venue_days ?? 0).toLocaleString()}場日</span>
      </div>
    </div>
    <div class="trend-chart-wrap">
      <div class="trend-legend num">
        <span><span class="trend-dot" style="background:var(--teal);"></span>3連単 TOP15 的中率（7日移動平均）</span>
        <span><span class="trend-dot" style="background:var(--up);"></span>1着 本命的中率（7日移動平均）</span>
        <span style="margin-left:auto;color:var(--ink-3);">集計 ${daily.length}日間（〜${escapeHTML(daily[daily.length - 1].date)}）</span>
      </div>
      <svg class="trend-svg num" viewBox="0 0 ${W} ${H}" role="img" aria-label="日次的中率推移グラフ">
        ${gridLines}
        ${xLabels}
        <path d="${pathOf("t15")}" fill="none" stroke="var(--teal)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />
        <path d="${pathOf("top1")}" fill="none" stroke="var(--up)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />
      </svg>
    </div>
    <div class="table-wrap" role="region" aria-label="日ごとの精度" tabindex="0">
      <table class="data-table">
        <thead><tr><th>日付</th><th class="r">対象R</th><th class="r">1着的中（展示/出走表）</th><th class="r">3連単TOP15</th><th class="r">1着AUC</th><th class="r">3連単LL</th></tr></thead>
        <tbody class="num">${recentRows}</tbody>
      </table>
    </div>
  `;
  card.hidden = false;
}

function renderStaticAnalytics() {
  // Wind shift bars
  document.getElementById("wind-bars-wrap").innerHTML = Object.entries(DATA.wind).map(([lbl, arr]) => `
    <div class="wind-row">
      <div class="wind-head num">
        <span>${lbl}</span>
        <span style="color:var(--teal);">1C ${arr[0].toFixed(2)}% / 4C ${arr[3].toFixed(2)}%</span>
      </div>
      <div class="wind-stack">
        ${arr.map((v, i) => `<div class="b${i + 1}" style="width:${v}%;border:none;" title="${i + 1}C: ${v}%"></div>`).join("")}
      </div>
      <div class="wind-legend num">
        ${arr.map((v, i) => `<span>${i + 1}C:${v.toFixed(1)}%</span>`).join("")}
      </div>
    </div>`).join("");

  // Exhibition & ST impact table
  const exhRows = [1, 2, 3, 4, 5, 6].map(c => {
    const cs = String(c);
    const e1 = DATA.exh[cs]["1位(一番時計)"].win_pct;
    const e0 = DATA.exh[cs]["それ以外"].win_pct;
    const s1 = DATA.st_impact[cs]["トップST"].win_pct;
    const s0 = DATA.st_impact[cs]["出遅れ(+0.04以上)"].win_pct;
    return `
      <tr>
        <td><span class="boat-pill b${c}">${c}</span></td>
        <td class="r num"><strong>${e1.toFixed(1)}%</strong></td>
        <td class="r num" style="color:var(--ink-3);">${e0.toFixed(1)}%</td>
        <td class="r num" style="color:var(--teal);font-weight:700;">${(e0 ? (e1 / e0).toFixed(2) : "—")}倍</td>
        <td class="r num"><strong>${s1.toFixed(1)}%</strong></td>
        <td class="r num" style="color:var(--ink-3);">${s0.toFixed(1)}%</td>
        <td class="r num is-up" style="font-weight:700;">${(s0 ? (s1 / s0).toFixed(2) : "—")}倍</td>
      </tr>`;
  }).join("");

  document.getElementById("exh-st-wrap").innerHTML = `
    <table class="data-table">
      <thead><tr><th>C</th><th class="r">展示1位</th><th class="r">他</th><th class="r">倍率</th><th class="r">トップST</th><th class="r">出遅れ</th><th class="r">倍率</th></tr></thead>
      <tbody>${exhRows}</tbody>
    </table>`;

  if (!DATA.meta.model_as_of) {
    // Validation table
    const ew = DATA.eval.win;
    const e2 = DATA.eval.top2;
    const e3 = DATA.eval.top3;
    document.getElementById("eval-table-wrap").innerHTML = `
      <table class="data-table">
        <thead><tr><th>モデル（1着率 WIN）</th><th class="r">LogLoss ↓</th><th class="r">Brier ↓</th><th class="r">AUC ↑</th><th class="r">ECE ↓</th></tr></thead>
        <tbody class="num">
          <tr><td>コース平均のみ</td><td class="r">${ew.nat.log_loss.toFixed(5)}</td><td class="r">${ew.nat.brier.toFixed(5)}</td><td class="r">${ew.nat.auc.toFixed(5)}</td><td class="r">—</td></tr>
          <tr><td>競艇場 × コース平均</td><td class="r">${ew.ven.log_loss.toFixed(5)}</td><td class="r">${ew.ven.brier.toFixed(5)}</td><td class="r">${ew.ven.auc.toFixed(5)}</td><td class="r">—</td></tr>
          <tr><td>選手1年コース単純実績</td><td class="r">${ew.raw.log_loss.toFixed(5)}</td><td class="r">${ew.raw.brier.toFixed(5)}</td><td class="r">${ew.raw.auc.toFixed(5)}</td><td class="r">${ew.raw.ece_pct.toFixed(2)}%</td></tr>
          <tr style="font-weight:800;color:var(--up);"><td>本モデル（ゼロリーク階層EB）</td><td class="r">${ew.mod.log_loss.toFixed(5)}</td><td class="r">${ew.mod.brier.toFixed(5)}</td><td class="r">${ew.mod.auc.toFixed(5)}</td><td class="r">${ew.mod.ece_pct.toFixed(2)}%</td></tr>
        </tbody>
      </table>`;
    document.getElementById("eval-footnote").innerHTML = `
      <div><strong>2連対率 (TOP2):</strong> AUC ${e2.mod.auc.toFixed(4)} / ECE ${e2.mod.ece_pct.toFixed(2)}% ｜ <strong>3連対率 (TOP3):</strong> AUC ${e3.mod.auc.toFixed(4)} / ECE ${e3.mod.ece_pct.toFixed(2)}%</div>
      <div><strong>6艇レース単位 (${ew.race.races_evaluated.toLocaleString()}R):</strong> 予測1位的中 ${ew.race.model_top1_acc_pct}%（常に1C ${ew.race.always_1c_acc_pct}%） / 上位2艇内 ${ew.race.model_top2_acc_pct}%</div>
    `;

  } else {
    document.getElementById("eval-footnote").textContent = "最新の検証結果を読み込み中…";
  }

  // Grade matrix & top sanrentan combos
  const gRows = ["A1", "A2", "B1", "B2"].map(g => {
    const row = DATA.racer_grades[g];
    return `<tr><td><span class="grade-tag g-${g}">${g}</span></td>${[1, 2, 3, 4, 5, 6].map(c =>
      `<td class="r num"><strong>${row[c].win_pct.toFixed(1)}%</strong><div style="font-size:11px;color:var(--ink-3);">3連${row[c].top3_pct.toFixed(0)}</div></td>`
    ).join("")}</tr>`;
  }).join("");
  document.getElementById("grade-table-wrap").innerHTML = `
    <table class="data-table">
      <thead><tr><th>級</th><th class="r">1C</th><th class="r">2C</th><th class="r">3C</th><th class="r">4C</th><th class="r">5C</th><th class="r">6C</th></tr></thead>
      <tbody>${gRows}</tbody>
    </table>`;

  document.getElementById("top-combos-wrap").innerHTML = DATA.top_combos.slice(0, 8).map((c, idx) => `
    <div class="combo-item">
      <span class="combo-code mono">${idx + 1}. ${c.combo}</span>
      <span><span class="combo-prob">${c.pct.toFixed(2)}%</span><span class="combo-odds">平均${Math.round(c.avg_pay).toLocaleString()}円</span></span>
    </div>`).join("");
}

function flushView(viewName) {
  if (!DATA) return;
  if (viewName === "predict" && viewDirty.predict) {
    viewDirty.predict = false;
    renderSinglePrediction();
  } else if (viewName === "race") {
    if (viewDirty.raceSlots) {
      viewDirty.raceSlots = false;
      renderRaceSummary();
      renderRaceSlots();
      renderQuickExhibitionPanel();
    }
    if (viewDirty.race) {
      viewDirty.race = false;
      renderRaceSimulation();
    }
    ensureActiveRaceEnv(pendingEnvForceRefresh);
    pendingEnvForceRefresh = false;
  } else if (viewName === "stadiums" && viewDirty.stadiums) {
    viewDirty.stadiums = false;
    renderHeatmap();
  } else if (viewName === "analytics" && viewDirty.analytics) {
    viewDirty.analytics = false;
    renderRankings();
    renderStaticAnalytics();
    if (EVALUATION) renderEvaluation();
    if (EVAL_HISTORY || EVALUATION || DATA.meta?.model_as_of) renderAutoLoopDashboard();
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

function switchView(viewName) {
  if (viewName !== "race") {
    clearBoatOddsPoll();
    if (location.hash === "#compare" || location.hash === "#race") {
      history.replaceState(null, "", location.pathname + location.search);
    }
  }
  if (viewName === "race") startProgram();
  if (viewName === "analytics") loadBuildAnalytics?.();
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
  resumeBoatOdds();
  window.scrollTo({ top: 0, behavior: "instant" });
}

function syncUrl() {
  const url = new URL(window.location.href);
  url.searchParams.delete("view");
  url.searchParams.delete("date");
  url.searchParams.delete("v");
  url.searchParams.delete("rno");
  url.searchParams.set("r", String(appState.racerId));
  url.searchParams.set("s", appState.jcd);
  url.searchParams.set("c", String(appState.course));
  if (appState.season) url.searchParams.set("se", appState.season);
  else url.searchParams.delete("se");
  if (appState.wind) url.searchParams.set("wi", appState.wind);
  else url.searchParams.delete("wi");
  if (typeof appState.motor2ren === "number" && Number.isFinite(appState.motor2ren)) {
    url.searchParams.set("mt", String(appState.motor2ren));
  } else {
    url.searchParams.delete("mt");
  }
  window.history.replaceState(null, "", url.toString());
}

function readInitialUrl() {
  const params = new URLSearchParams(window.location.search);
  const r = Number(params.get("r"));
  const s = params.get("s");
  const c = Number(params.get("c"));
  const se = params.get("se");
  const wi = params.get("wi");
  const mt = params.get("mt");
  if (r && racerById.has(r)) appState.racerId = r;
  if (s && stadiumById.has(s.padStart(2, "0"))) appState.jcd = s.padStart(2, "0");
  if (c >= 1 && c <= 6) appState.course = c;
  if (["spring", "summer", "autumn", "winter"].includes(se)) appState.season = se;
  if (wi && DATA?.wind && Object.prototype.hasOwnProperty.call(DATA.wind, wi)) appState.wind = wi;
  if (mt !== null && mt !== "") {
    const mv = parseFloat(mt);
    if (Number.isFinite(mv) && mv >= 0 && mv <= 100) appState.motor2ren = mv;
  }

  const view = params.get("view");
  const dateParam = params.get("date");
  const vParam = params.get("v");
  const rnoParam = Number(params.get("rno"));
  const validDate = dateParam && /^\d{4}-\d{2}-\d{2}$/.test(dateParam) ? dateParam : null;
  const validJcd = vParam && stadiumById.has(vParam.padStart(2, "0")) ? vParam.padStart(2, "0") : null;
  const validRno = Number.isInteger(rnoParam) && rnoParam >= 1 && rnoParam <= 12 ? rnoParam : null;
  if (view === "race" || validJcd || validRno != null || validDate) {
    urlRaceTarget = { date: validDate, jcd: validJcd, rno: validRno };
  }
}

let toastTimer = null;
function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("is-show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("is-show"), 2200);
}

function showDataWarning(msg) {
  const el = document.getElementById("data-reload-warning");
  if (!el) return;
  if (msg) el.textContent = msg;
  el.hidden = false;
}

function clearDataWarning() {
  const el = document.getElementById("data-reload-warning");
  if (el) el.hidden = true;
}

function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem("boatrate_theme"); } catch { /* Storage may be disabled. */ }
  const dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(dark);
  document.getElementById("theme-toggle").onclick = () => {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    applyTheme(!isDark);
    try { localStorage.setItem("boatrate_theme", !isDark ? "dark" : "light"); } catch { /* Not saved. */ }
  };
}

function applyTheme(dark) {
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  document.getElementById("theme-icon").innerHTML = dark
    ? `<circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>`
    : `<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>`;
}

function populateStadiumDropdowns() {
  const areas = ["関東", "東海", "近畿", "四国", "中国", "九州"];
  ["stadium-select", "race-stadium-select"].forEach(id => {
    const sel = document.getElementById(id);
    sel.innerHTML = "";
    areas.forEach(area => {
      const grp = document.createElement("optgroup");
      grp.label = `${area}地区`;
      DATA.stadiums.filter(s => s.area === area).forEach(s => {
        const opt = document.createElement("option");
        opt.value = s.jcd;
        opt.textContent = `${s.jcd} ${s.name}（${s.water} / 通年1C ${s.an_w[0].toFixed(1)}%）`;
        grp.appendChild(opt);
      });
      sel.appendChild(grp);
    });
  });
}

function addRacerRows(rows) {
  for (const arr of rows || []) {
    if (racerById.has(arr[0])) continue;
    const r = unpackRacer(arr);
    racerById.set(r.reg, r);
    searchIndex = null;
  }
}

// Build the normalized names only on search, after any roster expansion.
function getSearchIndex() {
  if (searchIndex) return searchIndex;
  searchIndex = [];
  for (const r of racerById.values()) {
    const nName = normSearch(r.name);
    const nKana = normSearch(r.kana);
    const nBranch = normSearch(r.branch);
    searchIndex.push({
      reg: r.reg,
      regStr: String(r.reg),
      name: r.name,
      nName,
      nKana,
      grade: r.grade,
      branch: r.branch,
      gender: r.gender,
      wr: r.wr1y,
      haystack: `${r.reg}|${nName}|${nKana}|${nBranch}|${r.grade.toLowerCase()}`,
    });
  }
  return searchIndex;
}

function applyRacerFeatures(features) {
  if (!features?.racers) return;
  for (const racer of racerById.values()) {
    if (features.racers[racer.reg]) racer.features = packWindows(features.racers[racer.reg]);
    if (features.recent?.[racer.reg]) racer.recent = features.recent[racer.reg];
    if (features.tactical?.[racer.reg]) racer.tactical = features.tactical[racer.reg];
  }
}

/* ---------- Bootstrap ---------- */
async function init() {
  initTheme();
  initScrollTopButton();
  try {
    const useActive = Boolean(activeRosterMeta && /^[a-f0-9]{16}$/.test(dataGeneration));
    let resp = null;
    if (useActive) {
      try {
        resp = await fetch(dataAsset("boatrace_active"));
      } catch {
        resp = null;
      }
    }
    if (!resp || !resp.ok) resp = await fetch(dataAsset("boatrace_data"));
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    DATA = await resp.json();
    if (DATA.meta?.active_only) {
      partialRoster = true;
      activeRosterDate = DATA.meta.active_date || activeRosterMeta;
      activeCoveredIds = new Set(DATA.meta.active_ids || []);
    } else {
      fullRosterLoaded = true;
    }
    venues = venueData(DATA.meta.features_as_of ?? DATA.meta.model_as_of,
      document.querySelector('meta[name="venue-files"]')?.content ?? "", fetch,
      jcd => jcd === appState.jcd || jcd === appState.raceJcd);

    DATA.stadiums.forEach(s => stadiumById.set(s.jcd, s));
    const firstRacerReg = DATA.racers[0]?.[0];
    addRacerRows(DATA.racers);
    // Raw racer rows are now in racerById.
    DATA.racers = null;

    const requestedUrlRacer = Number(new URLSearchParams(window.location.search).get("r")) || null;
    readInitialUrl();
    populateStadiumDropdowns();
    document.getElementById("stadium-select").value = appState.jcd;
    document.getElementById("race-stadium-select").value = appState.raceJcd;
    document.getElementById("season-select").value = appState.season;
    document.getElementById("wind-select").value = appState.wind;
    if (appState.motor2ren != null) document.getElementById("motor-input").value = String(appState.motor2ren);
    if (!DATA.meta?.model_as_of) document.getElementById("exh-select").hidden = false;

    const initR = racerById.get(appState.racerId) || racerById.get(firstRacerReg);
    appState.racerId = initR.reg;
    document.getElementById("racer-input").value = racerLabel(initR);

    const board = document.getElementById("compare");
    const scrollBelowHeader = element => {
      element.style.scrollMarginTop = (document.querySelector(".site-header").offsetHeight + 6) + "px";
      element.scrollIntoView({ block: "start" });
    };
    programBoard = mountProgramBoard({
      venueName: jcd => stadiumById.get(jcd)?.name ?? jcd,
      racerName: fullName,
      escapeHTML,
      todayDate: getJstDate,
      openRace: (jcd, number, count) => {
        if (!TODAY || TODAY.date !== OFFICIAL_TODAY_RAW?.date) return;
        userEditedRaceSlots = false;
        appState.ticketLimit = count;
        renderRaceDay(TODAY, { preferredJcd: jcd, preferredRno: number });
        board.open = false;
        scrollBelowHeader(document.getElementById("today-races"));
        document.querySelector("#today-race-buttons [aria-pressed=true]")?.focus({ preventScroll: true });
      },
    });
    const openBoard = () => {
      board.open = true;
      switchView("race");
      scrollBelowHeader(board);
    };
    document.querySelector(".compare-link").onclick = (event) => {
      event.preventDefault();
      history.replaceState(null, "", "#compare");
      openBoard();
    };
    window.addEventListener("hashchange", () => {
      if (location.hash === "#compare") openBoard();
      else if (location.hash === "#race" && appState.view !== "race") switchView("race");
    });
    // Wire events
    document.querySelectorAll(".nav-btn").forEach(btn => {
      btn.onclick = () => switchView(btn.dataset.view);
    });
    attachTablistKeys(document.querySelector(".main-nav"));
    attachTablistKeys(document.querySelector('#race-ev-top10-card [role="tablist"]'));
    document.getElementById("brand-home").onclick = (e) => {
      e.preventDefault();
      switchView("predict");
    };

    attachRacerAutocomplete(
      document.getElementById("racer-input"),
      document.getElementById("racer-ac-list"),
      () => racerById.get(appState.racerId),
      selectMainRacer
    );
    document.getElementById("racer-clear").onclick = () => {
      const inp = document.getElementById("racer-input");
      inp.value = "";
      inp.focus();
    };
    document.getElementById("stadium-select").onchange = (e) => selectMainStadium(e.target.value);
    document.getElementById("season-select").onchange = (e) => { appState.season = e.target.value; renderSinglePrediction(); };
    document.getElementById("wind-select").onchange = (e) => { appState.wind = e.target.value; renderSinglePrediction(); };
    document.getElementById("exh-select").onchange = (e) => { appState.exhRank = e.target.value; renderSinglePrediction(); };
    document.getElementById("motor-input").oninput = (e) => {
      const v = parseFloat(e.target.value);
      appState.motor2ren = Number.isFinite(v) ? v : null;
      renderSinglePrediction();
    };

    document.querySelectorAll("[data-term]").forEach(btn => {
      btn.onclick = () => {
        appState.term = btn.dataset.term;
        document.querySelectorAll("[data-term]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        renderSinglePrediction();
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

    const displayView = document.getElementById("race-detail-mode");
    try { detailedRace = localStorage.getItem("boatrate:race-view") !== "simple"; } catch {}
    const displayMode = () => {
      displayView.setAttribute("aria-pressed", String(detailedRace));
      displayView.textContent = detailedRace ? "詳細表示中 · シンプルに切替" : "シンプル表示中 · 詳細に切替";
      document.getElementById("view-race").classList.toggle("simple-race", !detailedRace);
    };
    displayMode();
    displayView.onclick = () => {
      detailedRace = !detailedRace;
      try { localStorage.setItem("boatrate:race-view", detailedRace ? "detail" : "simple"); } catch {}
      displayMode();
      renderBoatTicketGrids(lastBoatSim, { exacta: true });
    };
    document.getElementById("all-tickets-btn").onclick = event => {
      fullTickets = !fullTickets;
      event.currentTarget.setAttribute("aria-pressed", String(fullTickets));
      event.currentTarget.textContent = fullTickets ? "上位だけ表示" : "全120通り";
      renderBoatTicketGrids(lastBoatSim);
    };
    document.getElementById("boat-edit-link").onclick = event => {
      event.preventDefault();
      detailedRace = true;
      displayMode();
      const editor = document.getElementById("race-editor");
      editor.open = true;
      scrollBelowHeader(document.getElementById("quick-exh-panel"));
    };
    document.getElementById("scratch-mode-btn").onclick = () => {
      conditionalStarters = !conditionalStarters;
      renderRaceSimulation();
    };
    document.getElementById("preview-mode-btn").onclick = () => {
      previewEnabled = !previewEnabled;
      renderRaceSlots();
      renderRaceSimulation();
    };
    document.getElementById("site-mode-btn").onclick = async ({ currentTarget: button }) => {
      button.disabled = true; // not switched twice while loading
      try {
        siteForecast ??= await (await import("./site-exhibition.mjs?v=1")).loadSiteForecast();
        siteOn = !siteOn;
        renderRaceSimulation();
      } catch {
        showToast("独自展示入りの予想を読み込めませんでした");
      }
      button.disabled = false;
    };
    document.getElementById("go-today-races").onclick = () => {
      switchView("race");
      scrollBelowHeader(document.getElementById("today-races"));
    };
    const refreshOddsBtn = document.getElementById("refresh-odds-btn");
    if (refreshOddsBtn) {
      refreshOddsBtn.onclick = () => refreshBoatOdds({ force: true, silent: false });
    }
    document.querySelectorAll("[data-boat-ev-mode]").forEach(btn => {
      btn.onclick = () => {
        appState.evViewMode = btn.dataset.boatEvMode === "formation" ? "formation" : "list";
        document.querySelectorAll("[data-boat-ev-mode]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-selected", String(act));
        });
        if (lastBoatSim) renderBoatEvTop10(lastBoatSim);
      };
    });
    document.getElementById("boat-ev-copy-btn")?.addEventListener("click", async () => {
      const st = lastBoatEvState;
      if (!st || (!st.blocks?.length && !st.quinellas?.some(q => q.ev >= 1.0))) return;
      const venue = st.race ? (stadiumById.get(st.race.jcd)?.name ?? st.race.jcd) : (stadiumById.get(appState.raceJcd)?.name ?? appState.raceJcd);
      const rnoStr = st.race?.race?.rno != null ? `${st.race.race.rno}R` : "シミュレーション";
      const dateStr = st.race?.date || getJstDate();
      const headTag = st.head && st.head !== "all" ? ` 1着${st.head}枠` : "";
      const title = `${dateStr} ${venue}${rnoStr} 3連単EV TOP10${headTag}`;
      const text = formatBoatCopyMemo(st.blocks, { title, totalTickets: st.items.length, quinellas: st.quinellas });
      try {
        await navigator.clipboard.writeText(text);
        showToast(`投票メモ（${st.blocks.length}組・${st.items.length}点）をコピーしました`);
      } catch {
        showToast("クリップボードへのコピーに失敗しました");
      }
    });
    document.getElementById("ev-top10-grid")?.addEventListener("toggle", event => {
      const details = event.target;
      if (!(details instanceof HTMLDetailsElement) || !details.classList.contains("boat-form-block")) return;
      const slot = details.querySelector("[data-boat-form-slot]");
      if (!slot) return;
      if (!details.open) {
        slot.replaceChildren();
        return;
      }
      const idx = Number(details.dataset.boatFormIdx);
      const blk = lastBoatEvState?.blocks?.[idx];
      if (!blk) return;
      slot.innerHTML = blk.tickets.map((item, k) => renderBoatEvItemHtml(item, k, lastBoatEvState.auto)).join("");
    }, true);
    const evQuinellaToggleBtn = document.getElementById("ev-quinella-toggle-btn");
    if (evQuinellaToggleBtn) {
      evQuinellaToggleBtn.onclick = () => {
        appState.evQuinellaShowAll = !appState.evQuinellaShowAll;
        renderBoatEvTop10();
      };
    }
    const stakePanel = document.getElementById("boat-stake-panel");
    const stakeBody = document.getElementById("boat-stake-body");
    if (stakePanel && stakeBody) {
      stakePanel.addEventListener("toggle", () => {
        if (!stakePanel.open) {
          stakeBody.replaceChildren();
          lastBoatStakeState = null;
          return;
        }
        if (lastBoatSim) renderBoatStakePlanner(lastBoatSim);
      });
      stakeBody.addEventListener("change", ({ target }) => {
        if (target.id === "boat-stake-source") {
          appState.stakeSource = target.value;
          saveBoatStakePrefs();
          if (lastBoatSim) renderBoatStakePlanner(lastBoatSim);
        } else if (target.id === "boat-stake-budget") {
          const v = Math.floor((Number(target.value) || 0) / 100) * 100;
          if (v >= 100) appState.stakeBudget = Math.min(1000000, v);
          target.value = String(appState.stakeBudget);
          saveBoatStakePrefs();
          if (lastBoatSim) renderBoatStakePlanner(lastBoatSim);
        }
      });
      stakeBody.addEventListener("input", ({ target }) => {
        if (target.id !== "boat-stake-budget") return;
        const raw = Number(target.value);
        if (Number.isFinite(raw) && raw >= 100) {
          appState.stakeBudget = Math.min(1000000, Math.floor(raw / 100) * 100);
          saveBoatStakePrefs();
          if (lastBoatSim) renderBoatStakePlanner(lastBoatSim);
        }
      });
      stakeBody.addEventListener("click", async ({ target }) => {
        const modeBtn = target.closest("[data-stake-mode]");
        if (modeBtn) {
          appState.stakeMode = modeBtn.dataset.stakeMode === "equal" ? "equal" : "dutch";
          saveBoatStakePrefs();
          if (lastBoatSim) renderBoatStakePlanner(lastBoatSim);
          return;
        }
        const presetBtn = target.closest("[data-stake-preset]");
        if (presetBtn) {
          const v = Number(presetBtn.dataset.stakePreset);
          if (v >= 100) {
            appState.stakeBudget = v;
            saveBoatStakePrefs();
            const inp = stakeBody.querySelector("#boat-stake-budget");
            if (inp) inp.value = String(v);
            if (lastBoatSim) renderBoatStakePlanner(lastBoatSim);
          }
          return;
        }
        const copyStakeBtn = target.closest("#boat-stake-copy-btn");
        if (copyStakeBtn && lastBoatStakeState?.plan?.totalStake > 0) {
          const st = lastBoatStakeState;
          const venue = st.race ? (stadiumById.get(st.race.jcd)?.name ?? st.race.jcd) : (stadiumById.get(appState.raceJcd)?.name ?? appState.raceJcd);
          const rnoStr = st.race?.race?.rno != null ? `${st.race.race.rno}R` : "シミュレーション";
          const dateStr = st.race?.date || getJstDate();
          const modeLabel = st.plan.mode === "equal" ? "均等買い" : "払戻均等";
          const title = `${dateStr} ${venue}${rnoStr} ${st.label}（${modeLabel}）`;
          const text = formatBoatStakeMemo(st.plan, { title });
          try {
            await navigator.clipboard.writeText(text);
            showToast(`金額入り投票メモ（${st.plan.totalStake.toLocaleString()}円）をコピーしました`);
          } catch {
            showToast("クリップボードへのコピーに失敗しました");
          }
        }
      });
    }
    document.getElementById("race-table-wrap")?.addEventListener("click", async ({ target }) => {
      const btn = target.closest(".racer-jump-btn");
      if (!btn) return;
      const reg = Number(btn.dataset.jumpRacer);
      const course = Number(btn.dataset.jumpCourse);
      if (!(reg > 0)) return;
      if (!racerById.has(reg) && partialRoster) {
        const ok = await ensureFullRoster?.();
        if (!ok || !racerById.has(reg)) return;
      }
      if (!racerById.has(reg)) {
        showToast("この選手は期別データ未収録のため勝率即時予測を開けません");
        return;
      }
      if (stadiumById.has(appState.raceJcd)) {
        appState.jcd = appState.raceJcd;
        document.getElementById("stadium-select").value = appState.raceJcd;
      }
      if (course >= 1 && course <= 6) {
        appState.course = course;
        renderCourseButtons();
      }
      appState.racerId = reg;
      document.getElementById("racer-input").value = racerLabel(racerById.get(reg));
      renderQuickChips();
      viewDirty.predict = true;
      switchView("predict");
      syncUrl();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    document.getElementById("view-race").addEventListener("input", ({ target }) => {
      if (!target.dataset.evKey) return;
      const val = inputValue(target);
      if (val === null) EV_ODDS.delete(target.dataset.evKey);
      else EV_ODDS.set(target.dataset.evKey, val);
      recordOdds(target.dataset.evKey, val);
      updateEv(target);
      renderBoatEvTop10();
      updateBoatEvFilterBadges();
    });
    document.getElementById("view-race").addEventListener("change", ({ target }) => {
      if (target.dataset.evKey && appState.evFilter !== "all" && lastBoatSim) {
        renderBoatTicketGrids(lastBoatSim, { exacta: false });
      }
    });
    for (const id of ["race-trifecta-grid", "race-table-wrap"]) {
      document.getElementById(id).addEventListener("focusout", () => setTimeout(() => {
        if (boatGridStale && lastBoatSim) showBoatOdds();
      }, 0));
    }
    const clearEvBtn = document.getElementById("clear-ev-odds-btn");
    if (clearEvBtn) {
      clearEvBtn.onclick = () => {
        EV_ODDS.clear();
        savedOdds = {};
        persistOdds();
        appState.evFilter = "all";
        document.querySelectorAll("[data-ev-filter]").forEach(b => {
          const act = b.dataset.evFilter === "all";
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        document.querySelectorAll("#race-table-wrap [data-ev-key]").forEach(inp => {
          inp.value = "";
          updateEv(inp);
        });
        if (lastBoatSim) renderBoatTicketGrids(lastBoatSim, { exacta: false });
        else updateBoatEvFilterBadges();
        showToast("入力済みの発売オッズをクリアしました");
      };
    }
    const envKeyMap = { "race-wind-speed": "wind", "race-wave-height": "wave", "race-grade": "grade" };
    for (const [id, key] of Object.entries(envKeyMap)) {
      const el = document.getElementById(id);
      if (id === "race-grade") {
        el.addEventListener("input", (e) => {
          appState.manualEnv[key] = e.target.value !== "";
          renderRaceSimulation();
        });
      } else {
        el.addEventListener("input", (e) => {
          appState.manualEnv[key] = e.target.value !== "";
          if (id === "race-wind-speed") syncWindSelectState();
          debouncedRaceSim();
        });
        el.addEventListener("change", () => {
          if (id === "race-wind-speed") syncWindSelectState();
          debouncedRaceSim.flush();
        });
      }
    }

    document.querySelector(".coverage-options").onclick = event => {
      const button = event.target.closest("button[data-limit]");
      if (!button || !lastBoatSim) return;
      fullTickets = false;
      appState.ticketLimit = Number(button.dataset.limit);
      renderBoatTicketGrids();
    };

    // Race Simulator controls
    document.getElementById("race-stadium-select").onchange = (e) => {
      appState.raceJcd = e.target.value;
      if (ACTIVE_RACE && ACTIVE_RACE.jcd !== e.target.value) {
        userEditedRaceSlots = true;
        clearActiveRaceSelection();
      }
      renderRaceSimulation();
    };
    document.getElementById("race-season-select").onchange = (e) => { appState.raceSeason = e.target.value; renderRaceSimulation(); };
    document.getElementById("race-wind-select").onchange = (e) => { appState.raceWind = e.target.value; renderRaceSimulation(); };
    document.getElementById("trifecta-head-filter").onchange = (e) => {
      appState.trifectaHead = e.target.value;
      if (lastBoatSim) renderBoatTicketGrids(lastBoatSim, { exacta: false });
    };
    document.querySelectorAll("[data-ev-filter]").forEach(btn => {
      btn.onclick = () => {
        appState.evFilter = btn.dataset.evFilter;
        document.querySelectorAll("[data-ev-filter]").forEach(b => {
          const act = b === btn;
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        if (lastBoatSim) renderBoatTicketGrids(lastBoatSim, { exacta: false });
      };
    });
    document.getElementById("toggle-paste-btn").onclick = () => {
      const p = document.getElementById("paste-panel");
      p.hidden = !p.hidden;
    };
    document.getElementById("apply-paste-btn").onclick = applyPasteText;

    document.querySelectorAll(".race-preset-btn").forEach(btn => {
      btn.onclick = async () => {
        if (partialRoster) {
          const ok = await ensureFullRoster?.();
          if (!ok) return;
        }
        const p = btn.dataset.preset;
        const setLineup = (jcd, ids) => {
          appState.raceJcd = jcd;
          document.getElementById("race-stadium-select").value = jcd;
          appState.raceSlots = ids.map(reg => ({ reg, motor: null, exh: null }));
        };
        if (p === "sg") setLineup("24", [4320, 4238, 4418, 3941, 4350, 3897]);
        else if (p === "toda") setLineup("02", [3947, 4685, 4072, 4960, 4571, 4926]);
        else if (p === "women") setLineup("22", [4433, 4502, 4050, 4208, 4530, 4011]);
        else if (p === "tilt") setLineup("16", [4163, 4371, 4444, 4538, 4571, 4926]);
        else if (p === "rand") {
          const a1s = [];
          for (const r of racerById.values()) {
            if (r.grade === "A1") a1s.push(r.reg);
          }
          const pool = a1s.length >= 6 ? a1s : [...racerById.keys()];
          if (pool.length < 6) return;
          const picked = [];
          while (picked.length < 6) {
            const id = pool[Math.floor(Math.random() * pool.length)];
            if (!picked.includes(id)) picked.push(id);
          }
          const rndSt = DATA.stadiums[Math.floor(Math.random() * DATA.stadiums.length)].jcd;
          setLineup(rndSt, picked);
        }
        userEditedRaceSlots = true;
        fullTickets = false;
        appState.raceTitle = "";
        appState.evFilter = "all";
        EV_ODDS.clear();
        lastBeforeCache = null;
        document.querySelectorAll("[data-ev-filter]").forEach(b => {
          const act = b.dataset.evFilter === "all";
          b.classList.toggle("is-active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        for (const id of ["race-wind-speed", "race-wave-height", "race-grade"]) document.getElementById(id).value = "";
        syncWindSelectState();
        clearActiveRaceSelection();
        renderRaceSlots();
        renderRaceSimulation();
      };
    });

    // Heatmap & Ranking controls
    ["hm-metric", "hm-area", "hm-sort"].forEach(id => {
      document.getElementById(id).onchange = renderHeatmap;
    });
    document.getElementById("rank-select").onchange = renderRankings;

    // Only the active tab. The others render when first opened.
    initRaceDaySelector();
    renderQuickChips();
    renderCourseButtons();
    const startOnCompare = location.hash === "#compare";
    const startOnRace = startOnCompare || location.hash === "#race" || Boolean(urlRaceTarget);
    if (startOnRace) {
      if (startOnCompare) board.open = true;
      appState.view = "race";
      document.querySelectorAll(".view-panel").forEach(p => {
        p.classList.toggle("is-active", p.id === "view-race");
      });
      document.querySelectorAll(".nav-btn").forEach(btn => {
        const active = btn.dataset.view === "race";
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", String(active));
      });
    }
    flushView(appState.view);

    refreshDataLabels();
    document.getElementById("loading-state").hidden = true;
    document.getElementById("app-root").hidden = false;
    if (startOnCompare) scrollBelowHeader(board);

    const optional = async name => {
      try {
        const response = await fetch(dataAsset(name));
        return response.ok ? await response.json() : null;
      } catch {
        return null;
      }
    };
    const featuresValidFor = (features, expectedAsOf, version) => Boolean(
      features?.racers &&
      features.as_of === expectedAsOf &&
      (version !== 7 || (features.ratings && features.motors && features.rated_day))
    );
    let fullRosterRequest;
    let pendingFullFeatures = null;
    const showBoardModel = () => programBoard.setModelMeta({
      version: MODEL.version,
      as_of: MODEL.as_of,
      features_as_of: resultsUntil(),
      refined: Boolean(REFINEMENT) && (FORM_STATE ?? { as_of: DATA.meta.form_as_of }).as_of === resultsUntil(),
    });
    ensureFullRoster = () => {
      if (fullRosterLoaded) return Promise.resolve(true);
      if (fullRosterRequest) return fullRosterRequest;
      fullRosterRequest = Promise.all([
        optional("boatrace_data"),
        optional("racer_features"),
        optional("form_state"),
      ]).then(([full, fullFeatures, fullForm]) => {
        const expectedModelAsOf = DATA.meta.model_as_of;
        const expectedFeatAsOf = DATA.meta.features_as_of ?? expectedModelAsOf;
        const fullMetaOk = Boolean(
          Array.isArray(full?.racers) && full.racers.length > 0 &&
          (!expectedModelAsOf || full.meta?.model_as_of === expectedModelAsOf) &&
          (!expectedFeatAsOf || (full.meta?.features_as_of ?? full.meta?.model_as_of) === expectedFeatAsOf)
        );
        const fullFeatOk = !expectedFeatAsOf || featuresValidFor(fullFeatures, expectedFeatAsOf, MODEL?.version ?? null);
        if (!fullMetaOk || !fullFeatOk) {
          fullRosterRequest = null;
          const msg = !fullFeatOk
            ? "全選手の特徴量データを取得できなかったため、正常な当日選手データを保持しています。不完全な状態での予測は行いません。"
            : "全選手データの取得に失敗したため、正常な当日選手データを保持しています。";
          showDataWarning(msg);
          showToast(msg);
          return false;
        }
        addRacerRows(full.racers);
        if (full.meta) DATA.meta = { ...DATA.meta, ...full.meta, active_only: false };
        if (requestedUrlRacer && racerById.has(requestedUrlRacer) && appState.racerId !== requestedUrlRacer) {
          appState.racerId = requestedUrlRacer;
          document.getElementById("racer-input").value = racerLabel(racerById.get(requestedUrlRacer));
        }
        if (fullFeatures?.racers) {
          applyRacerFeatures(fullFeatures);
          if (MODEL) {
            if (MODEL.version === 7) BOAT_FEATURES = bindRatingState(fullFeatures);
          } else {
            pendingFullFeatures = fullFeatures;
          }
        }
        partialRoster = false;
        fullRosterLoaded = true;
        FORM_STATE = fullForm ?? {};
        if (MODEL) showBoardModel();
        if (!featureBundleFailed) clearDataWarning();
        lastBeforeCache = null;
        lastBoatSim = null;
        viewDirty.predict = true;
        viewDirty.race = true;
        viewDirty.analytics = true;
        flushView(appState.view);
        return true;
      }).catch(err => {
        fullRosterRequest = null;
        console.error("Full roster load failed", err);
        const msg = "全選手データの取得に失敗したため、正常な当日選手データを保持しています。";
        showDataWarning(msg);
        showToast(msg);
        return false;
      });
      return fullRosterRequest;
    };

    let started = false;
    startProgram = () => {
      if (started || raceDayRequest) return;
      started = true;
      const targetDate = urlRaceTarget?.date || document.getElementById("today-date")?.value || getJstDate();
      fetchAndRenderRaceDay(targetDate);
    };
    if (appState.view === "race") startProgram();
    if (partialRoster && requestedUrlRacer && !racerById.has(requestedUrlRacer)) ensureFullRoster();
    initScreenshot();

    let analyticsRequest;
    loadBuildAnalytics = () => {
      if (analyticsRequest) return analyticsRequest;
      analyticsRequest = Promise.all([optional("model_eval"), optional("eval_history")]).then(([report, history]) => {
        const latest = DATA.meta.model_as_of;
        EVALUATION = report?.history?.[1] === latest ? report : null;
        EVAL_HISTORY = !history?.champion || history.champion.as_of === latest ? history : null;
        if (!EVALUATION || !EVAL_HISTORY) {
          document.getElementById("eval-footnote").textContent = "検証データを確認できませんでした。";
        }
        refreshDataLabels();
        if (appState.view === "analytics") {
          if (EVALUATION) renderEvaluation();
          renderAutoLoopDashboard();
        }
      });
      return analyticsRequest;
    };
    if (appState.view === "analytics") loadBuildAnalytics();

    // Venue history is loaded separately for the active selection.
    (async () => {
      const latest = DATA.meta.model_as_of;
      const expectedFeatAsOf = DATA.meta.features_as_of ?? latest;
      const featureAsset = partialRoster ? "racer_features_active" : "racer_features";
      let [model, params, rough, state, long, features] = await Promise.all([
        optional("model_params"),
        optional("refine_params"),
        optional("rough_water"),
        partialRoster ? null : optional("form_state"),
        partialRoster ? null : optional("long_forecast"),
        optional(featureAsset).then(f => {
          if (featuresValidFor(f, expectedFeatAsOf, null)) return f;
          return partialRoster ? optional("racer_features") : f;
        }),
      ]);
      const validModel = Boolean(
        [3, 4, 5, 6, 7].includes(model?.version) &&
        model.as_of === latest &&
        (!MODEL || MODEL.model_id === model.model_id)
      );
      const validFeat = validModel && featuresValidFor(features, expectedFeatAsOf, model.version);
      if (validModel && validFeat) {
        featureBundleFailed = false;
        applyRacerFeatures(features);
        if (pendingFullFeatures && featuresValidFor(pendingFullFeatures, expectedFeatAsOf, model.version)) {
          applyRacerFeatures(pendingFullFeatures);
          BOAT_FEATURES = model.version === 7 ? bindRatingState(pendingFullFeatures) : null;
          pendingFullFeatures = null;
        } else {
          BOAT_FEATURES = model.version === 7 ? bindRatingState(features) : null;
        }
        MODEL = model;
        REFINEMENT = usableRefinement(params, model) ? params : null;
        ROUGH_WATER = REFINEMENT && usableRoughWater(rough, REFINEMENT, model) ? rough : null;
        if (!partialRoster) FORM_STATE ??= state ?? {};
        if (!partialRoster) LONG_FORECAST ??= long;
        showBoardModel();
        clearDataWarning();
        document.getElementById("exh-select").hidden = true;
        refreshDataLabels();
        lastBeforeCache = null;
        lastBoatSim = null;
        viewDirty.predict = true;
        viewDirty.race = true;
        viewDirty.analytics = true;
        flushView(appState.view);
      } else if (latest) {
        featureBundleFailed = true;
        MODEL = null;
        REFINEMENT = null;
        ROUGH_WATER = null;
        BOAT_FEATURES = null;
        showDataWarning("特徴量またはモデルデータの取得に失敗したため、不完全な状態での予測を停止しています。ページを再読み込みしてください。");
        document.getElementById("eval-footnote").textContent = "検証結果の更新を確認中です。ページを再読み込みしてください。";
        viewDirty.predict = true;
        viewDirty.race = true;
        viewDirty.analytics = true;
        flushView(appState.view);
      }
      features = null;
      model = null;

    })();
  } catch (err) {
    const loadingEl = document.getElementById("loading-state");
    loadingEl.hidden = false;
    loadingEl.innerHTML =
      `<span style="color:var(--down);">データの読み込みに失敗しました (${escapeHTML(err.message)})。ページを再読み込みしてください。</span>`;
  }
}

document.addEventListener("DOMContentLoaded", init);
