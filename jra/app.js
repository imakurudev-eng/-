import {
  COND_CODE,
  GRADE_ORD,
  NEUTRAL_SNAP,
  SEX_CODE,
  SURF_CODE,
  distBand,
  predictRace,
  predictSingle,
} from "./race-model.mjs";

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

const courseById = new Map();
const jockeyById = new Map();
const sireByName = new Map();
let jockeySearch = [];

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
  simCond: "良",
  weightOverrides: new Map(), // umaban -> { hw, hwd }
  oddsOverrides: new Map(),   // umaban -> odds
  ticketOdds: new Map(),      // ticketKey -> odds
  raceSort: "prob",
  trifectaHead: "all",
  secondaryTicket: "quinella",
  showWeightGrid: false,
};

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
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
  const raceCtx = [surfCode, dist, condCode, 3, ...biases];

  // Build horse & form snapshot reflecting user's style / form / sire selections
  const styleMap = {
    std: [0.50, 0.22],
    nige: [0.08, 0.85],
    senko: [0.28, 0.50],
    sashi: [0.62, 0.12],
    oikomi: [0.88, 0.03],
  };
  const [runStyle, frontRate] = styleMap[appState.style] || styleMap.std;

  let hVec = [6, 0, 0, 0, 0, 0, -0.55, -0.55, 0, 0, runStyle, frontRate, 0, 0, 0, 0];
  let trVec = [28, 3, dist, 0, 1, j.snap[0], 0];
  if (appState.form === "hot") {
    hVec = [8, 0.45, 0.55, 0.26, 0.38, 0.22, -0.10, -0.25, 0.45, 0.55, runStyle, frontRate, 0.25, 0.20, 0.15, 0];
    trVec = [28, 3, dist, 0, 1, j.snap[0], 1];
  } else if (appState.form === "cold") {
    hVec = [10, -0.20, -0.18, -0.15, -0.25, -0.12, -0.95, -0.82, -0.20, -0.25, runStyle, frontRate, -0.10, -0.10, 0, 0];
    trVec = [42, 3, dist, 0, 0, 0, 0];
  } else if (appState.form === "debut") {
    hVec = [0, 0, 0, 0, 0, 0, -0.55, -0.55, 0, 0, runStyle, frontRate, 0, 0, 0, 0];
    trVec = [null, 0, dist, 0, 0, 0, 0];
    raceCtx[3] = 0; // 新馬
  }

  const jVec = [
    j.snap[0],
    j.snap[1],
    j.snap[2],
    j.snap_jyo?.[appState.jyo] ?? 0,
    j.snap_surf?.[surfCode] ?? 0,
  ];

  let sVec = [0, 0, 0, 0, 0, 0, 0];
  const sire = appState.sireName ? sireByName.get(appState.sireName) : null;
  if (sire) {
    const ss = sire.snap_surf?.[String(surfCode)] || [0, 0];
    sVec = [ss[0], ss[1], sire.snap_dist?.[distBand(dist)] ?? 0, 0, sire.snap_heavy ?? 0, sire.snap_debut ?? 0, 0];
  }

  const targetEntry = [1, appState.waku, 0, 4, 56.0, 0, 0, 0, null, null];
  const targetSnap = { h: hVec, tr: trVec, j: jVec, t: [0, 0, 0, 0], s: sVec };
  return { j, sire, raceCtx, targetEntry, targetSnap };
}

