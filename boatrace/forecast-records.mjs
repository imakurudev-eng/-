import { publicRevision } from "./public-version.mjs?v=1";
const repository = "https://github.com/imakurudev-eng/-";
const jra = new URLSearchParams(globalThis.location?.search).get("app") === "jra";
const app = jra ? "jra" : "boatrace";
const detailCache = new Map();
const DETAIL_DAYS = 3;
const raw = "https://raw.githubusercontent.com/imakurudev-eng/-/";
let snapshot = null;
const venues = (jra
  ? "札幌 函館 福島 新潟 東京 中山 中京 京都 阪神 小倉"
  : "桐生 戸田 江戸川 平和島 多摩川 浜名湖 蒲郡 常滑 津 三国 びわこ 住之江 尼崎 鳴門 丸亀 児島 宮島 徳山 下関 若松 芦屋 福岡 唐津 大村"
).split(" ");
const reasons = {
  late: "予想時刻を超過",
  feed_unavailable: "体重配信の取得失敗",
  scratched: "取消・除外",
  already_finished: "取得時に結果確定済み",
  invalid_card: "出走情報の不足・不一致",
  history: "履歴の時点を確認できず",
  version_mismatch: "公開データの版が不一致",
  proof_missing: "記録時刻を確認できず",
  record_late: "記録完了が期限後",
  no_history: "選手履歴なし",
  no_score: "番組表の予想なし",
  not_yet_recorded: "記録待ち",
  capture_failed: "記録処理エラー",
  before_launch: "記録開始前",
  unknown: "理由の記録なし",
};
const reason = key => reasons[key] || reasons.unknown;
const byId = id => document.getElementById("records-" + id);
const count = n => n.toLocaleString("ja-JP") + "R";
const yen = n => n.toLocaleString("ja-JP") + "円";
const signedYen = n => (n > 0 ? "+" : "") + n.toLocaleString("ja-JP") + "円";
const netClass = n => n > 0 ? "is-up" : (n < 0 ? "is-down" : "");
const rate = (n, total) => total > 0 ? (100 * n / total).toFixed(2) + "%" : "集計待ち";
const formatter = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
});
const jst = value => formatter.format(new Date(value));
let days = [], detailRequest = 0;

function add(parent, tag, text, cls) {
  const el = document.createElement(tag);
  el.textContent = text;
  if (cls) el.className = cls;
  parent.append(el);
  return el;
}

