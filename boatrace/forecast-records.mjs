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

export function aggregate(rows) {
  const totals = { recorded: 0, graded: 0, win: 0, top15: 0, stake: 0, confirmed_return: 0,
    pending: 0, missing_pay: 0, field_changed: 0, special_result: 0, pre: 0, live: 0 };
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
  const counts = { target: 0, official: 0, reference: 0, unavailable: 0, reasons: {} };
  for (const day of selected) {
    // A late launch after the final race never had a chance to record that card.
    counts.target += day.target - (day.reasons?.before_launch || 0);
    counts.official += day.official.recorded;
    counts.reference += day.reference?.recorded ?? 0;
    counts.unavailable += day.weight_feed_unavailable ?? 0;
    let missing = day.target - day.official.recorded - (day.reference?.recorded ?? 0);
    for (const [key, n] of Object.entries(day.reasons ?? {})) {
      if (key !== "before_launch") counts.reasons[key] = (counts.reasons[key] || 0) + n;
      missing -= n;
    }
    if (missing > 0) counts.reasons.unknown = (counts.reasons.unknown || 0) + missing;
  }
  return counts;
}

export function settledAggregate(selected, group) {
  const settledDays = selected.filter(d => {
    const r = d?.[group];
    return r && r.graded > 0 && (r.pending ?? 0) === 0 && (r.missing_pay ?? 0) === 0;
  });
  const totals = aggregate(settledDays.map(d => d[group]));
  return {
    ...totals,
    days: settledDays.length,
    from: settledDays.length ? settledDays.at(-1).day : null,
    to: settledDays.length ? settledDays[0].day : null,
  };
}

export function coverageHeadline(overall, isJra = false) {
  if (isJra) {
    const base = "公式締切確認済み " + overall.official + " / " + count(overall.target)
      + (overall.target ? "（" + rate(overall.official, overall.target) + "）" : "");
    return overall.reference ? base + " ／ 参考 " + count(overall.reference) : base;
  }
  const recorded = overall.official + overall.reference;
  return "全記録 " + recorded + " / " + count(overall.target)
    + (overall.target ? "（" + rate(recorded, overall.target) + "）" : "");
}

function renderCoverage(selected, group, totals) {
  const overall = coverage(selected);
  const recorded = overall.official + overall.reference;
  const missing = overall.target - recorded;
  byId("coverage").textContent = coverageHeadline(overall, jra);
  const counts = byId("counts");
  counts.replaceChildren();
  if (jra) {
    valueRow(counts, "正式成績（公式締切確認済み）", count(overall.official), group === "official" ? "chosen" : "");
    valueRow(counts, "参考記録（公式締切未確認）", count(overall.reference), group === "reference" ? "chosen" : "");
  }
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
  if (jra && !totals.recorded && recorded) {
    const other = group === "official" ? "参考記録（公式締切未確認）" : "正式成績（公式締切確認済み）";
    add(notes, "p", group === "official"
      ? "この期間は公式発売締切を確認できた正式成績の記録がありません（締切未確認の参考記録とは分離しています）。"
      : "この区分の記録はありません。");
    const switchMode = add(notes, "button", other + "を表示", "chip-btn");
    switchMode.type = "button";
    switchMode.onclick = () => {
      byId("mode").value = group === "official" ? "reference" : "official";
      byId("mode").focus({ preventScroll: true });
      renderPeriod();
    };
  } else if (totals.recorded) {
    const labels = [["pending", "結果待ち"], ["missing_pay", "払戻未確認"],
      ["field_changed", "出走・発走変更"], ["special_result", "同着・返還等"]];
    const status = ["照合完了 " + count(totals.graded)];
    for (const [key, label] of labels) if (totals[key]) status.push(label + " " + count(totals[key]));
    add(notes, "p", (jra ? (group === "reference" ? "参考区分　" : "正式区分　") : "") + status.join(" ／ "));
    if (totals.field_changed + totals.special_result) add(notes, "p", "出走・発走変更と同着・返還等は的中率と収支の対象外です。");
  }
}