function renderWakuButtons() {
  const c = courseById.get(appState.jyo);
  const rates = appState.surface === "ダート" ? c?.dirt_waku_w : c?.turf_waku_w;
  const grid = document.getElementById("waku-grid");
  grid.innerHTML = Array.from({ length: 8 }, (_, idx) => {
    const w = idx + 1;
    const rate = rates?.[idx];
    return `
      <button type="button" class="waku-btn w${w} ${appState.waku === w ? "is-active" : ""}" data-waku="${w}">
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
    const pctW = Math.min(50, (Math.abs(f.val) / maxAbs) * 48);
    const pos = f.val >= 0;
    const styleBar = pos
      ? `left:50%;width:${pctW.toFixed(1)}%;background:var(--up);`
      : `left:${(50 - pctW).toFixed(1)}%;width:${pctW.toFixed(1)}%;background:var(--down);`;
    return `
      <div class="factor-row">
        <span class="factor-name">${esc(f.label)}</span>
        <div class="factor-track">
          <div class="factor-mid"></div>
          <div class="factor-bar" style="${styleBar}"></div>
        </div>
        <span class="factor-val num ${pos ? "is-up" : "is-down"}">${pos ? "+" : ""}${f.val.toFixed(3)}</span>
      </div>`;
  }).join("");

  renderJockeyDetailCard(j);
  renderCourseDetailCard(c);
  syncUrl();
}

function renderJockeyDetailCard(j) {
  document.getElementById("jockey-detail-title").textContent = `${j.name} 騎手の公式実績`;
  document.getElementById("jockey-detail-sub").textContent =
    `通算 ${j.n.toLocaleString()}騎乗 ${j.w}勝（勝率 ${j.wp.toFixed(1)}% / 複勝率 ${j.t3p.toFixed(1)}%） · 直近90日 ${j.r90w.toFixed(1)}%`;

  const el = document.getElementById("jockey-detail-list");
  if (appState.jockeyTab === "surf") {
    const rows = [
      { lbl: "芝レース", wp: j.tw, t3: j.tt3, n: j.tn, cls: "surf-turf" },
      { lbl: "ダート", wp: j.dw, t3: j.dt3, n: j.dn, cls: "surf-dirt" },
      { lbl: "短距離 〜1400m", wp: j.dist_w[0], t3: j.dist_t3[0], n: null },
      { lbl: "マイル 〜1800m", wp: j.dist_w[1], t3: j.dist_t3[1], n: null },
      { lbl: "中距離 〜2200m", wp: j.dist_w[2], t3: j.dist_t3[2], n: null },
      { lbl: "長距離 2300m〜", wp: j.dist_w[3], t3: j.dist_t3[3], n: null },
    ];
    el.innerHTML = rows.map(r => `
      <div class="c-row">
        <span class="c-row-label">${esc(r.lbl)}</span>
        <div class="c-bar-wrap"><div class="c-bar-fill" style="width:${Math.min(100, r.wp * 3.5).toFixed(1)}%;"></div></div>
        <span class="c-row-val num"><strong>${r.wp.toFixed(1)}%</strong> <span class="c-row-sub">複${r.t3.toFixed(0)}%${r.n != null ? ` (${r.n}回)` : ""}</span></span>
      </div>`).join("");
  } else {
    el.innerHTML = Object.entries(JYO_NAMES).map(([jyo, name]) => {
      const st = j.jyo?.[jyo];
      const wp = st ? st[0] : 0;
      const t3 = st ? st[1] : 0;
      const n = st ? st[2] : 0;
      const isCur = jyo === appState.jyo;
      return `
        <div class="c-row ${isCur ? "is-highlight" : ""}">
          <span class="c-row-label">${esc(name)}</span>
          <div class="c-bar-wrap"><div class="c-bar-fill" style="width:${Math.min(100, wp * 3.5).toFixed(1)}%;"></div></div>
          <span class="c-row-val num"><strong>${n ? wp.toFixed(1) + "%" : "—"}</strong> <span class="c-row-sub">${n ? `複${t3.toFixed(0)}% (${n})` : "騎乗少"}</span></span>
        </div>`;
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
    const t3 = c.waku_t3[idx];
    return `
      <div class="c-row ${w === appState.waku ? "is-highlight" : ""}">
        <span class="waku-pill w${w}">${w}枠</span>
        <div class="c-bar-wrap"><div class="c-bar-fill" style="width:${Math.min(100, wp * 6.5).toFixed(1)}%;"></div></div>
        <span class="c-row-val num"><strong>${wp.toFixed(1)}%</strong> <span class="c-row-sub">複${t3.toFixed(1)}%</span></span>
      </div>`;
  }).join("");

  document.getElementById("course-style-grid").innerHTML = STYLE_NAMES.map((st, i) => `
    <div class="season-box">
      <div class="season-lbl">${st}勝率比</div>
      <div class="season-val">${c.style_share[i].toFixed(1)}%</div>
    </div>`).join("");

  document.getElementById("course-extra-info").textContent =
    `集計 ${c.n_races.toLocaleString()}R（芝${c.turf_n}R / ダ${c.dirt_n}R） · 1番人気勝率 ${c.fav1_w.toFixed(1)}% · 平均3連単 ${c.avg3t.toLocaleString()}円（中央値 ${c.med3t.toLocaleString()}円）`;
}

/* ---------- View 2: Full 18-Horse Racecard Simulator ---------- */
function initTodayRaceSelector() {
  const dateSel = document.getElementById("today-date");
  const venueSel = document.getElementById("today-venue");
  const presetsWrap = document.getElementById("preset-buttons");

  // Populate G1 Presets from jra_data.json
  if (DATA.presets && DATA.presets.length) {
    presetsWrap.innerHTML = DATA.presets.slice(0, 3).map(p =>
      `<button type="button" class="chip-btn preset-g1-btn" data-preset-key="${esc(p.key)}">${esc(p.label)}</button>`
    ).join("");
    presetsWrap.querySelectorAll("[data-preset-key]").forEach(btn => {
      btn.onclick = () => {
        const found = DATA.presets.find(p => p.key === btn.dataset.presetKey);
        if (!found) return;
        appState.activePresetKey = found.key;
        loadRaceIntoSimulator(found.race, found.race.date, found.race.jyo, true);
        showToast(`過去G1/重賞プリセット「${found.race.title}」を読み込みました`);
      };
    });
  }

  if (!TODAY || !TODAY.dates?.length) {
    document.getElementById("today-race-status").textContent = "直近の公式出馬表が未取得です。上のG1プリセットからシミュレーションできます。";
    if (DATA.presets?.[0]) {
      const p = DATA.presets[0];
      loadRaceIntoSimulator(p.race, p.race.date, p.race.jyo, true);
    }
    return;
  }

  dateSel.innerHTML = TODAY.dates.slice().reverse().map(d => {
    const cnt = Object.values(TODAY.days[d] || {}).reduce((s, arr) => s + arr.length, 0);
    return `<option value="${esc(d)}">${esc(d)}（${cnt}R）</option>`;
  }).join("");
  appState.raceDate = TODAY.default_date || TODAY.dates[TODAY.dates.length - 1];
  dateSel.value = appState.raceDate;

  dateSel.onchange = () => {
    appState.raceDate = dateSel.value;
    appState.activePresetKey = null;
    populateTodayVenues(true);
  };
  venueSel.onchange = () => {
    appState.raceJyo = venueSel.value;
    appState.activePresetKey = null;
    renderTodayRaceButtons(true);
  };

  populateTodayVenues(true);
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
    const tag = main && ["G1", "G2", "G3"].includes(main.grade) ? ` ★${main.grade} ${main.title.slice(0, 10)}` : "";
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

  wrap.innerHTML = races.map((r, idx) => {
    const isAct = !appState.activePresetKey && idx === appState.raceIdx;
    const grBadge = ["G1", "G2", "G3"].includes(r.grade) ? ` <span class="grade-pill gr-${r.grade}" style="padding:0 4px;font-size:10px;">${r.grade}</span>` : "";
    const finMark = r.result ? ` <span style="font-size:10px;opacity:0.75;">確定</span>` : "";
    return `<button type="button" class="race-num-btn ${isAct ? "is-active" : ""}" data-ridx="${idx}">${r.rno}R${grBadge}${finMark}</button>`;
  }).join("");

  wrap.querySelectorAll("[data-ridx]").forEach(btn => {
    btn.onclick = () => {
      appState.activePresetKey = null;
      appState.raceIdx = Number(btn.dataset.ridx);
      wrap.querySelectorAll(".race-num-btn").forEach(b => b.classList.toggle("is-active", b === btn));
      loadRaceIntoSimulator(races[appState.raceIdx], appState.raceDate, appState.raceJyo, false);
    };
  });

  if (autoSelect) {
    loadRaceIntoSimulator(races[appState.raceIdx], appState.raceDate, appState.raceJyo, false);
  }
}

function loadRaceIntoSimulator(race, raceDate, jyo, isPreset) {
  appState.activeRace = { race, date: raceDate, jyo, isPreset };
  appState.simCond = race.cond || "良";
  appState.weightOverrides.clear();
  appState.oddsOverrides.clear();
  appState.ticketOdds.clear();
  appState.trifectaHead = "all";

  document.getElementById("sim-cond-select").value = appState.simCond;
  document.getElementById("quick-override-panel").hidden = false;

  // Populate trifecta head filter
  const headSel = document.getElementById("trifecta-head-filter");
  headSel.innerHTML = `<option value="all">全馬頭（TOP15）</option>` +
    race.horses.map(h => `<option value="${h.u}">1着 ${h.u}番 ${esc(h.name)}</option>`).join("");

  // Race summary bar
  const jyoName = JYO_NAMES[jyo] || jyo;
  const surfCls = race.surf === "芝" ? "surf-turf" : (race.surf === "ダート" ? "surf-dirt" : "surf-obs");
  const baba = TODAY?.baba?.[jyo];
  const babaChips = [];
  if (baba?.cushion != null) babaChips.push(`<span class="badge-soft tide-chip">クッション値 ${baba.cushion.toFixed(1)}</span>`);
  if (baba?.moisture != null) babaChips.push(`<span class="badge-soft tide-chip">含水率 ${baba.moisture.toFixed(1)}%</span>`);

  const extLinks = [];
  if (race.dcn) {
    extLinks.push(`<a class="ext-link-pill" target="_blank" rel="noopener" href="https://www.jra.go.jp/JRADB/accessD.html?CNAME=${encodeURIComponent(race.dcn)}">JRA公式 出馬表 ↗</a>`);
  }
  if (race.result?.result_cname) {
    extLinks.push(`<a class="ext-link-pill" target="_blank" rel="noopener" href="https://www.jra.go.jp/JRADB/accessS.html?CNAME=${encodeURIComponent(race.result.result_cname)}">JRA公式 結果 ↗</a>`);
  }
  extLinks.push(`<a class="ext-link-pill" target="_blank" rel="noopener" href="https://www.jra.go.jp/keiba/baba/">JRA公式 馬場情報 ↗</a>`);

  const sumEl = document.getElementById("today-race-summary");
  sumEl.hidden = false;
  sumEl.innerHTML = `
    <div class="race-summary-top">
      <div class="race-summary-title">
        <span>${esc(raceDate)} ${esc(jyoName)} ${race.rno}R</span>
        <span class="grade-pill gr-${esc(race.grade)}">${esc(race.grade)}</span>
        <span>${esc(race.title)}</span>
      </div>
      <div class="official-links">${extLinks.join("")}</div>
    </div>
    <div class="race-summary-meta num">
      <span class="surf-pill ${surfCls}">${esc(race.surf)}${race.dir ? "・" + esc(race.dir) : ""} ${race.dist}m</span>
      <span class="badge-soft">馬場：${esc(race.cond || "良")}${race.wth ? " / " + esc(race.wth) : ""}</span>
      <span class="badge-soft">${race.horses.length}頭立て${race.time ? " · " + esc(race.time) + "発走" : ""}</span>
      ${race.prize ? `<span class="badge-soft">1着賞金 ${race.prize.toLocaleString()}万円</span>` : ""}
      ${babaChips.join("")}
    </div>`;

  const statusEl = document.getElementById("today-race-status");
  statusEl.textContent = isPreset
    ? `過去重賞プリセット表示中（${raceDate} ${jyoName}${race.rno}R）`
    : `JRA公式データ更新：${TODAY?.updated_at || "—"} ｜ ${jyoName}${race.rno}R（${race.horses.length}頭）を予測中`;

  renderQuickWeightGrid();
  renderRaceSimulation();
}

function renderQuickWeightGrid() {
  const grid = document.getElementById("quick-weight-grid");
  const ar = appState.activeRace;
  if (!ar) return;
  grid.hidden = !appState.showWeightGrid;
  if (!appState.showWeightGrid) return;

  grid.innerHTML = ar.race.horses.map(h => {
    const ov = appState.weightOverrides.get(h.u);
    const hw = ov?.hw ?? h.hw ?? "";
    const hwd = ov?.hwd ?? h.hwd ?? "";
    return `
      <div class="qw-item">
        <div class="qw-top">
          <span class="waku-pill w${h.w}">${h.u}</span>
          <span class="qw-name">${esc(h.name)}</span>
        </div>
        <div class="qw-inputs">
          <input type="number" min="360" max="620" step="2" placeholder="馬体重" data-qw-hw="${h.u}" value="${hw}" aria-label="${h.u}番 馬体重" />
          <input type="number" min="-30" max="30" step="2" placeholder="増減" data-qw-hwd="${h.u}" value="${hwd}" aria-label="${h.u}番 増減" />
        </div>
      </div>`;
  }).join("");

  grid.querySelectorAll("[data-qw-hw], [data-qw-hwd]").forEach(inp => {
    inp.oninput = () => {
      const u = Number(inp.dataset.qwHw || inp.dataset.qwHwd);
      const cur = appState.weightOverrides.get(u) || { hw: null, hwd: null };
      const val = inp.value === "" ? null : Number(inp.value);
      if (inp.dataset.qwHw) cur.hw = Number.isFinite(val) ? val : null;
      else cur.hwd = Number.isFinite(val) ? val : null;
      appState.weightOverrides.set(u, cur);
      renderRaceSimulation();
    };
  });
}

function renderRaceSimulation() {
  const ar = appState.activeRace;
  if (!ar || !MODEL) return;
  const { race, jyo } = ar;
  const surfCode = SURF_CODE[race.surf] ?? 0;
  const condCode = COND_CODE[appState.simCond] ?? 0;
  const gradeOrd = GRADE_ORD[race.grade] ?? 2;
  const biases = getCourseBiases(jyo, surfCode, race.dist);
  const raceCtx = [surfCode, race.dist, condCode, gradeOrd, ...biases];

  const entries = race.horses.map(h => {
    const ov = appState.weightOverrides.get(h.u);
    const hw = ov?.hw !== undefined ? ov.hw : h.hw;
    const hwd = ov?.hwd !== undefined ? ov.hwd : h.hwd;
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

  const pred = predictRace(MODEL, raceCtx, entries, snaps, true);
  const modeBadge = document.getElementById("race-model-mode");
  if (modeBadge) {
    modeBadge.textContent = pred.mode === "live"
      ? `馬体重反映（直前モード · ${pred.nTrees ? "残差GBDT " + pred.nTrees + "木" : "CondLogit"}）`
      : `出走表モード（${pred.nTrees ? "残差GBDT " + pred.nTrees + "木" : "CondLogit"}）`;
  }

  // Rank horses by predicted Win probability
  const rankedIdx = race.horses.map((_, i) => i).sort((a, b) => pred.win[b] - pred.win[a]);
  const rankOf = new Map();
  rankedIdx.forEach((idx, r) => rankOf.set(idx, r + 1));

  // Compute live EV for every runner
  const rows = race.horses.map((h, i) => {
    const winP = pred.win[i];
    const t2P = pred.top2[i];
    const t3P = pred.top3[i];
    const liveOdds = appState.oddsOverrides.has(h.u) ? appState.oddsOverrides.get(h.u) : h.odds;
    const ev = liveOdds != null && liveOdds > 0 ? winP * liveOdds * 100 : null;
    const sortedF = pred.factors[i].slice().sort((a, b) => Math.abs(b.val) - Math.abs(a.val));
    const ov = appState.weightOverrides.get(h.u);
    const hw = ov?.hw !== undefined ? ov.hw : h.hw;
    const hwd = ov?.hwd !== undefined ? ov.hwd : h.hwd;
    return { h, i, rank: rankOf.get(i), winP, t2P, t3P, liveOdds, ev, topFactors: sortedF.slice(0, 2), hw, hwd };
  });

  // Render Tactical Pace & Bias Panel
  renderRaceTactics(race, jyo, rows, pred, biases);
  // Render Finished-Race Review Card if official result exists
  renderRaceResultReview(race, rows, pred);

  // Sort table rows
  const displayRows = rows.slice();
  if (appState.raceSort === "prob") displayRows.sort((a, b) => b.winP - a.winP);
  else if (appState.raceSort === "uma") displayRows.sort((a, b) => a.h.u - b.h.u);
  else if (appState.raceSort === "ev") displayRows.sort((a, b) => (b.ev ?? -1) - (a.ev ?? -1));

  const markHtml = r => {
    if (r === 1) return `<span class="ai-mark mk-1" title="AI本命">◎</span>`;
    if (r === 2) return `<span class="ai-mark mk-2" title="AI対抗">○</span>`;
    if (r === 3) return `<span class="ai-mark mk-3" title="AI単穴">▲</span>`;
    if (r <= 5) return `<span class="ai-mark mk-4" title="AI連下">${r === 4 ? "△" : "☆"}</span>`;
    return `<span class="mono" style="color:var(--ink-3);font-size:11.5px;">${r}</span>`;
  };

  const maxWin = Math.max(0.05, ...rows.map(r => r.winP));
  document.getElementById("race-table-wrap").innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>印</th>
          <th>馬番</th>
          <th>馬名 / 騎手 / 血統 / 馬体重</th>
          <th class="r">AI 1着率</th>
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
          const wtTxt = r.hw != null ? `${r.hw}kg(${r.hwd >= 0 ? "+" : ""}${r.hwd ?? 0})` : "未発表";
          const evCls = r.ev == null ? "" : (r.ev >= 110 ? "ev-pos" : (r.ev >= 85 ? "ev-mid" : "ev-neg"));
          const fChips = r.topFactors.map(f => {
            const up = f.val >= 0;
            const shortLbl = f.label.split("・")[0];
            return `<span class="factor-chip-mini ${up ? "is-up" : "is-down"}">${esc(shortLbl)}${up ? "+" : ""}${f.val.toFixed(2)}</span>`;
          }).join("");
          return `
            <tr class="${r.rank <= 3 ? "race-row-top" : ""}">
              <td>${markHtml(r.rank)}</td>
              <td><span class="waku-pill w${h.w || 1}">${h.u}</span></td>
              <td>
                <div class="horse-main-cell">
                  <div class="horse-name-row">
                    <strong>${esc(h.name)}</strong>
                    <span style="font-size:11.5px;color:var(--ink-2);">${esc(h.sex)}${h.age} · ${h.wt ?? "—"}kg</span>
                    ${h.blk ? `<span class="factor-chip-mini">B</span>` : ""}
                    ${fChips}
                  </div>
                  <div class="horse-sub-row">
                    <span>騎手：<strong>${esc(h.j)}</strong></span>
                    ${h.sire ? `<span>父：${esc(h.sire)}</span>` : ""}
                    <span>${esc(h.t)}${h.st ? "(" + esc(h.st) + ")" : ""}</span>
                    <span class="num">体重：${esc(wtTxt)}</span>
                    ${h.pop ? `<span class="num">${h.pop}人気</span>` : ""}
                  </div>
                </div>
              </td>
              <td class="r num">
                <div class="prob-bar-wrap">
                  <div class="prob-bar-track"><div class="prob-bar-fill" style="width:${(r.winP / maxWin * 100).toFixed(0)}%;"></div></div>
                  <strong>${(r.winP * 100).toFixed(1)}%</strong>
                </div>
              </td>
              <td class="r num">${(r.t2P * 100).toFixed(1)}%</td>
              <td class="r num">${(r.t3P * 100).toFixed(1)}%</td>
              <td class="r num mono" style="color:var(--ink-2);">${formatOdds(r.winP)}</td>
              <td class="r num">
                <input type="number" step="0.1" min="1.0" class="odds-inline-input" data-horse-odds="${h.u}"
                  value="${r.liveOdds != null ? r.liveOdds : ""}" placeholder="オッズ" aria-label="${h.u}番 単勝オッズ" />
              </td>
              <td class="r num">
                ${r.ev != null ? `<span class="ev-badge ${evCls}">${r.ev.toFixed(0)}%</span>` : `<span style="color:var(--ink-3);">—</span>`}
              </td>
            </tr>`;
        }).join("")}
      </tbody>
    </table>`;

  // Wire inline odds EV inputs without losing focus
  document.querySelectorAll("[data-horse-odds]").forEach(inp => {
    inp.onchange = () => {
      const u = Number(inp.dataset.horseOdds);
      const v = inp.value === "" ? null : parseFloat(inp.value);
      if (v != null && Number.isFinite(v) && v >= 1) appState.oddsOverrides.set(u, v);
      else appState.oddsOverrides.delete(u);
      renderRaceSimulation();
    };
  });

  renderTicketGrids(race, pred);
}

function renderRaceTactics(race, jyo, rows, pred, biases) {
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

  const top1 = rows.slice().sort((a, b) => b.winP - a.winP)[0];
  const valuePicks = rows.filter(r => r.ev != null && r.ev >= 115 && r.winP >= 0.04).sort((a, b) => b.ev - a.ev).slice(0, 3);
  const alerts = [
    `<span class="alert-pill ${paceTone}">${paceLabel}（先行型 ${frontCount}頭）</span>`,
  ];
  if (top1.winP >= 0.28) {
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
    alerts.push(`<span class="alert-pill is-up">妙味EV馬：${valuePicks.map(v => `${v.h.u}番(EV${v.ev.toFixed(0)}%)`).join("・")}</span>`);
  }

  const c = courseById.get(jyo);
  panel.innerHTML = `
    <div class="section-heading" style="margin-bottom:0;">
      <h2>展開・ペース・妙味ポイント</h2>
      <span class="section-sub">${c ? esc(c.name) + "競馬場 · " + esc(c.note) : ""}</span>
    </div>
    <div class="tactics-alerts">${alerts.join("")}</div>
    <div class="tactics-grid">
      <div class="tactics-box">
        <div class="tactics-box-title">先行・逃げ勢力マップ（過去コーナー実績）</div>
        <div>${frontNames.length ? esc(frontNames.join(" / ")) : "明確な逃げ馬不在（スロー濃厚・先行抜け出し注意）"}</div>
      </div>
      <div class="tactics-box">
        <div class="tactics-box-title">AI期待値（+EV）＆ 穴馬レーダー</div>
        <div>${valuePicks.length
          ? valuePicks.map(v => `<strong>${v.h.u}番 ${esc(v.h.name)}</strong>（AI ${(v.winP * 100).toFixed(1)}% vs ${v.liveOdds}倍 → <strong class="is-up">EV ${v.ev.toFixed(0)}%</strong>）`).join(" ／ ")
          : "単勝オッズが未入力か、AI予測と市場オッズが概ね均衡しています（各馬のオッズ欄を編集してEV確認可）"}</div>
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
  const wRow = uToRow.get(podium[0].u);

  const triKey = `${podium[0].u}-${podium[1].u}-${podium[2].u}`;
  const triRank = pred.trifecta.findIndex(([a, b, c]) =>
    race.horses[a].u === podium[0].u && race.horses[b].u === podium[1].u && race.horses[c].u === podium[2].u
  ) + 1;

  const payChips = ["単勝", "馬連", "馬単", "3連複", "3連単"]
    .filter(k => payouts?.[k]?.length)
    .map(k => {
      const p = payouts[k][0];
      return `<span class="badge-soft num">${k} ${esc(p.c)} <strong>${p.p.toLocaleString()}円</strong>${p.pop ? ` (${p.pop}人気)` : ""}</span>`;
    }).join("");

  const hitBadge = wRow?.rank === 1
    ? `<span class="alert-pill is-up">AI本命 ◎ 的中！</span>`
    : (wRow?.rank <= 3
      ? `<span class="alert-pill is-teal">AI上位3頭（${wRow.rank}位評価）的中</span>`
      : `<span class="alert-pill is-warn">波乱決着（AI ${wRow?.rank ?? "—"}位評価）</span>`);

  card.innerHTML = `
    <div class="section-heading">
      <h2>確定結果 ＆ AIモデル答え合わせ</h2>
      ${hitBadge}
    </div>
    <div class="result-podium num">
      ${podium.map(p => `
        <span class="podium-item">
          <strong>${p.fin}着</strong>
          <span class="waku-pill w${p.w || 1}">${p.u}</span>
          <strong>${esc(p.name)}</strong>
          <span style="color:var(--ink-2);font-size:12px;">(${esc(p.j)}${p.pop ? ` · ${p.pop}人気` : ""})</span>
        </span>`).join("")}
    </div>
    <div class="result-payouts">${payChips}</div>
    <div class="result-model-check num">
      <div>1着馬 <strong>${podium[0].u}番 ${esc(podium[0].name)}</strong> の事前AI評価：<strong>${wRow?.rank ?? "—"}位</strong>（予測勝率 ${wRow ? (wRow.winP * 100).toFixed(1) : "—"}% / 複勝率 ${wRow ? (wRow.t3P * 100).toFixed(1) : "—"}%）</div>
      <div>3連単 <strong>${triKey}</strong> のAI順位：<strong>${triRank > 0 ? triRank + "位" : "圏外"}</strong>（全${pred.trifecta.length.toLocaleString()}通り中）</div>
    </div>`;
  card.hidden = false;
}

function renderTicketGrids(race, pred) {
  const horses = race.horses;
  const head = appState.trifectaHead;
  const tris = (head === "all"
    ? pred.trifecta
    : pred.trifecta.filter(([a]) => horses[a].u === Number(head))
  ).slice(0, 15);

  const renderTicketItem = (code, prob, key) => {
    const curOdds = appState.ticketOdds.get(key);
    const ev = curOdds != null ? prob * curOdds * 100 : null;
    const evCls = ev == null ? "" : (ev >= 100 ? "is-up" : "is-down");
    return `
      <div class="combo-item has-ev">
        <span class="combo-code mono">${esc(code)}</span>
        <span class="num">
          <span class="combo-prob">${(prob * 100).toFixed(2)}%</span>
          <span class="combo-odds">理論 ${formatOdds(prob)}倍</span>
        </span>
        <span class="ev-control ${ev != null && ev >= 100 ? "has-value" : ""}" style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-top:3px;">
          <input type="number" step="0.1" min="1" class="odds-inline-input" style="width:74px;min-height:26px;"
            data-ticket-key="${esc(key)}" data-ticket-prob="${prob}" value="${curOdds ?? ""}" placeholder="実オッズ" />
          <output class="num ${evCls}" style="font-size:11.5px;font-weight:800;">${ev != null ? `EV ${ev.toFixed(0)}%` : ""}</output>
        </span>
      </div>`;
  };

  document.getElementById("race-trifecta-grid").innerHTML = tris
    .map(([a, b, c, p]) => {
      const code = `${horses[a].u}-${horses[b].u}-${horses[c].u}`;
      return renderTicketItem(code, p, `3t:${code}`);
    }).join("");

  let secList = [];
  if (appState.secondaryTicket === "quinella") {
    secList = pred.quinella.slice(0, 12).map(([a, b, p]) => {
      const pair = [horses[a].u, horses[b].u].sort((x, y) => x - y);
      return [`${pair[0]}-${pair[1]}`, p, `q:${pair[0]}-${pair[1]}`];
    });
  } else if (appState.secondaryTicket === "exacta") {
    secList = pred.exacta.slice(0, 12).map(([a, b, p]) => {
      const code = `${horses[a].u}→${horses[b].u}`;
      return [code, p, `ex:${code}`];
    });
  } else {
    secList = pred.trio.slice(0, 12).map(([a, b, c, p]) => {
      const tri = [horses[a].u, horses[b].u, horses[c].u].sort((x, y) => x - y);
      const code = `${tri[0]}-${tri[1]}-${tri[2]}`;
      return [code, p, `3f:${code}`];
    });
  }
  document.getElementById("race-secondary-grid").innerHTML = secList
    .map(([code, p, key]) => renderTicketItem(code, p, key)).join("");

  document.querySelectorAll("[data-ticket-key]").forEach(inp => {
    inp.oninput = () => {
      const key = inp.dataset.ticketKey;
      const prob = parseFloat(inp.dataset.ticketProb);
      const val = inp.value === "" ? null : parseFloat(inp.value);
      const out = inp.nextElementSibling;
      const box = inp.parentElement;
      if (val != null && Number.isFinite(val) && val >= 1) {
        appState.ticketOdds.set(key, val);
        const ev = prob * val * 100;
        out.textContent = `EV ${ev.toFixed(0)}%`;
        out.className = `num ${ev >= 100 ? "is-up" : "is-down"}`;
        box.classList.toggle("has-value", ev >= 100);
      } else {
        appState.ticketOdds.delete(key);
        out.textContent = "";
        box.classList.remove("has-value");
      }
    };
  });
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
    tr.onclick = () => {
      appState.jyo = tr.dataset.hmJyo;
      document.getElementById("course-select").value = appState.jyo;
      renderWakuButtons();
      renderSinglePrediction();
      switchView("predict");
      showToast(`${JYO_NAMES[appState.jyo]}競馬場を勝率即時予測にセットしました`);
    };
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
    tr.onclick = () => {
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
    };
  });

  document.querySelectorAll("#rank-table-wrap [data-rk-sire]").forEach(tr => {
    tr.onclick = () => {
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
    };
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
  const h = document.getElementById("eval-heading");
  if (h) h.textContent = `ゼロリーク未来検証（オッズ不使用 / ${test_races.toLocaleString()}R）`;

  const labels = [
    ["baseline_gate", "枠順・頭数・コースのみ"],
    ["jockey_trainer_sire", "＋騎手・調教師・血統"],
    ["horse_form_speed", "＋馬近走・着差・上がり・スピード"],
    ["pre_linear", "出走表 CondLogit（相対＋展開）"],
    ["pre_deployed", "出走表 採用モデル（＋残差GBDT）"],
    ["live_deployed", "直前馬体重 採用モデル（＋残差GBDT）"],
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
  const roll = hist.rolling || {};
  const engName = e => (e === "hybrid_d3" ? "CondLogit＋残差GBDT(d3)"
    : (e === "hybrid_d3_reg" ? "CondLogit＋強正則化GBDT" : "CondLogit線形"));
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
        <div class="section-sub">毎週末GitHub ActionsでJRA公式データを自動蓄積・Champion/Challenger検証ゲートで劣化防止しながら自動再学習</div>
      </div>
      <span class="alert-pill ${promo.promoted !== false ? "is-up" : "is-warn"}">v${hist.model_version ?? 1} · ${promo.promoted !== false ? "自動昇格済" : "Champion維持"}</span>
    </div>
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
    <div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>開催日</th><th class="r">対象R</th><th class="r">本命1着（直前/出走表）</th><th class="r">上位3頭内1着</th><th class="r">1着AUC</th><th class="r">3連単LL</th></tr></thead>
        <tbody class="num">${recentRows}</tbody>
      </table>
    </div>`;
  card.hidden = false;
}

/* ---------- Autocomplete, Navigation, Theme & URL Sync ---------- */
function selectMainJockey(jid) {
  const j = jockeyById.get(jid);
  if (!j) return;
  appState.jockeyId = j.id;
  document.getElementById("jockey-input").value = `${j.name}（${j.w}勝 / ${j.wp.toFixed(1)}%）`;
  renderSinglePrediction();
}

function attachJockeyAutocomplete() {
  const inp = document.getElementById("jockey-input");
  const listEl = document.getElementById("jockey-ac-list");

  const showMatches = q => {
    const nq = normSearch(q);
    const hits = nq
      ? jockeySearch.filter(x => x.hay.includes(nq)).slice(0, 12)
      : jockeySearch.slice(0, 12);
    if (!hits.length) {
      listEl.classList.remove("is-open");
      return;
    }
    listEl.innerHTML = hits.map(h => `
      <div class="ac-item" role="option" data-ac-jid="${esc(h.id)}">
        <span class="ac-main"><strong>${esc(h.name)}</strong></span>
        <span class="ac-meta num">${h.w}勝 · 勝率${h.wp.toFixed(1)}% · 複勝${h.t3p.toFixed(0)}%</span>
      </div>`).join("");
    listEl.classList.add("is-open");
    inp.setAttribute("aria-expanded", "true");
    listEl.querySelectorAll("[data-ac-jid]").forEach(item => {
      item.onmousedown = e => {
        e.preventDefault();
        selectMainJockey(item.dataset.acJid);
        listEl.classList.remove("is-open");
        inp.setAttribute("aria-expanded", "false");
      };
    });
  };

  inp.onfocus = () => { inp.select(); showMatches(""); };
  inp.oninput = () => showMatches(inp.value);
  inp.onblur = () => setTimeout(() => {
    listEl.classList.remove("is-open");
    inp.setAttribute("aria-expanded", "false");
  }, 150);
}

function switchView(viewName) {
  appState.view = viewName;
  document.querySelectorAll(".view-panel").forEach(p => {
    p.classList.toggle("is-active", p.id === `view-${viewName}`);
  });
  document.querySelectorAll(".nav-btn").forEach(btn => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function syncUrl() {
  const url = new URL(window.location.href);
  if (appState.jockeyId) url.searchParams.set("j", appState.jockeyId);
  url.searchParams.set("c", appState.jyo);
  url.searchParams.set("sf", appState.surface === "ダート" ? "d" : "t");
  url.searchParams.set("d", String(appState.dist));
  url.searchParams.set("w", String(appState.waku));
  window.history.replaceState(null, "", url.toString());
}

function readInitialUrl() {
  const p = new URLSearchParams(window.location.search);
  const j = p.get("j");
  const c = p.get("c");
  const sf = p.get("sf");
  const d = Number(p.get("d"));
  const w = Number(p.get("w"));
  if (j && jockeyById.has(j)) appState.jockeyId = j;
  if (c && courseById.has(c.padStart(2, "0"))) appState.jyo = c.padStart(2, "0");
  if (sf === "d") appState.surface = "ダート";
  if ([1200, 1400, 1600, 1800, 2000, 2200, 2400].includes(d)) appState.dist = d;
  if (w >= 1 && w <= 8) appState.waku = w;
}

function initTheme() {
  const saved = localStorage.getItem("turfrate_theme");
  const dark = saved ? saved === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(dark);
  document.getElementById("theme-toggle").onclick = () => {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    applyTheme(!isDark);
    localStorage.setItem("turfrate_theme", !isDark ? "dark" : "light");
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

/* ---------- Bootstrap ---------- */
async function init() {
  initTheme();
  try {
    const optional = async name => {
      try {
        const r = await fetch(`./data/${name}.json`);
        return r.ok ? await r.json() : null;
      } catch {
        return null;
      }
    };

    const [data, model, report, hist, today] = await Promise.all([
      optional("jra_data"),
      optional("model_params"),
      optional("model_eval"),
      optional("eval_history"),
      optional("today_races"),
    ]);
    if (!data) throw new Error("jra_data.json が見つかりません");

    DATA = data;
    MODEL = model;
    EVALUATION = report;
    EVAL_HISTORY = hist;
    TODAY = today;

    DATA.courses.forEach(c => courseById.set(c.jyo, c));
    DATA.jockeys.forEach(j => {
      jockeyById.set(j.id, j);
      jockeySearch.push({ ...j, hay: `${j.id}|${normSearch(j.name)}` });
    });
    (DATA.sires || []).forEach(s => sireByName.set(s.name, s));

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
    const initJ = jockeyById.get(appState.jockeyId) || DATA.jockeys[0];
    appState.jockeyId = initJ.id;
    document.getElementById("jockey-input").value = `${initJ.name}（${initJ.w}勝 / ${initJ.wp.toFixed(1)}%）`;

    // Quick chips for top 6 jockeys & 5 major courses
    document.getElementById("quick-jockeys").innerHTML = DATA.jockeys.slice(0, 6).map(j =>
      `<button type="button" class="chip-btn" data-qj="${esc(j.id)}">${esc(j.name)}</button>`
    ).join("");
    document.querySelectorAll("[data-qj]").forEach(b => { b.onclick = () => selectMainJockey(b.dataset.qj); });

    document.getElementById("quick-courses").innerHTML = ["05", "06", "08", "09", "07", "04"].map(jyo =>
      `<button type="button" class="chip-btn" data-qc="${jyo}">${esc(JYO_NAMES[jyo])}</button>`
    ).join("");
    document.querySelectorAll("[data-qc]").forEach(b => {
      b.onclick = () => {
        appState.jyo = b.dataset.qc;
        courseSel.value = appState.jyo;
        renderWakuButtons();
        renderSinglePrediction();
      };
    });

    // Wire Navigation & Controls
    document.querySelectorAll(".nav-btn").forEach(btn => { btn.onclick = () => switchView(btn.dataset.view); });
    document.getElementById("brand-home").onclick = e => { e.preventDefault(); switchView("predict"); };
    document.getElementById("go-today-races").onclick = () => switchView("race");

    attachJockeyAutocomplete();
    document.getElementById("jockey-clear").onclick = () => {
      const inp = document.getElementById("jockey-input");
      inp.value = "";
      inp.focus();
    };
    courseSel.onchange = e => { appState.jyo = e.target.value; renderWakuButtons(); renderSinglePrediction(); };
    document.getElementById("surface-select").onchange = e => { appState.surface = e.target.value; renderWakuButtons(); renderSinglePrediction(); };
    document.getElementById("dist-select").onchange = e => { appState.dist = Number(e.target.value); renderSinglePrediction(); };
    document.getElementById("sire-select").onchange = e => { appState.sireName = e.target.value; renderSinglePrediction(); };
    document.getElementById("cond-select").onchange = e => { appState.cond = e.target.value; renderSinglePrediction(); };
    document.getElementById("style-select").onchange = e => { appState.style = e.target.value; renderSinglePrediction(); };
    document.getElementById("form-select").onchange = e => { appState.form = e.target.value; renderSinglePrediction(); };
    document.getElementById("field-select").onchange = e => { appState.fieldSize = Number(e.target.value); renderSinglePrediction(); };

    document.querySelectorAll("[data-jtab]").forEach(btn => {
      btn.onclick = () => {
        appState.jockeyTab = btn.dataset.jtab;
        document.querySelectorAll("[data-jtab]").forEach(b => b.classList.toggle("is-active", b === btn));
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

    // View 2 controls
    document.getElementById("sim-cond-select").onchange = e => {
      appState.simCond = e.target.value;
      renderRaceSimulation();
    };
    document.getElementById("toggle-weights-btn").onclick = () => {
      appState.showWeightGrid = !appState.showWeightGrid;
      renderQuickWeightGrid();
    };
    document.getElementById("reset-race-overrides-btn").onclick = () => {
      if (!appState.activeRace) return;
      appState.simCond = appState.activeRace.race.cond || "良";
      document.getElementById("sim-cond-select").value = appState.simCond;
      appState.weightOverrides.clear();
      appState.oddsOverrides.clear();
      renderQuickWeightGrid();
      renderRaceSimulation();
      showToast("JRA公式の値にリセットしました");
    };
    document.querySelectorAll("[data-rsort]").forEach(btn => {
      btn.onclick = () => {
        appState.raceSort = btn.dataset.rsort;
        document.querySelectorAll("[data-rsort]").forEach(b => b.classList.toggle("is-active", b === btn));
        renderRaceSimulation();
      };
    });
    document.getElementById("trifecta-head-filter").onchange = e => {
      appState.trifectaHead = e.target.value;
      if (appState.activeRace) renderRaceSimulation();
    };
    document.querySelectorAll("[data-ticket]").forEach(btn => {
      btn.onclick = () => {
        appState.secondaryTicket = btn.dataset.ticket;
        document.querySelectorAll("[data-ticket]").forEach(b => b.classList.toggle("is-active", b === btn));
        if (appState.activeRace) renderRaceSimulation();
      };
    });

    // View 3 & 4 controls
    ["hm-metric", "hm-sort"].forEach(id => { document.getElementById(id).onchange = renderCoursesHeatmap; });
    document.getElementById("rank-select").onchange = renderRankings;

    // Initial Renders
    refreshDataLabels();
    renderWakuButtons();
    renderSinglePrediction();
    initTodayRaceSelector();
    renderCoursesHeatmap();
    renderRankings();
    renderStaticAnalytics();
    renderEvaluation();
    renderAutoLoopDashboard();

    document.getElementById("loading-state").hidden = true;
    document.getElementById("app-root").hidden = false;
  } catch (err) {
    const el = document.getElementById("loading-state");
    el.hidden = false;
    el.innerHTML = `<span style="color:var(--down);">データの読み込みに失敗しました (${esc(err.message)})。ページを再読み込みしてください。</span>`;
  }
}

document.addEventListener("DOMContentLoaded", init);