function addExternalLink(parent, text, href) {
  const a = add(parent, "a", text);
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function valueRow(parent, label, value, cls = "") {
  const row = add(parent, "div", "", "value-row " + cls);
  add(row, "span", label);
  add(row, "strong", value);
}

async function get(name) {
  // The day detail and the summary must come from the same publication.
  const index = name === "index.json";
  if (index) snapshot = await publicRevision("race-records");
  const request = version => fetch(raw + version + "/" + app + "/" + name,
    { signal: AbortSignal.timeout(10000), cache: version === "race-records" ? "no-store" : "default" });
  let response;
  if (snapshot) {
    try { response = await request(snapshot); } catch { /* allow fallback on first load */ }
    if (!response?.ok && !index) throw new Error("snapshot unavailable");
    if (!response?.ok) snapshot = null;
  }
  if (!snapshot) response = await request("race-records");
  if (!response.ok) throw new Error("data unavailable");
  return response.json();
}

export function filterDays(allDays, period, now = Date.now()) {
  const today = now + 9 * 3600000;
  const end = new Date(today).toISOString().slice(0, 10);
  const start = period === "all" ? ""
    : new Date(today - (Number(period) - 1) * 86400000).toISOString().slice(0, 10);
  return allDays.filter(d => d.day >= start && d.day <= end).sort((a, b) => b.day.localeCompare(a.day));
}

const merge = (a, b) => Object.fromEntries(Object.keys({ ...a, ...b }).map(key =>
  [key, typeof (a[key] ?? b[key]) === "object" ? merge(a[key] ?? {}, b[key] ?? {}) : (a[key] ?? 0) + (b[key] ?? 0)]));

/**
 * One row per day. The ledger files a JRA record under "reference" when the racecard printed no closing time,
 * which is always. Records end 15 minutes before the start and JRA stops sales 1-2 minutes before it, so both count.
 */
export function dayTotal(day) {
  const rows = [day.official, day.reference].filter(row => row?.recorded);
  return rows.length > 1 ? merge(...rows) : rows[0] ?? day.official;
}

export function aggregate(rows) {
  const totals = { recorded: 0, graded: 0, win: 0, top15: 0, stake: 0, confirmed_return: 0,
    pending: 0, missing_pay: 0, field_changed: 0, special_result: 0, cancelled: 0, pre: 0, live: 0 };
  const comparison = { hits: 0, races: 0, mass: 0 };
  let scoredDays = 0;
  for (const row of rows) {
    for (const key of Object.keys(totals)) totals[key] += row[key] ?? 0;
    if (!row.graded) continue;
    scoredDays++;
    // Older ledgers have no mass. Use a matched set for both sides of this comparison.
    if (Number.isFinite(row.predicted_mass)) {
      comparison.hits += row.top15;
      comparison.races += row.graded;
      comparison.mass += row.predicted_mass;
    }
  }
  return { ...totals, scoredDays, comparison };
}

export function coverage(selected) {
  const counts = { target: 0, recorded: 0, unavailable: 0, reasons: {} };
  for (const day of selected) {
    // A late launch after the final race never had a chance to record that card.
    const { recorded } = dayTotal(day);
    counts.target += day.target - (day.reasons?.before_launch || 0);
    counts.recorded += recorded;
    counts.unavailable += day.weight_feed_unavailable ?? 0;
    let missing = day.target - recorded;
    for (const [key, n] of Object.entries(day.reasons ?? {})) {
      if (key !== "before_launch") counts.reasons[key] = (counts.reasons[key] || 0) + n;
      missing -= n;
    }
    if (missing > 0) counts.reasons.unknown = (counts.reasons.unknown || 0) + missing;
  }
  return counts;
}

export function settledAggregate(selected) {
  const settledDays = selected.filter(d => {
    const r = dayTotal(d);
    return r.graded > 0 && (r.pending ?? 0) === 0 && (r.missing_pay ?? 0) === 0;
  });
  const totals = aggregate(settledDays.map(dayTotal));
  return {
    ...totals,
    days: settledDays.length,
    from: settledDays.length ? settledDays.at(-1).day : null,
    to: settledDays.length ? settledDays[0].day : null,
  };
}

export function filterDayRaces(races, { venue = "", state = "" } = {}) {
  return (races || []).filter(row => {
    if (venue && row.forecast?.venue !== venue) return false;
    if (!state) return true;
    if (state === "hit") return row.result?.status === "graded" && Boolean(row.result?.rank);
    return row.result?.status === state;
  });
}

export function summarizeDayRaces(races) {
  const out = { recorded: 0, graded: 0, top15: 0, win: 0, pending: 0, cancelled: 0, missingPay: 0, stake: 0, confirmedReturn: 0 };
  for (const row of races || []) {
    out.recorded++;
    const r = row.result || {};
    if (r.status === "pending") {
      out.pending++;
      continue;
    }
    if (r.status === "cancelled") out.cancelled++;
    if (r.status !== "graded") continue;
    out.graded++;
    if (r.rank) out.top15++;
    const winner = String(r.actual || "").split("-")[0];
    if (r.win === true || (r.win == null && winner && String(row.forecast?.top1?.[0]) === winner)) out.win++;
    out.stake += 1500;
    const ret = typeof r.return === "number" && Number.isFinite(r.return)
      ? r.return
      : (r.rank
          ? (typeof r.official_pay === "number" && Number.isFinite(r.official_pay) ? r.official_pay : null)
          : (r.return === null ? null : 0));
    if (ret === null) {
      out.missingPay++;
    } else {
      out.confirmedReturn += ret;
    }
  }
  return out;
}

export function summarizeDailyTrend(selected) {
  const rows = [];
  for (const d of selected || []) {
    const r = dayTotal(d);
    if (!r?.recorded) continue;
    const graded = r.graded ?? 0;
    const pending = r.pending ?? 0;
    const missingPay = r.missing_pay ?? 0;
    const stake = r.stake ?? 0;
    const confirmedReturn = r.confirmed_return ?? 0;
    rows.push({
      day: d.day,
      recorded: r.recorded,
      graded,
      pending,
      missingPay,
      win: r.win ?? 0,
      top15: r.top15 ?? 0,
      stake,
      confirmedReturn,
      predictedMass: Number.isFinite(r.predicted_mass) ? r.predicted_mass : null,
      settled: graded > 0 && pending === 0 && missingPay === 0 && stake > 0,
    });
  }
  return rows;
}

export function summarizeDayByVenue(races) {
  const grouped = new Map();
  for (const row of races || []) {
    const v = row?.forecast?.venue;
    if (!v) continue;
    if (!grouped.has(v)) grouped.set(v, []);
    grouped.get(v).push(row);
  }
  return [...grouped.entries()]
    .sort((a, b) => Number(a[0]) - Number(b[0]) || a[0].localeCompare(b[0]))
    .map(([venue, list]) => ({ venue, ...summarizeDayRaces(list) }));
}

export function coverageHeadline(overall, isJra = false) {
  return (isJra ? "締切前の記録 " : "全記録 ") + overall.recorded.toLocaleString("ja-JP") + " / " + count(overall.target)
    + (overall.target ? "（" + rate(overall.recorded, overall.target) + "）" : "");
}

function renderCoverage(selected, totals) {
  const overall = coverage(selected);
  const missing = overall.target - overall.recorded;
  byId("coverage").textContent = coverageHeadline(overall, jra);
  const counts = byId("counts");
  counts.replaceChildren();
  valueRow(counts, "未記録", count(missing));
  const notes = byId("reasons");
  notes.replaceChildren();
  if (missing > 0) {
    const list = Object.entries(overall.reasons).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
    add(notes, "p", "未記録の内訳　" + list.map(([key, n]) => reason(key) + " " + count(n)).join(" ／ "));
  }
  const before = selected.reduce((n, d) => n + (d.reasons?.before_launch || 0), 0);
  if (before) add(notes, "p", "記録開始前の " + count(before) + " は記録率の対象外です。");
  if (overall.unavailable) add(notes, "p", "記録済みのうち体重配信の取得失敗　" + count(overall.unavailable));
  if (totals.recorded) {
    const labels = [["pending", "結果待ち"], ["missing_pay", "払戻未確認"],
      ["field_changed", "出走・発走変更"], ["special_result", "同着・返還等"],
      ["cancelled", "中止"]];
    const status = ["照合完了 " + count(totals.graded)];
    for (const [key, label] of labels) if (totals[key]) status.push(label + " " + count(totals[key]));
    add(notes, "p", status.join(" ／ "));
    if (totals.field_changed + totals.special_result + totals.cancelled) {
      add(notes, "p", "出走・発走変更、同着・返還等、中止は的中率と収支の対象外です。");
    }
  }
}

function renderAccuracy(total) {
  const pendingNote = total.pending > 0 && total.graded > 0 ? "（結果待ち " + count(total.pending) + " 除く）" : "";
  byId("sample").textContent = total.scoredDays + "開催日・照合済み " + count(total.graded) + pendingNote;
  const rates = byId("rates");
  rates.replaceChildren();
  for (const [label, hits] of [["3連単 TOP15", total.top15], ["単勝 1位", total.win]]) {
    const item = add(rates, "div", "");
    add(item, "span", label);
    add(item, "strong", rate(hits, total.graded));
    if (total.graded) add(item, "span", hits.toLocaleString("ja-JP") + " / " + count(total.graded) + " 的中");
  }
  const panel = byId("calibration");
  panel.replaceChildren();
  const { mass, hits, races } = total.comparison;
  panel.hidden = !races;
  if (!races) return;
  const diff = Number(((hits - mass) / races * 100).toFixed(2));
  add(panel, "h3", "TOP15の予測と結果　同じ " + count(races) + " で比較");
  for (const [label, n] of [["平均予測確率", mass], ["実際の的中率", hits]]) {
    const row = add(panel, "div", "", "comparison");
    add(row, "span", label);
    const bar = add(row, "div", "", "bar");
    add(bar, "div", "").style.width = Math.min(100, 100 * n / races) + "%";
    add(row, "strong", rate(n, races));
  }
  add(panel, "p", "実測 − 予測　" + (diff > 0 ? "+" : "") + diff.toFixed(2) + "ポイント");
}

function renderMoney(total, settled) {
  const panel = byId("returns");
  panel.replaceChildren();
  const pending = total.pending > 0 || total.missing_pay > 0;
  if (pending && settled && settled.stake > 0) {
    const net = settled.confirmed_return - settled.stake;
    const span = settled.from === settled.to ? settled.to : settled.from + " 〜 " + settled.to;
    add(panel, "p", "確定日集計（" + span + "・" + settled.days + "開催日 " + count(settled.graded) + "）", "settled-scope");
    valueRow(panel, "回収率（確定日分）", rate(settled.confirmed_return, settled.stake), "roi");
    valueRow(panel, "購入想定額（確定日分）", yen(settled.stake));
    valueRow(panel, "払戻総額（確定日分）", yen(settled.confirmed_return));
    valueRow(panel, "差引収支（確定日分）", signedYen(net), netClass(net));
    const unresolved = [];
    if (total.pending) unresolved.push("結果待ち " + count(total.pending));
    if (total.missing_pay) unresolved.push("払戻未確認 " + count(total.missing_pay));
    add(panel, "p", "未確定分（" + unresolved.join("・") + "）は全レースの結果・払戻が確定した開催日から合算します。");
    return;
  }
  const hold = pending ? "未確定" : !total.stake ? "集計待ち" : "";
  const net = total.confirmed_return - total.stake;
  valueRow(panel, "回収率", hold || rate(total.confirmed_return, total.stake), "roi");
  valueRow(panel, "照合済みの購入想定額", total.stake ? yen(total.stake) : "集計待ち");
  valueRow(panel, "払戻総額", hold || yen(total.confirmed_return));
  valueRow(panel, "差引収支", hold || signedYen(net), hold ? "" : netClass(net));
  if (pending) add(panel, "p", "結果と払戻の確認がすべて済むと収支が確定します。");
}

function renderModes(rows, totals) {
  byId("breakdown").hidden = !jra || !totals.recorded;
  if (byId("breakdown").hidden) return;
  const parent = byId("modes");
  parent.replaceChildren();
  const table = add(parent, "table", "");
  const head = table.createTHead().insertRow();
  for (const text of ["入力条件", "記録", "照合", "単勝1位", "TOP15"]) add(head, "th", text).scope = "col";
  const body = table.createTBody();
  let grouped = 0;
  for (const [key, label] of [["pre", "出馬表"], ["live", "全頭反映"]]) {
    const records = rows.map(row => row.modes?.[key]).filter(Boolean);
    const t = aggregate(records);
    grouped += t.graded;
    const tr = body.insertRow();
    add(tr, "th", label).scope = "row";
    add(tr, "td", count(totals[key]));
    add(tr, "td", count(t.graded));
    add(tr, "td", t.graded ? rate(t.win, t.graded) : "—");
    add(tr, "td", t.graded ? rate(t.top15, t.graded) : "—");
  }
  if (grouped < totals.graded) add(parent, "p", "内訳の照合と的中率は、入力条件別に集計を始めてからの記録を使用しています。");
  add(parent, "p", "各行の対象レースが異なるため、的中率の差には出走条件の違いも含まれます。");
}

export function aggregateBlendComparison(selected) {
  const matched = (selected || []).filter(d => d?.blend_compare?.blend?.recorded > 0);
  if (!matched.length) {
    return {
      days: 0,
      withOdds: 0,
      v3: aggregate([]),
      blend: aggregate([]),
      settled: { days: 0, v3: aggregate([]), blend: aggregate([]) },
    };
  }
  const v3 = aggregate(matched.map(d => d.blend_compare.v3 || {}));
  const blend = aggregate(matched.map(d => d.blend_compare.blend || {}));
  const withOdds = matched.reduce((s, d) => s + (d.blend_compare.with_odds ?? 0), 0);
  const settledDays = matched.filter(d => {
    const b = d.blend_compare.blend || {};
    return b.graded > 0 && (b.pending ?? 0) === 0 && (b.missing_pay ?? 0) === 0;
  });
  return {
    days: matched.length,
    withOdds,
    v3,
    blend,
    settled: {
      days: settledDays.length,
      v3: aggregate(settledDays.map(d => d.blend_compare.v3 || {})),
      blend: aggregate(settledDays.map(d => d.blend_compare.blend || {})),
    },
  };
}

function renderBlendComparison(selected) {
  const section = byId("blend-compare");
  if (!section) return;
  const cmp = jra ? aggregateBlendComparison(selected) : null;
  section.hidden = !jra || !cmp?.blend?.recorded;
  if (section.hidden) return;
  const scope = byId("blend-scope");
  if (scope) {
    scope.textContent = cmp.days + "開催日・同一 " + count(cmp.blend.recorded)
      + (cmp.withOdds ? "（うち発走前オッズあり " + count(cmp.withOdds) + "）" : "");
  }
  const parent = byId("blend-table");
  parent.replaceChildren();
  const table = add(parent, "table", "");
  const head = table.createTHead().insertRow();
  for (const text of ["計算方法", "照合", "単勝1位", "TOP15", "TOP15回収率"]) {
    add(head, "th", text).scope = "col";
  }
  const body = table.createTBody();
  const hasPending = cmp.blend.pending > 0 || cmp.blend.missing_pay > 0;
  const rowsSpec = [
    ["オッズ込み（標準）", cmp.blend, cmp.settled.blend],
    ["AIだけ（v3）", cmp.v3, cmp.settled.v3],
  ];
  for (const [label, allRow, settledRow] of rowsSpec) {
    const tr = body.insertRow();
    add(tr, "th", label).scope = "row";
    add(tr, "td", count(allRow.graded));
    add(tr, "td", allRow.graded ? rate(allRow.win, allRow.graded) : "—");
    add(tr, "td", allRow.graded ? rate(allRow.top15, allRow.graded) : "—");
    const roiCell = hasPending
      ? (settledRow.stake > 0 ? rate(settledRow.confirmed_return, settledRow.stake) + "*" : "未確定")
      : (allRow.stake > 0 ? rate(allRow.confirmed_return, allRow.stake) : "—");
    add(tr, "td", roiCell);
  }
  add(parent, "p", "「オッズ込み」の記録があるレースだけを対象に、同じレースで並べて比較しています。上段の公式予想実績はこれまでどおり TURFRATE v3 単体の集計です。"
    + (hasPending && cmp.settled.days > 0 ? "（* 回収率は確定日分のみ）" : ""));
}

let lastTrendRows = [];

function renderDailyTrendTable() {
  const panel = byId("trend-panel");
  const wrap = byId("trend-wrap");
  if (!panel || !wrap) return;
  if (!panel.open) {
    if (wrap.childElementCount) wrap.replaceChildren();
    return;
  }
  wrap.replaceChildren();
  if (!lastTrendRows.length) return;
  const table = add(wrap, "table", "", "trend-table");
  const head = table.createTHead().insertRow();
  for (const label of ["開催日", "照合", "単勝1位", "TOP15", "回収率", "差引収支"]) {
    add(head, "th", label).scope = "col";
  }
  const body = table.createTBody();
  for (const row of lastTrendRows) {
    const tr = body.insertRow();
    const dayCell = tr.insertCell();
    const btn = add(dayCell, "button", row.day, "trend-day-btn");
    btn.type = "button";
    btn.dataset.trendDay = row.day;
    add(tr, "td", count(row.graded) + (row.pending ? "（待" + row.pending + "）" : ""));
    add(tr, "td", row.graded ? rate(row.win, row.graded) : "—");
    add(tr, "td", row.graded ? rate(row.top15, row.graded) : "—");
    if (row.settled) {
      const net = row.confirmedReturn - row.stake;
      const cls = netClass(net);
      add(tr, "td", rate(row.confirmedReturn, row.stake), cls);
      add(tr, "td", signedYen(net), cls);
    } else {
      add(tr, "td", row.graded ? "未確定" : "—");
      add(tr, "td", row.graded ? "未確定" : "—");
    }
  }
}

function renderDailyTrend(selected) {
  const panel = byId("trend-panel");
  const scope = byId("trend-scope");
  const wrap = byId("trend-wrap");
  if (!panel) return;
  lastTrendRows = summarizeDailyTrend(selected);
  panel.hidden = lastTrendRows.length < 2;
  if (panel.hidden) {
    panel.open = false;
    if (wrap?.childElementCount) wrap.replaceChildren();
    return;
  }
  const settledCount = lastTrendRows.filter(r => r.settled).length;
  if (scope) {
    scope.textContent = lastTrendRows.length + "開催日（確定 " + settledCount + "日）";
  }
  renderDailyTrendTable();
}

function renderPeriod() {
  const selected = filterDays(days, byId("period").value);
  const rows = selected.map(dayTotal);
  const totals = aggregate(rows);
  const settled = settledAggregate(selected);
  byId("basis").textContent = jra
    ? "発走予定15分前までに保存した標準予想を集計します。JRAの発売締切は発走予定の1〜2分前なので、どれも締切前の記録です。"
    : "締切予定10分前までに保存した、枠なり・展示なしの出走表予想を集計します。";
  const first = selected.length > 1 ? selected.at(-1).day + " 〜 " : "";
  byId("status").textContent = selected.length
    ? first + selected[0].day + "　" + selected.length + "開催日（日本時間）"
    : "この期間は記録の集計待ちです。";
  byId("metrics").hidden = !selected.length;
  renderCoverage(selected, totals);
  byId("score").hidden = !totals.recorded;
  renderAccuracy(totals);
  renderMoney(totals, settled);
  renderModes(rows, totals);
  renderBlendComparison(selected);
  renderDailyTrend(selected);
  const daySelect = byId("day");
  const oldDay = daySelect.value;
  daySelect.replaceChildren(new Option("開催日を選択", ""));
  for (const d of selected) daySelect.add(new Option(d.day, d.day));
  daySelect.disabled = !selected.length;
  daySelect.value = selected.some(d => d.day === oldDay) ? oldDay : "";
  renderDay();
}

function raceName(race) {
  return (venues[Number(race.venue) - 1] || "場コード " + race.venue) + " " + race.number + "R";
}

function renderTickets(details, row) {
  const { forecast: f, result: r } = row;
  const mode = jra ? (f.mode === "live" ? "全頭体重あり" : "出馬表") : "出走表";
  const info = add(details, "div", "", "race-info");
  const weight = typeof f.weights === "number" ? "・体重 " + f.weights + "/" + f.ids.length + "頭" : "";
  add(info, "p", mode + weight + (f.feed_unavailable ? "（体重配信に接続できず）" : ""));
  const source = { feed: "当日体重配信", card: "出馬表" }[f.weight_source];
  if (f.fetched) add(info, "p", (source || (jra ? "予測データ" : "出走表")) + "の取得 " + jst(f.fetched));
  if (!jra && f.missing_history?.length) {
    add(info, "p", f.missing_history.join("・") + "号艇は選手履歴なし。標準値で補っています。");
  }
  add(info, "p", "記録 " + jst(row.proof_time) + " ／ 記録期限 " + jst(f.cutoff)
    + (jra ? " ／ 発走予定 " + jst(f.start) : "") + "（日本時間）");
  add(info, "p", "単勝1位 " + f.top1[0] + (jra ? "番" : "号艇") + "（" + rate(f.top1[1], 1) + "） ／ TOP15合計 " + rate(f.mass, 1));
  if (jra && f.blend?.top1) {
    const br = row.blend_result;
    const blendStatus = br?.status === "graded"
      ? (br.rank ? "TOP15 " + br.rank + "位的中" : "TOP15圏外") + (br.win ? "・単勝的中" : "")
      : "";
    const oddsNote = f.blend.odds_at ? "発走前オッズ " + jst(f.blend.odds_at) : "オッズ発表前";
    add(info, "p", "オッズ込み参考：単勝1位 " + f.blend.top1[0] + "番（" + rate(f.blend.top1[1], 1) + "）"
      + (blendStatus ? " ／ " + blendStatus : "") + "（" + oddsNote + "）");
  }
  if (r.actual) add(info, "p", "確定組番 " + r.actual + " ／ 公式3連単払戻 " + (r.official_pay == null ? "未確認" : yen(r.official_pay)));
  const tickets = add(info, "ol", "", "tickets");
  for (const [code, p] of f.top15) {
    const li = add(tickets, "li", "");
    if (r.actual === code) {
      li.className = "ticket-hit";
      add(li, "span", "的中 ", "sr-only");
    }
    add(li, "strong", code);
    add(li, "span", rate(p, 1));
  }
  add(info, "p", "モデル " + row.model.slice(0, 12) + (f.refine ? "＋調子補正 " + f.refine.slice(0, 12) : "") +
    (f.long ? "＋長期 " + f.long.slice(0, 12) : "") + " ／ 履歴最終日 " + row.history);
  const links = add(info, "div", "", "evidence");
  addExternalLink(links, "記録時の実行ログ", repository + "/actions/runs/" + row.run + "/attempts/" + row.attempt);
  if (r.source && !jra && r.source.startsWith("https://www1.mbrace.or.jp/od2/K/")) {
    addExternalLink(links, "公式結果ファイル", r.source);
  } else if (r.source && jra) {
    addExternalLink(links, "JRA公式結果", "https://www.jra.go.jp/JRADB/accessS.html?CNAME=" + encodeURIComponent(r.source));
  }
}

function renderRace(parent, row) {
  const { forecast: f, result: r } = row;
  const details = add(parent, "details", "", "race");
  const summary = add(details, "summary", "");
  add(summary, "strong", raceName(f));
  const label = {
    graded: r.rank ? "3連単 " + r.rank + "位で的中" : "3連単TOP15圏外",
    field_changed: "出走・発走変更", special_result: "同着・返還等", cancelled: "中止", pending: "結果待ち",
  }[r.status];
  add(summary, "span", label || "未確認", r.rank ? "hit" : "");
  // Keep the summary and immutable forecast, not hidden ticket DOM.
  details.addEventListener("toggle", () => {
    if (!details.open) details.querySelector(".race-info")?.remove();
    else if (details.childElementCount === 1) renderTickets(details, row);
  });
}

function renderDaySummary(venueRows) {
  const bar = byId("day-summary");
  if (!bar) return;
  bar.replaceChildren();
  const s = summarizeDayRaces(venueRows);
  if (!s.recorded) {
    bar.hidden = true;
    return;
  }
  const addChip = (label, val, cls = "") => {
    const chip = add(bar, "span", "", "day-summary-chip " + cls);
    add(chip, "span", label + " ");
    add(chip, "strong", val);
  };
  addChip("照合", count(s.graded) + (s.pending ? "（待" + s.pending + "）" : ""));
  if (s.graded > 0) {
    addChip("TOP15的中", s.top15 + "/" + s.graded + " (" + rate(s.top15, s.graded) + ")");
    addChip("単勝1位", s.win + "/" + s.graded + " (" + rate(s.win, s.graded) + ")");
    if (s.pending === 0 && s.missingPay === 0 && s.stake > 0) {
      const net = s.confirmedReturn - s.stake;
      addChip("確定収支", signedYen(net) + "（回収 " + rate(s.confirmedReturn, s.stake) + "）", netClass(net));
    } else {
      addChip("収支", "確定待ち");
    }
  }
  bar.hidden = false;
}

function renderVenueSummary(allRaces, activeVenue) {
  const bar = byId("venue-summary");
  if (!bar) return;
  bar.replaceChildren();
  const byVenue = summarizeDayByVenue(allRaces);
  if (byVenue.length < 2) {
    bar.hidden = true;
    return;
  }
  for (const v of byVenue) {
    const settled = v.graded > 0 && v.pending === 0 && v.missingPay === 0 && v.stake > 0;
    const net = v.confirmedReturn - v.stake;
    const cls = "venue-chip"
      + (activeVenue === v.venue ? " is-active" : "")
      + (settled ? " " + netClass(net) : "");
    const btn = add(bar, "button", "", cls);
    btn.type = "button";
    btn.dataset.venueCode = v.venue;
    btn.setAttribute("aria-pressed", String(activeVenue === v.venue));
    add(btn, "span", venues[Number(v.venue) - 1] || v.venue);
    const val = v.graded > 0
      ? v.top15 + "/" + v.graded + (settled ? " " + rate(v.confirmedReturn, v.stake) : "")
      : (v.pending ? "待" + v.pending : v.cancelled === v.recorded ? "中止" : count(v.recorded));
    add(btn, "strong", val);
  }
  bar.hidden = false;
}

async function renderDay() {
  const seq = ++detailRequest, day = byId("day").value;
  const out = byId("detail"), status = byId("detail-status");
  const summaryBar = byId("day-summary");
  const venueBar = byId("venue-summary");
  out.replaceChildren();
  if (summaryBar) { summaryBar.replaceChildren(); summaryBar.hidden = true; }
  if (venueBar) { venueBar.replaceChildren(); venueBar.hidden = true; }
  byId("day-retry").hidden = true;
  status.textContent = day ? "開催日の記録を読み込んでいます。" : "";
  if (!day) return;
  try {
    let results = detailCache.get(day);
    if (!results) {
      results = await get(day + ".json");
      if (seq !== detailRequest) return;
    }
    detailCache.delete(day);
    detailCache.set(day, results);
    if (detailCache.size > DETAIL_DAYS) detailCache.delete(detailCache.keys().next().value);
    const all = results.races;
    const filter = byId("venue");
    const previous = filter.value;
    const codes = [...new Set([...all.map(r => r.forecast.venue), ...(results.missing || []).map(r => r.venue)])].sort();
    filter.replaceChildren(new Option("全場", ""), ...codes.map(code => new Option(venues[Number(code) - 1] || code, code)));
    filter.value = codes.includes(previous) ? previous : "";
    const venueScoped = filterDayRaces(all, { venue: filter.value });
    renderDaySummary(venueScoped);
    renderVenueSummary(all, filter.value);
    const state = byId("state").value;
    const rows = filterDayRaces(all, { venue: filter.value, state });
    rows.sort((a, b) => Number(a.forecast.venue) - Number(b.forecast.venue) || a.forecast.number - b.forecast.number);
    status.textContent = rows.length ? count(rows.length) + "を表示" : "この条件の予想記録はありません。";
    if (results.latest_observation) status.textContent += "　最終観測 " + jst(results.latest_observation) + " JST";
    for (const row of rows) renderRace(out, row);
    const missing = (results.missing || []).filter(row => (!state || state === "unrecorded") &&
      (!filter.value || row.venue === filter.value));
    if (missing.length) {
      const missed = add(out, "details", "", "missing");
      add(missed, "summary", "未記録 " + count(missing.length) + " の理由");
      for (const item of missing) valueRow(missed, raceName(item), reason(item.reason));
    }
  } catch {
    if (seq !== detailRequest) return;
    out.replaceChildren();
    if (summaryBar) { summaryBar.replaceChildren(); summaryBar.hidden = true; }
    if (venueBar) { venueBar.replaceChildren(); venueBar.hidden = true; }
    status.textContent = "開催日の記録を取得できませんでした。";
    byId("day-retry").hidden = false;
  }
}

async function load() {
  detailCache.clear();
  byId("retry").hidden = true;
  byId("status").textContent = "集計を読み込んでいます。";
  try {
    const index = await get("index.json");
    days = index.days;
    const timestamp = index.updated_at ?? days.find(d => d.latest_observation)?.latest_observation;
    const updated = index.updated_at ? "集計更新 " : "最終観測 ";
    byId("updated").textContent = (timestamp ? updated + jst(timestamp) + " JST" : "")
      + (snapshot ? "" : "　最新版の確認待ち");
    renderPeriod();
    byId("period").disabled = false;
  } catch {
    byId("status").textContent = "実績データを取得できませんでした。";
    byId("metrics").hidden = true;
    byId("retry").hidden = false;
  }
}

function applyRecordsTheme(dark) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const ico = byId("theme-icon");
  if (ico) {
    ico.innerHTML = dark
      ? `<circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>`
      : `<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>`;
  }
}