function renderAccuracy(total, group) {
  const isRef = jra && group === "reference";
  const heading = document.getElementById("accuracy-heading");
  if (heading) heading.textContent = isRef ? "参考的中率（公式締切未確認）" : "的中率";
  const pendingNote = total.pending > 0 && total.graded > 0 ? "（結果待ち " + count(total.pending) + " 除く）" : "";
  byId("sample").textContent = total.scoredDays + "開催日・照合済み " + count(total.graded) + pendingNote;
  const rates = byId("rates");
  rates.replaceChildren();
  for (const [label, hits] of [["3連単 TOP15", total.top15], ["単勝 1位", total.win]]) {
    const item = add(rates, "div", "");
    add(item, "span", label);
    add(item, "strong", rate(hits, total.graded));
    if (total.graded) add(item, "span", hits + " / " + count(total.graded) + " 的中");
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

function renderMoney(total, settled, group) {
  const isRef = jra && group === "reference";
  const heading = document.getElementById("money-heading");
  if (heading) heading.textContent = isRef ? "3連単の参考収支（公式締切未確認）" : "3連単の仮想収支";
  const panel = byId("returns");
  panel.replaceChildren();
  const pending = total.pending > 0 || total.missing_pay > 0;
  if (pending && settled && settled.stake > 0) {
    const span = settled.from === settled.to ? settled.to : settled.from + " 〜 " + settled.to;
    add(panel, "p", "確定日集計（" + span + "・" + settled.days + "開催日 " + count(settled.graded) + "）", "settled-scope");
    valueRow(panel, "回収率（確定日分）", rate(settled.confirmed_return, settled.stake), "roi");
    valueRow(panel, "購入想定額（確定日分）", yen(settled.stake));
    valueRow(panel, "払戻総額（確定日分）", yen(settled.confirmed_return));
    valueRow(panel, "差引収支（確定日分）", yen(settled.confirmed_return - settled.stake));
    const unresolved = [];
    if (total.pending) unresolved.push("結果待ち " + count(total.pending));
    if (total.missing_pay) unresolved.push("払戻未確認 " + count(total.missing_pay));
    add(panel, "p", "未確定分（" + unresolved.join("・") + "）は全レースの結果・払戻が確定した開催日から合算します。");
    return;
  }
  const hold = pending ? "未確定" : !total.stake ? "集計待ち" : "";
  valueRow(panel, "回収率", hold || rate(total.confirmed_return, total.stake), "roi");
  valueRow(panel, "照合済みの購入想定額", total.stake ? yen(total.stake) : "集計待ち");
  valueRow(panel, "払戻総額", hold || yen(total.confirmed_return));
  valueRow(panel, "差引収支", hold || yen(total.confirmed_return - total.stake));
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

function renderPeriod() {
  const selected = filterDays(days, byId("period").value);
  const group = byId("mode").value;
  const rows = selected.map(d => d[group]).filter(Boolean);
  const totals = aggregate(rows);
  const settled = settledAggregate(selected, group);
  byId("basis").textContent = jra
    ? "発走予定15分前までに保存した標準予想を、公式発売締切の確認済み（正式成績）と未確認（参考記録）に分離して集計します。"
    : "締切予定10分前までに保存した、枠なり・展示なしの出走表予想を集計します。";
  const first = selected.length > 1 ? selected.at(-1).day + " 〜 " : "";
  byId("status").textContent = selected.length
    ? first + selected[0].day + "　" + selected.length + "開催日（日本時間）"
    : "この期間は記録の集計待ちです。";
  byId("metrics").hidden = !selected.length;
  renderCoverage(selected, group, totals);
  const refBanner = byId("reference-banner");
  if (refBanner) {
    const showRef = jra && group === "reference";
    refBanner.hidden = !showRef;
    if (showRef) {
      refBanner.textContent =
        "参考記録を表示中（公式発売締切未確認）：発走予定15分前までの事前保存は確認していますが、JRA公式発売締切時刻との照合が未確認のため正式成績とは明確に分離しています。";
    }
  }
  byId("score").hidden = !totals.recorded;
  renderAccuracy(totals, group);
  renderMoney(totals, settled, group);
  renderModes(rows, totals);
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
  add(info, "p", "記録 " + jst(row.proof_time) + " ／ 記録期限 " + jst(f.cutoff) + "（日本時間）");
  add(info, "p", "単勝1位 " + f.top1[0] + (jra ? "番" : "号艇") + "（" + rate(f.top1[1], 1) + "） ／ TOP15合計 " + rate(f.mass, 1));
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
  add(info, "p", "モデル " + row.model.slice(0, 12) + " ／ 履歴最終日 " + row.history);
  const links = add(info, "div", "", "evidence");
  add(links, "a", "記録時の実行ログ").href = repository + "/actions/runs/" + row.run + "/attempts/" + row.attempt;
  if (r.source && !jra && r.source.startsWith("https://www1.mbrace.or.jp/od2/K/")) {
    add(links, "a", "公式結果ファイル").href = r.source;
  } else if (r.source && jra) {
    add(links, "a", "JRA公式結果").href = "https://www.jra.go.jp/JRADB/accessS.html?CNAME=" + encodeURIComponent(r.source);
  }
}

function renderRace(parent, row) {
  const { forecast: f, result: r } = row;
  const details = add(parent, "details", "", "race");
  const summary = add(details, "summary", "");
  add(summary, "strong", raceName(f));
  const label = {
    graded: r.rank ? "3連単 " + r.rank + "位で的中" : "3連単TOP15圏外",
    field_changed: "出走・発走変更", special_result: "同着・返還等", pending: "結果待ち",
  }[r.status];
  add(summary, "span", label || "未確認", r.rank ? "hit" : "");
  // Keep the summary and immutable forecast, not hidden ticket DOM.
  details.addEventListener("toggle", () => {
    if (!details.open) details.querySelector('.race-info')?.remove();
    else if (details.childElementCount === 1) renderTickets(details, row);
  });
}

async function renderDay() {
  const seq = ++detailRequest, day = byId("day").value;
  const out = byId("detail"), status = byId("detail-status");
  out.replaceChildren();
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
    const all = results.races.filter(row => row.group === byId("mode").value);
    const filter = byId("venue");
    const previous = filter.value;
    const codes = [...new Set([...all.map(r => r.forecast.venue), ...(results.missing || []).map(r => r.venue)])].sort();
    filter.replaceChildren(new Option("全場", ""), ...codes.map(code => new Option(venues[Number(code) - 1], code)));
    filter.value = codes.includes(previous) ? previous : "";
    const state = byId("state").value;
    const rows = all.filter(row => (!filter.value || row.forecast.venue === filter.value) &&
      (!state || row.result.status === state));
    rows.sort((a,b) => Number(a.forecast.venue) - Number(b.forecast.venue) || a.forecast.number - b.forecast.number);
    status.textContent = rows.length ? count(rows.length) + "を記録" : "この区分の予想記録はありません。";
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
    byId("period").disabled = byId("mode").disabled = false;
  } catch {
    byId("status").textContent = "実績データを取得できませんでした。";
    byId("metrics").hidden = true;
    byId("retry").hidden = false;
  }
}

if (typeof document !== "undefined") {
  const name = jra ? "TURFRATE" : "BOATRATE";
  document.title = "予想実績 | " + name;
  byId("filters").hidden = jra;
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
  byId("mode-label").hidden = !jra;
  try {
    const theme = localStorage.getItem(jra ? "turfrate_theme" : "boatrate_theme");
    document.documentElement.dataset.theme = theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  } catch {
    // Theme persistence may be disabled by the browser.
  }
  byId("period").onchange = byId("mode").onchange = renderPeriod;
  byId("day").onchange = renderDay;
  byId("retry").onclick = load;
  byId("day-retry").onclick = () => { detailCache.delete(byId("day").value); renderDay(); };
  load();
}