if (typeof document !== "undefined") {
  const name = jra ? "TURFRATE" : "BOATRATE";
  document.title = "予想実績 | " + name;
  byId("filters").hidden = false;
  const venueLabel = byId("venue-label");
  if (venueLabel) venueLabel.textContent = jra ? "競馬場" : "開催場";
  byId("boat-timing").hidden = jra;
  byId("venue").onchange = byId("state").onchange = renderDay;
  document.body.dataset.app = app;
  byId("name").textContent = name;
  if (jra) {
    byId("logo").textContent = "TR";
    byId("home").href = byId("back").href = "../jra/";
    byId("back").textContent = "競馬予想に戻る";
  }
  byId(jra ? "jra" : "boat").setAttribute("aria-current", "page");
  const themeKey = jra ? "turfrate_theme" : "boatrate_theme";
  let savedTheme = null;
  try { savedTheme = localStorage.getItem(themeKey); } catch { /* Theme persistence may be disabled. */ }
  applyRecordsTheme(savedTheme ? savedTheme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);
  const themeBtn = byId("theme-toggle");
  if (themeBtn) {
    themeBtn.onclick = () => {
      const nextDark = document.documentElement.dataset.theme !== "dark";
      applyRecordsTheme(nextDark);
      try { localStorage.setItem(themeKey, nextDark ? "dark" : "light"); } catch { /* Ignore. */ }
    };
  }
  const trendPanel = byId("trend-panel");
  if (trendPanel) {
    trendPanel.addEventListener("toggle", renderDailyTrendTable);
    trendPanel.addEventListener("click", ({ target }) => {
      const btn = target.closest?.(".trend-day-btn");
      if (!btn?.dataset.trendDay) return;
      const daySelect = byId("day");
      if (!daySelect) return;
      daySelect.value = btn.dataset.trendDay;
      renderDay();
      document.getElementById("detail-heading")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  const venueBar = byId("venue-summary");
  if (venueBar) {
    venueBar.addEventListener("click", ({ target }) => {
      const btn = target.closest?.(".venue-chip");
      if (!btn?.dataset.venueCode) return;
      const filter = byId("venue");
      if (!filter) return;
      filter.value = filter.value === btn.dataset.venueCode ? "" : btn.dataset.venueCode;
      renderDay();
    });
  }
  byId("period").onchange = renderPeriod;
  byId("day").onchange = renderDay;
  byId("retry").onclick = load;
  byId("day-retry").onclick = () => { detailCache.delete(byId("day").value); renderDay(); };
  load();
}
